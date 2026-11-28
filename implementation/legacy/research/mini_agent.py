"""Restoration-aware bounded Mini loop; no live construction or native run().

The caller supplies an ALREADY restored, verified native-like agent. Its messages,
cost, n_calls and format-error counter are retained. This module neither creates
a model/environment nor rewrites transcripts (including native exit messages).
The live handoff after a rejected submission remains a driver integration task.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Protocol

from .common import ADDITIONAL_QUERY_LIMIT, require


@dataclass(frozen=True)
class ExceptionTypes:
    format_error: type[Exception]
    interrupt: type[Exception]
    limits: type[Exception]


class NativeLikeAgent(Protocol):
    messages: list[dict]
    config: Any
    cost: float
    n_calls: int
    n_consecutive_format_errors: int

    def step(self) -> object: ...
    def add_messages(self, *messages: dict) -> object: ...
    def handle_uncaught_exception(self, error: Exception) -> object: ...


@dataclass(frozen=True)
class LoopError:
    kind: str
    detail: str


@dataclass(frozen=True)
class ContinuationResult:
    status: str
    submission: str | None
    starting_n_calls: int
    ending_n_calls: int | None
    logical_queries: int | None
    prefix_message_count: int
    new_messages: tuple[dict, ...]
    errors: tuple[LoopError, ...]
    prefix_unchanged: bool
    native_exit: dict | None
    elapsed_seconds: float | None


def load_native_exceptions() -> ExceptionTypes:
    """Explicit opt-in only. CLI preparation never calls this import boundary."""
    from minisweagent.exceptions import FormatError, InterruptAgentFlow, LimitsExceeded
    return ExceptionTypes(FormatError, InterruptAgentFlow, LimitsExceeded)


def _configure_phase(agent: NativeLikeAgent, additional_budget: int) -> tuple[int, list[dict]]:
    require(type(additional_budget) is int and 0 <= additional_budget <= ADDITIONAL_QUERY_LIMIT,
            "additional budget must be an integer from 0 to 12")
    require(type(agent.n_calls) is int and agent.n_calls >= 0, "invalid restored native n_calls")
    require(isinstance(agent.messages, list) and len(agent.messages) >= 2
            and agent.messages[0].get("role") == "system" and agent.messages[1].get("role") == "user",
            "continuation requires restored native initial context")
    require(not any(m.get("role") == "exit" for m in agent.messages),
            "continuation requires normalized history; runtime exit rewrites are not implemented")
    start = agent.n_calls
    # Native query checks limits BEFORE incrementing. Bind to restored calls,
    # not to zero; old prefix cost/time must not preempt this approved phase.
    agent.config.step_limit = start + additional_budget
    agent.config.cost_limit = 0
    agent.config.wall_time_limit_seconds = 0
    agent.config.output_path = None  # Never overwrite the source trajectory.
    return start, deepcopy(agent.messages)


def _format_error(agent: NativeLikeAgent, error: Exception) -> None:
    # Exact Mini 2.4.6 run-side handling. query() did not charge this response;
    # success responses were already charged by native query() and are untouched.
    messages = error.messages
    agent.cost += messages[0].get("extra", {}).get("cost", 0.0)
    agent.n_consecutive_format_errors += 1
    maximum = agent.config.max_consecutive_format_errors
    if 0 < maximum <= agent.n_consecutive_format_errors:
        agent.add_messages(*messages, {
            "role": "exit", "content": "RepeatedFormatError",
            "extra": {"exit_status": "RepeatedFormatError", "submission": ""},
        })
    else:
        agent.add_messages(*messages)


def _step(agent: NativeLikeAgent, exceptions: ExceptionTypes, errors: list[LoopError]) -> bool:
    try:
        agent.step()
        agent.n_consecutive_format_errors = 0
    except exceptions.format_error as error:
        _format_error(agent, error)
    except exceptions.limits as error:
        agent.add_messages(*error.messages)
    except exceptions.interrupt as error:
        agent.add_messages(*error.messages)
    except Exception as error:
        errors.append(LoopError(type(error).__name__, str(error)))
        # Native records the uncaught exit before re-raising. This wrapper returns
        # a separate error record instead; it never treats that exit as evidence.
        try:
            agent.handle_uncaught_exception(error)
        except Exception as handler_error:
            errors.append(LoopError(type(handler_error).__name__, "native exception recording failed"))
        return False
    return True


def _exit(agent: NativeLikeAgent) -> dict | None:
    if agent.messages and agent.messages[-1].get("role") == "exit":
        extra = agent.messages[-1].get("extra", {})
        return deepcopy(extra) if isinstance(extra, dict) else {}
    return None


def _progress(agent: NativeLikeAgent, before: int, start: int, budget: int,
              prefix: list[dict], errors: list[LoopError]) -> bool:
    valid = (type(agent.n_calls) is int and before <= agent.n_calls <= before + 1
             and start <= agent.n_calls <= start + budget)
    if not valid:
        errors.append(LoopError("InvalidLogicalUsage", "native-like step violated monotonic one-query accounting"))
        return False
    if agent.messages[:len(prefix)] != prefix:
        errors.append(LoopError("PrefixMutation", "native-like step changed historical context"))
        return False
    if agent.n_calls == before and _exit(agent) is None:
        errors.append(LoopError("ZeroProgress", "step consumed no logical query and did not terminate"))
        return False
    return True


def continue_agent(agent: NativeLikeAgent, additional_budget: int = ADDITIONAL_QUERY_LIMIT, *,
                   exceptions: ExceptionTypes | None = None,
                   elapsed_seconds: float | None = None) -> ContinuationResult:
    """Call step(), never run(), until submission/flow exit/error/additional limit.

    No save() call is made: source output_path is deliberately disabled and the
    caller owns new phase persistence. SDK retries can exceed logical queries;
    this loop does not invent dispatch counts. elapsed_seconds is caller-supplied,
    never reconstructed from historical response timestamps. This review/repair
    continuation does not inject budget-awareness notices.
    """
    from .metrics import known_amount
    require(elapsed_seconds is None or known_amount(elapsed_seconds), "invalid supplied phase duration")
    start, prefix = _configure_phase(agent, additional_budget)
    kinds = exceptions if exceptions is not None else load_native_exceptions()
    errors: list[LoopError] = []
    while agent.n_calls - start < additional_budget:
        before = agent.n_calls
        try:
            clean = _step(agent, kinds, errors)
        except Exception as error:
            errors.append(LoopError(type(error).__name__, "native flow handling failed"))
            break
        if not _progress(agent, before, start, additional_budget, prefix, errors) or not clean:
            break
        if _exit(agent) is not None:
            break
    native_exit = _exit(agent)
    status = "Error" if errors else (native_exit.get("exit_status", "UnknownNativeExit")
                                     if native_exit is not None else "AdditionalQueryLimit")
    end = agent.n_calls if type(agent.n_calls) is int and agent.n_calls >= start else None
    usage = end - start if end is not None else None  # Invalid accounting is not silently clamped.
    return ContinuationResult(
        status=status, submission=native_exit.get("submission") if native_exit is not None else None,
        starting_n_calls=start, ending_n_calls=end, logical_queries=usage,
        prefix_message_count=len(prefix), new_messages=tuple(deepcopy(agent.messages[len(prefix):])),
        errors=tuple(errors), prefix_unchanged=agent.messages[:len(prefix)] == prefix,
        native_exit=native_exit, elapsed_seconds=elapsed_seconds,
    )
