"""Injected shared-A policy state machine, not a live research runner.

There is no default Driver, semantic verifier, model JSON confirmation path, or
runtime transcript/context rewrite. Driver contracts are in contracts.py. The
controller checks immutable evidence identities and budget reports, but cannot
make an untrusted driver truthful about runtime/semantic facts.
"""
from __future__ import annotations

from .common import ADDITIONAL_QUERY_LIMIT, REVIEW_QUERY_LIMIT, parse_json, require
from .contracts import (ArmResult, CandidateResult, CandidateValidation, Driver, DriverSession,
                        PairResult, PhaseTrace, ReviewResult, SeedContext, ValidatedEvidence)
from .evidence import candidate_outcome, validate_evidence_bindings, validate_proposal
from .metrics import known_amount


def _usage(value: object, maximum: int) -> bool:
    return type(value) is int and 0 <= value <= maximum


def _phase_data(messages: bytes, elapsed: float | None) -> None:
    require(type(messages) is bytes, "new phase messages must be immutable JSON bytes")
    parsed = parse_json(messages)
    require(isinstance(parsed, list) and all(isinstance(m, dict) for m in parsed), "invalid new phase messages")
    require(elapsed is None or known_amount(elapsed), "invalid supplied phase duration")


def _result(seed: SeedContext, arm: str, traces: list[PhaseTrace], used: int | None,
            review_used: int | None = 0, *, reason: str | None = None,
            patch: str | None = None, usage_valid: bool = True) -> ArmResult:
    total = used if arm == "control" else (None if used is None or review_used is None else used + review_used)
    chosen = seed.a_patch if reason is not None else patch
    promoted = reason is None and patch != seed.a_patch
    return ArmResult(arm=arm, chosen_patch=chosen, promoted=promoted,
                     status="kept_A" if reason is not None else "promoted" if promoted else "unchanged_A_passed",
                     fallback_reason=reason, logical_queries=total, review_queries=review_used,
                     repair_queries=used if arm == "treatment" else 0, usage_valid=usage_valid, traces=tuple(traces))


def _session(driver: Driver, seed: SeedContext, budget: int, evidence: ValidatedEvidence | None,
             review: ReviewResult | None) -> DriverSession:
    if evidence is None:
        session = driver.start_control(seed, additional_budget=budget)
        allowed = {"normalized_A_history"}
    else:
        require(review is not None, "repair requires the original review result")
        session = driver.start_repair(seed, evidence, review, additional_budget=budget)
        allowed = {"review_context", "seed_context", "fresh_context"}
    require(type(session) is DriverSession and isinstance(session.session_id, str) and session.session_id,
            "driver must return an identified session")
    require(session.context_handoff in allowed, "driver must explicitly declare its context handoff decision")
    return session


def _check_candidate(driver: Driver, seed: SeedContext, update: CandidateResult,
                     evidence: ValidatedEvidence | None, traces: list[PhaseTrace], phase: str
                     ) -> tuple[CandidateValidation | None, str]:
    try:
        validation = driver.validate_candidate(seed, update.patch, evidence=evidence)
        outcome = candidate_outcome(seed, update.patch, validation, evidence)
        _phase_data(b"[]", validation.elapsed_seconds)
        traces.append(PhaseTrace(phase + "_validation", outcome, 0,
                                 validation.elapsed_seconds, detail=validation.diagnostics))
        return validation, outcome
    except Exception as error:
        traces.append(PhaseTrace(phase + "_validation", "unknown", 0, detail=type(error).__name__))
        return None, "unknown"


def _advance(driver: Driver, session: DriverSession, remaining: int, diagnostics: CandidateValidation | None,
             previous: int, budget: int, traces: list[PhaseTrace], phase: str
             ) -> tuple[CandidateResult | None, str | None, int | None]:
    try:
        update = driver.advance(session, remaining_queries=remaining, diagnostics=diagnostics)
    except Exception as error:
        traces.append(PhaseTrace(phase, "error", None, detail=type(error).__name__))
        return None, "candidate_driver_error", None
    if type(update) is not CandidateResult:
        traces.append(PhaseTrace(phase, "invalid_result", None))
        return None, "invalid_candidate_result", None
    if not _usage(update.logical_queries, budget) or update.logical_queries <= previous:
        reported = update.logical_queries if type(update.logical_queries) is int and update.logical_queries >= previous else None
        traces.append(PhaseTrace(phase, "invalid_logical_usage", None, detail="nonmonotonic, zero-progress, or over-ceiling report"))
        return None, "invalid_candidate_logical_usage", reported
    try:
        _phase_data(update.new_messages_json, update.elapsed_seconds)
        require(isinstance(update.patch, str), "current candidate must be a patch string")
        require(update.status in {"submitted", "exhausted", "candidate", "unknown", "error"}, "unsupported candidate status")
    except Exception as error:
        traces.append(PhaseTrace(phase, "invalid_result", update.logical_queries - previous, detail=type(error).__name__))
        return None, "invalid_candidate_result", update.logical_queries
    traces.append(PhaseTrace(phase, update.status, update.logical_queries - previous,
                             update.elapsed_seconds, update.new_messages_json, update.detail))
    return update, None, update.logical_queries


def _candidates(driver: Driver, seed: SeedContext, arm: str, budget: int, traces: list[PhaseTrace], *,
                review: ReviewResult | None = None, evidence: ValidatedEvidence | None = None) -> ArmResult:
    phase = "control" if arm == "control" else "repair"
    review_used = review.logical_queries if review is not None else 0
    try:
        session = _session(driver, seed, budget, evidence, review)
    except Exception as error:
        traces.append(PhaseTrace(phase + "_setup", "error", 0, detail=type(error).__name__))
        return _result(seed, arm, traces, 0, review_used, reason=phase + "_setup_failed")
    traces.append(PhaseTrace(phase + "_setup", "ready", 0,
                             detail="context_handoff=" + session.context_handoff + "; session=" + session.session_id))
    used, diagnostics = 0, None
    while used < budget:
        update, error, reported = _advance(driver, session, budget - used, diagnostics, used, budget, traces, phase)
        if error:
            return _result(seed, arm, traces, reported, review_used, reason=error, usage_valid=False)
        used = reported
        if update.status in {"unknown", "error"}:
            return _result(seed, arm, traces, used, review_used, reason="candidate_" + update.status)
        diagnostics, outcome = _check_candidate(driver, seed, update, evidence, traces, phase)
        if outcome == "passed":
            return _result(seed, arm, traces, used, review_used, patch=update.patch)
        if outcome == "unknown":
            return _result(seed, arm, traces, used, review_used, reason="candidate_validation_unknown")
        # Failed checks go back to the SAME session. Do not review/reset A, alter
        # the reproduction, or grant another allowance after Submitted/exhaustion.
    return _result(seed, arm, traces, used, review_used, reason="candidate_failed_checks_at_exhaustion")


def _review(driver: Driver, seed: SeedContext, traces: list[PhaseTrace]
            ) -> tuple[ReviewResult | None, str | None, int | None, bool]:
    try:
        review = driver.review(seed.for_review(), query_limit=REVIEW_QUERY_LIMIT)
    except Exception as error:
        traces.append(PhaseTrace("review", "error", None, detail=type(error).__name__))
        return None, "review_driver_error", None, False
    if type(review) is not ReviewResult:
        traces.append(PhaseTrace("review", "invalid_result", None))
        return None, "invalid_review_result", None, False
    used = review.logical_queries
    if not _usage(used, REVIEW_QUERY_LIMIT):
        reported = used if type(used) is int and used >= 0 else None
        traces.append(PhaseTrace("review", "invalid_logical_usage", reported))
        return None, "invalid_review_logical_usage", reported, False
    try:
        _phase_data(review.new_messages_json, review.elapsed_seconds)
        require(review.status in {"proposal", "abstain", "unknown", "error"}, "unsupported review status")
        traces.append(PhaseTrace("review", review.status, used, review.elapsed_seconds,
                                 review.new_messages_json, review.detail))
        if review.status != "proposal":
            return None, "review_" + review.status, used, True
        require(used > 0, "zero-query review cannot authorize repair")
        validate_proposal(review.proposal)
    except Exception as error:
        if not any(trace.phase == "review" for trace in traces):
            traces.append(PhaseTrace("review", "invalid_result", used, detail=type(error).__name__))
        traces.append(PhaseTrace("review_validation", "invalid", 0, detail=type(error).__name__))
        return None, "invalid_review_proposal", used, used > 0
    return review, None, used, True


def _verify(driver: Driver, seed: SeedContext, review: ReviewResult, traces: list[PhaseTrace]
            ) -> tuple[ValidatedEvidence | None, str | None]:
    try:
        evidence = driver.verify_evidence(seed, review.proposal)
        if evidence is None:
            traces.append(PhaseTrace("evidence_verification", "unconfirmed", 0))
            return None, "evidence_not_confirmed"
        validate_evidence_bindings(seed, review.proposal, evidence)
    except Exception as error:
        traces.append(PhaseTrace("evidence_verification", "unknown", 0, detail=type(error).__name__))
        return None, "evidence_verification_unknown"
    traces.append(PhaseTrace("evidence_verification", "trusted_evidence_bound", 0,
                             detail="trusted verifier=" + evidence.verifier_id + "; semantic/runtime verifier not shipped here"))
    return evidence, None


def _treatment(driver: Driver, seed: SeedContext) -> ArmResult:
    traces: list[PhaseTrace] = []
    review, reason, used, valid = _review(driver, seed, traces)
    if reason is not None:
        return _result(seed, "treatment", traces, 0, used, reason=reason, usage_valid=valid)
    evidence, reason = _verify(driver, seed, review, traces)
    if reason is not None:
        return _result(seed, "treatment", traces, 0, used, reason=reason)
    return _candidates(driver, seed, "treatment", ADDITIONAL_QUERY_LIMIT - used, traces,
                       review=review, evidence=evidence)


def run_pair(seed: SeedContext, driver: Driver) -> PairResult:
    """Run injected policy transitions; never construct or assume a live driver.

    Ineligible seeds invoke NO driver callbacks. Uncertainty retains immutable A,
    with explicit fallback reasons and phase traces, not a semantic success claim.
    Driver accounting violations stop immediately; an injected driver remains
    responsible for enforcing its cap before dispatching, not just reporting it.
    """
    require(type(seed) is SeedContext, "immutable SeedContext required")
    require(seed.experiment == "review-repair", "run_pair requires a review-repair seed")
    if not seed.eligible:
        control = _result(seed, "control", [], 0, reason="ineligible_seed")
        treatment = _result(seed, "treatment", [], 0, reason="ineligible_seed")
    else:
        control = _candidates(driver, seed, "control", ADDITIONAL_QUERY_LIMIT, [])
        treatment = _treatment(driver, seed)
    return PairResult(seed.seed_id, seed.a_patch, control, treatment)
