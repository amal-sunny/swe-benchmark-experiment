"""Structural evidence/binding checks, NOT a shipped semantic/runtime verifier.

Only a trusted injected Driver can establish public contract meaning, actual
assertion execution, source-only changes, and runtime restoration. These checks
make its immutable evidence auditable and reject model booleans/raw JSON,
nonzero-exit-only claims, mismatched replays, and changed reproductions.
"""
from __future__ import annotations

from .common import digest, fingerprint, is_sha256, require
from .contracts import (AssertionReplay, CandidateValidation, CheckObservation,
                        EvidenceProposal, PublicContract, SeedContext, ValidatedEvidence)


def _argv(value: object) -> bool:
    return type(value) is tuple and bool(value) and all(
        isinstance(arg, str) and arg and "\x00" not in arg for arg in value
    )


def validate_proposal(proposal: EvidenceProposal) -> None:
    require(type(proposal) is EvidenceProposal, "review must propose evidence, not a model confirmation")
    require(isinstance(proposal.contract_citation, str) and proposal.contract_citation.strip(), "missing public citation")
    require(type(proposal.reproduction) is bytes and proposal.reproduction, "reproduction must be immutable nonempty bytes")
    require(_argv(proposal.argv), "reproduction must have immutable argv")
    require(isinstance(proposal.assertion_id, str) and proposal.assertion_id.strip(), "missing assertion identity")


def _contract(seed: SeedContext, proposal: EvidenceProposal, contract: PublicContract) -> None:
    require(type(contract) is PublicContract and contract.citation == proposal.contract_citation,
            "trusted public contract citation changed")
    require(contract.source_kind in {"public_task", "repository_public_contract"}, "contract must be public")
    require(isinstance(contract.source_text, str) and contract.source_text
            and is_sha256(contract.source_sha256)
            and digest(contract.source_text.encode("utf-8")) == contract.source_sha256,
            "public contract source hash mismatch")
    require(isinstance(contract.quote, str) and contract.quote.strip() and contract.quote in contract.source_text,
            "public contract needs an exact nonempty quote")
    require(contract.interpretation == "unambiguous_public_contract", "driver has not established unambiguous semantics")
    if contract.source_kind == "public_task":
        require(contract.source_text == seed.task_text and contract.source_sha256 == seed.task_sha256,
                "cited task is not the frozen public task")


def _replay(seed: SeedContext, evidence: ValidatedEvidence, replay: AssertionReplay) -> None:
    require(type(replay) is AssertionReplay, "replay must be immutable trusted assertion evidence")
    require(isinstance(replay.replay_id, str) and replay.replay_id.strip()
            and isinstance(replay.restoration_id, str) and replay.restoration_id.strip(), "missing replay/restoration identity")
    require(replay.fresh_restoration_verified is True and replay.restored_A_verified is True
            and replay.observed_head == seed.base_commit and replay.a_patch_sha256 == seed.a_patch_sha256,
            "replay was not verified on the pinned restored A")
    expected_apply = "passed" if seed.a_patch else "not_needed_empty_patch"
    require(replay.apply_check == expected_apply, "runtime A applicability check is missing")
    require(replay.reproduction_sha256 == evidence.reproduction_sha256
            and replay.argv_sha256 == fingerprint(evidence.argv)
            and replay.assertion_id == evidence.assertion_id, "replay reproduction/assertion identity mismatch")
    require(type(replay.output) is bytes and replay.output and is_sha256(replay.output_sha256)
            and replay.output_sha256 == digest(replay.output), "replay output hash mismatch")
    require(replay.outcome == "assertion_failure" and type(replay.returncode) is int and replay.returncode != 0
            and is_sha256(replay.failure_signature_sha256), "nonzero exit alone is not assertion-failure evidence")


def validate_evidence_bindings(seed: SeedContext, proposal: EvidenceProposal, evidence: ValidatedEvidence) -> None:
    """Fail closed on structural inconsistencies; perform NO semantic execution."""
    validate_proposal(proposal)
    require(type(evidence) is ValidatedEvidence, "trusted typed evidence required; model JSON is not evidence")
    require(isinstance(evidence.verifier_id, str) and evidence.verifier_id.strip(), "missing trusted verifier identity")
    require(evidence.seed_id == seed.seed_id and evidence.base_commit == seed.base_commit
            and evidence.a_patch_sha256 == seed.a_patch_sha256 and evidence.task_sha256 == seed.task_sha256
            and evidence.checks_sha256 == seed.checks_sha256, "evidence is bound to a different seed/task/checks/A")
    require(type(evidence.reproduction) is bytes and evidence.reproduction == proposal.reproduction
            and evidence.reproduction_sha256 == digest(proposal.reproduction)
            and _argv(evidence.argv) and evidence.argv == proposal.argv
            and evidence.assertion_id == proposal.assertion_id, "frozen reproduction changed during verification")
    _contract(seed, proposal, evidence.contract)
    require(type(evidence.replays) is tuple and len(evidence.replays) == 2, "two independent A assertion replays required")
    for replay in evidence.replays:
        _replay(seed, evidence, replay)
    first, second = evidence.replays
    require(first.replay_id != second.replay_id and first.restoration_id != second.restoration_id,
            "replays must use distinct fresh restoration identities")
    require(first.failure_signature_sha256 == second.failure_signature_sha256,
            "the same assertion failure was not reproduced twice")


def _check(observation: CheckObservation, argv: tuple[str, ...]) -> str:
    require(type(observation) is CheckObservation and observation.argv == argv and _argv(observation.argv),
            "public/reproduction check argv mismatch")
    require(isinstance(observation.run_id, str) and observation.run_id.strip(), "missing check run identity")
    require(type(observation.output) is bytes and observation.output_sha256 == digest(observation.output),
            "check output hash mismatch")
    if observation.outcome == "passed" and type(observation.returncode) is int and observation.returncode == 0:
        return "passed"
    if observation.outcome == "failed" and type(observation.returncode) is int and observation.returncode != 0:
        return "failed"
    return "unknown"


def candidate_outcome(seed: SeedContext, patch: str, validation: CandidateValidation,
                      evidence: ValidatedEvidence | None) -> str:
    """Classify trusted checks as passed/failed/unknown after checking bindings."""
    require(type(validation) is CandidateValidation, "trusted candidate validation required")
    require(validation.seed_id == seed.seed_id and validation.candidate_sha256 == digest(patch.encode("utf-8"))
            and validation.checks_sha256 == seed.checks_sha256 and validation.runtime_candidate_verified is True,
            "candidate runtime/seed/patch/check bindings not verified")
    require(type(validation.public_results) is tuple and len(validation.public_results) == len(seed.public_checks),
            "every operator public check must be run")
    results = [_check(result, argv) for result, argv in zip(validation.public_results, seed.public_checks)]
    ids = [result.run_id for result in validation.public_results]
    require(len(set(ids)) == len(ids), "public checks reused an execution identity")
    if evidence is not None:
        require(validation.reproduction_before_sha256 == evidence.reproduction_sha256
                and validation.reproduction_after_sha256 == evidence.reproduction_sha256,
                "treatment reproduction changed or was not checked")
        result = validation.reproduction_result
        require(type(result) is CheckObservation and result.assertion_id == evidence.assertion_id
                and result.run_id not in ids, "treatment needs its distinct frozen assertion reproduction")
        results.append(_check(result, evidence.argv))
    if not results or "unknown" in results:
        return "unknown"
    return "failed" if "failed" in results else "passed"
