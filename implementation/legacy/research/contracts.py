"""Dependency-injected policy contracts. NO live implementation is shipped.

A trusted Driver must enforce model/environment identity and fresh restoration,
verify semantic public-contract evidence and run checks without model queries.
Only review()/advance() may consume logical queries. start_*() may not query.
advance() reports CUMULATIVE queries for its one session, bounded by its initial
allowance. new_messages_json is incremental, excluding historical context.

review() receives ReviewContext, which deliberately has NO A reasoning/history.
Repair context handoff is an explicit driver declaration, not implemented here.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from .common import EXPERIMENTS, baseline, digest, fingerprint, is_sha256, parse_json, require


@dataclass(frozen=True)
class ReviewContext:
    seed_id: str
    instance_id: str
    base_commit: str
    a_patch: str
    task_text: str
    public_checks: tuple[tuple[str, ...], ...]
    review_history_json: bytes
    native_phase_config_json: bytes


@dataclass(frozen=True)
class SeedContext:
    seed_id: str
    instance_id: str
    base_commit: str
    a_patch: str | None
    task_text: str
    public_checks: tuple[tuple[str, ...], ...]
    working_history_json: bytes = b"[]"
    review_history_json: bytes = b"[]"
    native_phase_config_json: bytes = b"{}"
    eligible: bool = True
    experiment: str = "review-repair"

    def __post_init__(self) -> None:
        require(type(self.experiment) is str and self.experiment in EXPERIMENTS,
                "unsupported experiment for seeds; full-solve budget awareness uses baseline.py run --budget-aware")
        require(is_sha256(self.seed_id), "seed identity must be a SHA256")
        require(isinstance(self.instance_id, str) and self.instance_id
                and isinstance(self.base_commit, str) and baseline.SHA.fullmatch(self.base_commit), "invalid seed task identity")
        require(isinstance(self.task_text, str) and self.task_text, "missing public task")
        require(type(self.eligible) is bool, "eligibility must be explicit")
        require(type(self.public_checks) is tuple and self.public_checks and all(
            type(argv) is tuple and argv and all(isinstance(arg, str) and arg and "\x00" not in arg for arg in argv)
            for argv in self.public_checks
        ), "immutable operator public-check argv tuples are mandatory")
        require(all(type(value) is bytes for value in (
            self.working_history_json, self.review_history_json, self.native_phase_config_json
        )), "context JSON must be immutable bytes")
        if self.eligible:
            require(isinstance(self.a_patch, str), "eligible seed requires frozen A, including empty A")
            for raw in (self.working_history_json, self.review_history_json):
                messages = parse_json(raw)
                require(isinstance(messages, list) and len(messages) >= 2
                        and messages[0].get("role") == "system" and messages[1].get("role") == "user",
                        "eligible seed requires initial system/user contexts")
        require(isinstance(parse_json(self.native_phase_config_json), dict), "native phase config must be JSON mapping")

    @property
    def a_patch_sha256(self) -> str:
        require(self.a_patch is not None, "ineligible seed has no established A")
        return digest(self.a_patch.encode("utf-8"))

    @property
    def task_sha256(self) -> str:
        return digest(self.task_text.encode("utf-8"))

    @property
    def checks_sha256(self) -> str:
        return fingerprint(self.public_checks)

    def for_review(self) -> ReviewContext:
        require(self.eligible and self.a_patch is not None, "ineligible seed cannot be reviewed")
        return ReviewContext(self.seed_id, self.instance_id, self.base_commit, self.a_patch,
                             self.task_text, self.public_checks, self.review_history_json, self.native_phase_config_json)


@dataclass(frozen=True)
class DriverSession:
    session_id: str
    context_handoff: str
    handle: object = None


@dataclass(frozen=True)
class EvidenceProposal:
    contract_citation: str
    reproduction: bytes
    argv: tuple[str, ...]
    assertion_id: str


@dataclass(frozen=True)
class PublicContract:
    citation: str
    source_kind: str  # public_task or repository_public_contract
    source_text: str
    source_sha256: str
    quote: str
    interpretation: str  # trusted verifier must establish unambiguous_public_contract


@dataclass(frozen=True)
class AssertionReplay:
    replay_id: str
    restoration_id: str
    observed_head: str
    a_patch_sha256: str
    reproduction_sha256: str
    argv_sha256: str
    assertion_id: str
    failure_signature_sha256: str
    output: bytes
    output_sha256: str
    returncode: int
    outcome: str  # assertion_failure; a nonzero exit alone is NOT evidence
    fresh_restoration_verified: bool
    restored_A_verified: bool
    apply_check: str  # passed, or not_needed_empty_patch


@dataclass(frozen=True)
class ValidatedEvidence:
    """Trusted verifier output ONLY; never deserialize this from model JSON.

    The controller checks immutable bindings, not executable/contract semantics.
    Supplying a malicious Driver can forge attestations; no semantic/runtime
    verifier or security sandbox is provided by this foundation.
    """
    verifier_id: str
    seed_id: str
    base_commit: str
    a_patch_sha256: str
    task_sha256: str
    checks_sha256: str
    contract: PublicContract
    reproduction: bytes
    reproduction_sha256: str
    argv: tuple[str, ...]
    assertion_id: str
    replays: tuple[AssertionReplay, AssertionReplay]


@dataclass(frozen=True)
class ReviewResult:
    status: str  # proposal, abstain, unknown, error
    logical_queries: int
    proposal: EvidenceProposal | None = None
    new_messages_json: bytes = b"[]"
    elapsed_seconds: float | None = None
    review_session: DriverSession | None = None
    detail: str | None = None


@dataclass(frozen=True)
class CandidateResult:
    patch: str
    logical_queries: int  # cumulative for this one continuation/repair session
    status: str = "submitted"  # submitted, exhausted, candidate, unknown, error
    new_messages_json: bytes = b"[]"
    elapsed_seconds: float | None = None
    detail: str | None = None


@dataclass(frozen=True)
class CheckObservation:
    run_id: str
    argv: tuple[str, ...]
    outcome: str  # passed, failed, unknown, infra_error
    returncode: int | None
    output: bytes
    output_sha256: str
    assertion_id: str | None = None


@dataclass(frozen=True)
class CandidateValidation:
    seed_id: str
    candidate_sha256: str
    checks_sha256: str
    runtime_candidate_verified: bool
    public_results: tuple[CheckObservation, ...]
    reproduction_before_sha256: str | None = None
    reproduction_after_sha256: str | None = None
    reproduction_result: CheckObservation | None = None
    elapsed_seconds: float | None = None
    diagnostics: str = ""


@dataclass(frozen=True)
class PhaseTrace:
    phase: str
    status: str
    logical_queries: int | None
    elapsed_seconds: float | None = None
    new_messages_json: bytes = b"[]"
    detail: str | None = None


@dataclass(frozen=True)
class ArmResult:
    arm: str
    chosen_patch: str | None
    promoted: bool
    status: str
    fallback_reason: str | None
    logical_queries: int | None
    review_queries: int | None
    repair_queries: int | None
    usage_valid: bool
    traces: tuple[PhaseTrace, ...]


@dataclass(frozen=True)
class PairResult:
    seed_id: str
    unchanged_baseline_patch: str | None
    control: ArmResult
    treatment: ArmResult


class Driver(Protocol):
    """Trusted integration boundary, deliberately WITHOUT a live implementation.

    Restoration verifies base HEAD and apply --check BEFORE any model call.
    verify_evidence establishes cited public semantics and two independent fresh
    A replays. Validation must not trust a model verdict or just a process exit.
    validate_candidate runs all public checks and, for treatment, the UNCHANGED
    reproduction before and after hashing it. Unknown/infra failures are explicit.
    advance receives the SAME session and diagnostics after failed checks; it must
    not restart review/reset A. How native exit/context handoff works is not yet
    implemented. start_repair declares review_context/seed_context/fresh_context.
    """
    def start_control(self, seed: SeedContext, *, additional_budget: int) -> DriverSession: ...
    def review(self, context: ReviewContext, *, query_limit: int) -> ReviewResult: ...
    def verify_evidence(self, seed: SeedContext, proposal: EvidenceProposal) -> ValidatedEvidence | None: ...
    def start_repair(self, seed: SeedContext, evidence: ValidatedEvidence, review: ReviewResult, *,
                     additional_budget: int) -> DriverSession: ...
    def advance(self, session: DriverSession, *, remaining_queries: int,
                diagnostics: CandidateValidation | None) -> CandidateResult: ...
    def validate_candidate(self, seed: SeedContext, patch: str, *,
                           evidence: ValidatedEvidence | None) -> CandidateValidation: ...
