"""Offline warm-cache sensitivity for one standalone archived-A policy.

Consume metrics.phase_metrics results, with A once and only NEW continuation or
review responses. Explicit per-million USD rates are mandatory. Historical hits
use paired reported cache/prompt counts from A, not missing-cache-as-zero. Only
user-identified replayed A-prefix tokens vary; fresh review/new input does not.
All prices here are modeled, including the reported-cache baseline. Recorded
costs are copied untouched: these estimates never discount cash or the $100 guard.
No dispatch/retry spend, cache lifetime, provider eligibility or prices are inferred.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
import math


def _number(value: object) -> bool:
    try:
        return type(value) in (int, float) and math.isfinite(value) and value >= 0
    except OverflowError:
        return False


def _count(value: object, name: str) -> int | None:
    if value is not None and (type(value) is not int or value < 0):
        raise ValueError(f"{name} must be a nonnegative integer or None")
    return value


@dataclass(frozen=True)
class Rates:
    """Explicit USD per million tokens; cached input is a subset of input."""

    uncached_input_per_million: float
    cached_input_per_million: float
    output_per_million: float

    def __post_init__(self):
        if not all(_number(value) for value in vars(self).values()):
            raise ValueError("all three explicit rates must be finite and nonnegative")

    def cost(self, prompt: int, output: int, cached: float) -> float:
        try:
            value = ((prompt - cached) / 1_000_000 * self.uncached_input_per_million
                     + cached / 1_000_000 * self.cached_input_per_million
                     + output / 1_000_000 * self.output_per_million)
        except OverflowError as exc:
            raise ValueError("modeled cost overflow") from exc
        if not math.isfinite(value):
            raise ValueError("modeled cost overflow")
        return value


def _usage(response: Mapping) -> tuple[int | None, int | None, int | None]:
    usage = response.get("usage", {})
    if not isinstance(usage, Mapping):
        raise ValueError("response usage must be a mapping")
    prompt, output, cached = (_count(usage.get(key), key) for key in
                              ("prompt_tokens", "completion_tokens", "cached_tokens"))
    if prompt is not None and cached is not None and cached > prompt:
        raise ValueError("cached tokens exceed prompt tokens")
    return prompt, output, cached


def historical_cache_hit_rate(prefix: Mapping) -> dict:
    """Token-weighted A rate on only responses reporting BOTH counts.

    Partial coverage still supplies a labeled observed estimate, not a claim of
    full-task telemetry. A zero observed prompt denominator has unknown rate.
    """
    responses = prefix.get("responses", [])
    prompt_sum = cached_sum = paired = 0
    for response in responses:
        prompt, _, cached = _usage(response)
        if prompt is not None and cached is not None:
            prompt_sum += prompt
            cached_sum += cached
            paired += 1
    complete = (prefix.get("response_accounting_complete") is True
                and paired == len(responses))
    return {
        "status": "reported_usage_audit",
        "hit_fraction": cached_sum / prompt_sum if prompt_sum else None,
        "reported_prompt_tokens": prompt_sum if paired else None,
        "reported_cached_tokens": cached_sum if paired else None,
        "paired_response_fraction": paired / len(responses) if responses else None,
        "paired_responses": paired,
        "recorded_responses": len(responses),
        "coverage": "complete" if complete else "incomplete",
        "rate_known": prompt_sum > 0,
    }


def _total(rows: list[dict], complete: bool) -> dict:
    known = [row["modeled_cost_usd"] for row in rows if row["modeled_cost_usd"] is not None]
    total = sum(known) if known else None
    if total is not None and not math.isfinite(total):
        raise ValueError("modeled total overflow")
    full = complete and len(known) == len(rows)
    return {"status": "modeled", "complete": full,
            "modeled_cost_usd": (total if rows else 0.0) if full else None,
            "known_modeled_subtotal_usd": total,
            "responses": rows,
            "unknown_response_count": len(rows) - len(known),
            "response_accounting_complete": complete}


def _policy_views(prefix: Mapping, phases: Mapping, rows: Mapping) -> dict:
    """A's recorded price stays fixed even when its cache telemetry is incomplete."""
    complete = all(p.get("response_accounting_complete") is True for p in phases.values())
    incremental = {name: _total([r for r in values if r["phase"] != "A"], complete)
                   for name, values in rows.items()}
    price = prefix.get("cost_usd")
    fixed = price if prefix.get("cost_known") is True and _number(price) else None
    standalone = {}
    for name, new in incremental.items():
        value = new["modeled_cost_usd"]
        standalone[name] = {
            "status": "modeled_with_recorded_A_response_pricing_not_invoice",
            "recorded_A_response_price_usd": fixed,
            "modeled_new_phase_cost_usd": value,
            "modeled_standalone_cost_usd": fixed + value if fixed is not None and value is not None else None,
        }
    return {"incremental_scenarios": incremental, "standalone_with_recorded_A": standalone}


def model_standalone_policy(
    prefix: Mapping, phases: Mapping[str, Mapping], *, rates: Rates,
    eligible_prefix_tokens: Mapping[str, Sequence[int | None]],
    cached_eligible_tokens: Mapping[str, Sequence[int | None]] | None = None,
) -> dict:
    """Model A plus NEW policy phases; never pass full resumed trajectories.

    Each phase needs one explicit eligible replayed-A token count per recorded
    response (0 for fresh review/new-only input; None means unknown). Counts must
    be bounded by prompt input. A itself is never adjusted. The optional overlap
    counts identify reported cached tokens inside eligible input. When overlap
    cannot be deduced mathematically, omission leaves scenario costs unknown.
    Cached tokens outside eligible input retain their reported treatment.

    Scenarios replace hits INSIDE eligible input with 0%, A's observed historical
    fraction, or 100%. Fractional expected hits are not rounded. Missing cache
    telemetry remains unknown unless the eligible region covers the whole input.
    Baseline uses actual reported cache fields at the supplied rates, not billed
    dollars. Lost benefit is zero-hit minus scenario cost, only for complete totals.
    Exit status does not filter responses; incomplete accounting never invents
    missing responses or failed-dispatch spend. Caller supplies a single policy,
    not a sum of control and treatment arms.
    """
    if not isinstance(rates, Rates):
        raise ValueError("explicit Rates required")
    if "A" in phases or set(eligible_prefix_tokens) != set(phases):
        raise ValueError("phase names must exclude A and eligibility must match phases")
    overlaps = cached_eligible_tokens or {}
    if set(overlaps) - set(phases):
        raise ValueError("unknown overlap phase")
    history = historical_cache_hit_rate(prefix)
    fractions = {"zero_hits": 0.0, "historical_hits": history["hit_fraction"], "full_hits": 1.0}
    rows = {key: [] for key in ("reported_cache_baseline", *fractions)}
    complete = True
    for name, phase in [("A", prefix), *phases.items()]:
        responses = phase.get("responses", [])
        if not isinstance(responses, (list, tuple)):
            raise ValueError("responses must be a sequence")
        complete = complete and phase.get("response_accounting_complete") is True
        eligible = [0] * len(responses) if name == "A" else eligible_prefix_tokens[name]
        overlap = overlaps.get(name, [None] * len(responses))
        if (not isinstance(eligible, (list, tuple)) or len(eligible) != len(responses)
                or not isinstance(overlap, (list, tuple)) or len(overlap) != len(responses)):
            raise ValueError("one eligibility/overlap count per recorded response required")
        for index, response in enumerate(responses):
            prompt, output, cached = _usage(response)
            count = _count(eligible[index], "eligible prefix tokens")
            shared = _count(overlap[index], "cached eligible tokens")
            if prompt is not None and count is not None and count > prompt:
                raise ValueError("eligible prefix exceeds prompt input")
            if shared is not None:
                if count is None or prompt is None or cached is None:
                    raise ValueError("overlap requires known input, cache and eligibility")
                if not max(0, cached + count - prompt) <= shared <= min(cached, count):
                    raise ValueError("invalid cached/eligible overlap")
            elif count == 0 or cached == 0:
                shared = 0
            elif prompt is not None and count is not None and cached is not None:
                lower, upper = max(0, cached + count - prompt), min(cached, count)
                if lower == upper:
                    shared = lower
            outside = cached - shared if cached is not None and shared is not None else None
            if prompt is not None and count == prompt:
                outside = 0
            for scenario in rows:
                hits = cached
                if scenario != "reported_cache_baseline" and name != "A" and count != 0:
                    fraction = fractions[scenario]
                    hits = (outside + count * fraction if outside is not None
                            and count is not None and fraction is not None else None)
                cost = (rates.cost(prompt, output, hits) if prompt is not None
                        and output is not None and hits is not None else None)
                rows[scenario].append({"status": "modeled", "phase": name,
                                       "response_index": index, "eligible_prefix_tokens": count,
                                       "modeled_cached_tokens": hits,
                                       "modeled_cost_usd": cost,
                                       "unknown_reason": None if cost is not None else
                                       "missing usage, eligibility, overlap or historical rate"})
    scenarios = {name: _total(values, complete) for name, values in rows.items()}
    cold = scenarios["zero_hits"]["modeled_cost_usd"]
    for name, scenario in scenarios.items():
        warm = scenario["modeled_cost_usd"]
        scenario["modeled_benefit_lost_vs_zero_hits_usd"] = (
            cold - warm if name != "reported_cache_baseline" and cold is not None and warm is not None else None)
    return {
        "status": "modeled", "scope": "standalone_policy_A_once_plus_new_phases",
        "rates_usd_per_million": vars(rates).copy(), "historical_A_cache": history,
        "recorded_metrics_unchanged": deepcopy({"A": prefix, **phases}),
        "scenarios": scenarios,
        **_policy_views(prefix, phases, rows),
        "affects_actual_spending_or_budget_guard": False,
        "failed_dispatch_spend": "unknown_not_inferred",
    }
