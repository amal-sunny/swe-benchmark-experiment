"""Response-level accounting. Unknown pricing/usage is never reported as zero.

Logical queries are Mini n_calls, not SDK reservations or reconciled billable
retries. For review/repair supply only NEW phase messages; the original A is one
prefix phase, including its terminal response and FormatErrors. Budget-awareness
accounting instead takes two complete, independent full-solve runs.
"""
from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from copy import deepcopy

from .common import require

TOKEN_FIELDS = ("prompt_tokens", "completion_tokens", "total_tokens", "cached_tokens", "reasoning_tokens")


def known_amount(value: object) -> bool:
    try:
        return type(value) in (int, float) and math.isfinite(value) and value >= 0
    except OverflowError:
        return False


def _count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _cost(extra: Mapping) -> tuple[bool, float | None]:
    if extra.get("cost_known") is False:
        return False, None
    if extra.get("cost_known") is True:
        amount = extra.get("cost_usd", extra.get("cost"))
        return (True, amount) if known_amount(amount) else (False, None)
    amount = extra.get("cost")
    # Native Litellm uses zero when ignore_errors cannot determine pricing.
    return (True, amount) if known_amount(amount) and amount > 0 else (False, None)


def response_metrics(message: Mapping) -> dict | None:
    extra = message.get("extra", {})
    if not isinstance(extra, Mapping):
        extra = {}
    if message.get("role") != "assistant" and "response" not in extra:
        return None
    response = extra.get("response")
    usage = response.get("usage", {}) if isinstance(response, Mapping) else {}
    usage = usage if isinstance(usage, Mapping) else {}
    prompt_details = usage.get("prompt_tokens_details")
    completion_details = usage.get("completion_tokens_details")
    tokens = {
        "prompt_tokens": _count(usage.get("prompt_tokens", usage.get("input_tokens"))),
        "completion_tokens": _count(usage.get("completion_tokens", usage.get("output_tokens"))),
        "total_tokens": _count(usage.get("total_tokens")),
        "cached_tokens": _count(prompt_details.get("cached_tokens"))
        if isinstance(prompt_details, Mapping) else None,
        "reasoning_tokens": _count(completion_details.get("reasoning_tokens"))
        if isinstance(completion_details, Mapping) else None,
    }
    known, cost = _cost(extra)
    return {
        "role": message.get("role"), "format_error": extra.get("interrupt_type") == "FormatError",
        "cost_known": known, "cost_usd": cost, "usage": tokens,
        "free_tier_eligible": extra.get("free_tier_eligible")
        if type(extra.get("free_tier_eligible")) is bool else None,
    }


def _sum_known(values: Iterable) -> int | float | None:
    values = list(values)
    return sum(values) if all(value is not None for value in values) else None


def phase_metrics(messages: Iterable[Mapping], *, logical_queries: int | None,
                  elapsed_seconds: float | None = None) -> dict:
    require(logical_queries is None or _count(logical_queries) is not None,
            "logical query count must be nonnegative or unknown")
    require(elapsed_seconds is None or known_amount(elapsed_seconds), "invalid phase elapsed duration")
    responses = [value for message in messages if (value := response_metrics(message)) is not None]
    complete = logical_queries is not None and len(responses) == logical_queries
    cost_known = complete and all(r["cost_known"] for r in responses)
    subtotal = sum(r["cost_usd"] for r in responses if r["cost_known"])
    flags = [r["free_tier_eligible"] for r in responses]
    eligibility = ("reported_ineligible" if False in flags else
                   "reported_eligible" if complete and flags and all(f is True for f in flags) else "unknown")
    return {
        "logical_model_queries": logical_queries,
        "sdk_dispatch_reservations": None,
        "billable_retries": None,
        "billable_retries_reconciled": False,
        "provider_responses_recorded": len(responses),
        "response_accounting_complete": complete,
        "assistant_responses": sum(r["role"] == "assistant" for r in responses),
        "format_error_responses": sum(r["format_error"] for r in responses),
        "cost_known": cost_known, "cost_usd": subtotal if cost_known else None,
        "known_cost_subtotal_usd": subtotal,
        "usage": {key: _sum_known(r["usage"][key] for r in responses) if complete else None
                  for key in TOKEN_FIELDS},
        "elapsed_seconds": elapsed_seconds, "actual_eligibility": eligibility,
        "responses": responses,
    }


def trajectory_metrics(trajectory: Mapping, *, elapsed_seconds: float | None = None) -> dict:
    info = trajectory.get("info", {})
    stats = info.get("model_stats", {}) if isinstance(info, Mapping) else {}
    calls = _count(stats.get("api_calls")) if isinstance(stats, Mapping) else None
    return phase_metrics(trajectory.get("messages", []), logical_queries=calls,
                         elapsed_seconds=elapsed_seconds)


def _combine(phases: list[Mapping]) -> dict:
    known = all(phase.get("cost_known") is True and known_amount(phase.get("cost_usd")) for phase in phases)
    return {
        "logical_model_queries": _sum_known(p.get("logical_model_queries") for p in phases),
        "cost_known": known,
        "cost_usd": sum(p["cost_usd"] for p in phases) if known else None,
        "known_cost_subtotal_usd": _sum_known(p.get("known_cost_subtotal_usd") for p in phases),
        "usage": {key: _sum_known(p.get("usage", {}).get(key) for p in phases) for key in TOKEN_FIELDS},
        "sdk_dispatch_reservations": None, "billable_retries": None,
        "billable_retries_reconciled": False,
        "sum_phase_elapsed_seconds": _sum_known(p.get("elapsed_seconds") for p in phases),
    }


def aggregate_pair(prefix: Mapping, control: Mapping, review: Mapping, repair: Mapping) -> dict:
    """A is shared once in actual cash, but belongs to each standalone policy."""
    return {
        "phases": {"A": dict(prefix), "control": dict(control), "review": dict(review), "repair": dict(repair)},
        "unchanged_baseline_reference": _combine([prefix]),
        "additional_control": _combine([control]),
        "additional_treatment": _combine([review, repair]),
        "standalone_control": _combine([prefix, control]),
        "standalone_treatment": _combine([prefix, review, repair]),
        "actual_shared_A_expenditure": _combine([prefix, control, review, repair]),
        "pair_wall_elapsed_seconds": None,
        "note": "Durations are supplied phase measurements, not timestamp-derived pair wall time; "
                "cash is response pricing, not an invoice or reconciled retry total.",
    }


def _known_subtotal(values: Iterable) -> int | float | None:
    observed = [value for value in values if known_amount(value)]
    return sum(observed) if observed else None


def _usage_subtotals(metrics: Mapping) -> dict:
    usage, subtotals = metrics.get("usage", {}), metrics.get("known_usage_subtotals", {})
    usage = usage if isinstance(usage, Mapping) else {}
    subtotals = subtotals if isinstance(subtotals, Mapping) else {}
    responses = metrics.get("responses", ())
    responses = responses if isinstance(responses, (list, tuple)) else ()
    recorded = [response.get("usage", {}) for response in responses if isinstance(response, Mapping)]
    recorded = [value for value in recorded if isinstance(value, Mapping)]
    result = {}
    for key in TOKEN_FIELDS:
        amount = _count(usage.get(key))
        if amount is None:
            amount = _count(subtotals.get(key))
        if amount is None:
            amount = _known_subtotal(_count(value.get(key)) for value in recorded)
        result[key] = amount
    return result


def _full_solve_metrics(run: Mapping, arm: str) -> dict:
    require(isinstance(run, Mapping), "full-solve trajectory or metrics mapping required")
    metrics = (trajectory_metrics(run) if any(key in run for key in ("messages", "info", "trajectory_format"))
               else deepcopy(dict(run)))
    metrics["known_usage_subtotals"] = _usage_subtotals(metrics)
    usage = metrics.get("usage", {})
    usage = usage if isinstance(usage, Mapping) else {}
    metrics["usage"] = {key: _count(usage.get(key)) for key in TOKEN_FIELDS}
    metrics["logical_model_queries"] = _count(metrics.get("logical_model_queries"))
    cost_known = metrics.get("cost_known") is True and known_amount(metrics.get("cost_usd"))
    subtotal = metrics.get("known_cost_subtotal_usd")
    metrics.update(arm=arm, full_solve=True, cost_known=cost_known,
                   cost_usd=metrics.get("cost_usd") if cost_known else None,
                   known_cost_subtotal_usd=subtotal if known_amount(subtotal) else
                   metrics.get("cost_usd") if cost_known else None)
    if "info" in run and isinstance(run["info"], Mapping):
        metrics["exit_status"] = run["info"].get("exit_status")
    return metrics


def _difference(aware: object, baseline: object) -> int | float | None:
    return aware - baseline if known_amount(aware) and known_amount(baseline) else None


def aggregate_budget_awareness(baseline_run: Mapping, aware_run: Mapping) -> dict:
    """Compare complete trajectories or trajectory_metrics results, never phases.

    Each argument must cover its own whole solve. Known subtotals remain partial
    when totals are unknown; differences use only complete known totals. Token
    categories are compared separately, never added to overlapping categories.
    """
    baseline = _full_solve_metrics(baseline_run, "baseline")
    aware = _full_solve_metrics(aware_run, "budget_aware")
    actual = _combine([baseline, aware])
    actual["sum_run_elapsed_seconds"] = actual.pop("sum_phase_elapsed_seconds")
    actual["known_cost_subtotal_usd"] = _known_subtotal(
        run["known_cost_subtotal_usd"] for run in (baseline, aware))
    actual["known_usage_subtotals"] = {
        key: _known_subtotal(run["known_usage_subtotals"][key] for run in (baseline, aware))
        for key in TOKEN_FIELDS
    }
    return {
        "experiment": "budget-awareness", "from_start": True, "shared_prefix": False,
        "arms": {"baseline": baseline, "budget_aware": aware},
        "actual_independent_expenditure": actual,
        "comparison": {
            "direction": "budget_aware_minus_baseline",
            "logical_model_queries": _difference(aware["logical_model_queries"], baseline["logical_model_queries"]),
            "cost_known": baseline["cost_known"] and aware["cost_known"],
            "cost_usd": _difference(aware["cost_usd"], baseline["cost_usd"]),
            "usage": {key: _difference(aware["usage"][key], baseline["usage"][key]) for key in TOKEN_FIELDS},
            "elapsed_seconds": _difference(aware.get("elapsed_seconds"), baseline.get("elapsed_seconds")),
        },
        "pair_wall_elapsed_seconds": None,
        "note": "Supply two independent full solves, not continuations or shared-prefix phases; actual spending "
                "sums both runs without subtraction. Missing usage/pricing remains unknown; known subtotals "
                "are not complete totals. Notice overhead is ordinary aware-arm prompt usage. Cached/reasoning "
                "tokens may overlap other token categories. Response pricing is not an invoice or a reconciled "
                "failed-transport/internal-retry total; logical queries are not provider dispatches. "
                "Durations are supplied measurements, not timestamp-derived pair wall time.",
    }
