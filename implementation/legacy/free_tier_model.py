"""Native Mini LiteLLM dispatch with one explicit, quota-reserved retry layer.

No prompt/tool/response serialization is replaced. The inherited Mini query loop
must be configured for exactly one attempt. Credentials remain LiteLLM's concern.
"""

from __future__ import annotations

import math
import os
import time
from dataclasses import dataclass
from datetime import timezone
from email.utils import parsedate_to_datetime

import litellm
from minisweagent.models.litellm_model import LitellmModel
from tenacity import Retrying, retry_if_exception, stop_after_attempt, wait_fixed

from quota import QuotaConfigError, QuotaError, RequestGate, parse_count, parse_seconds


_RETRY_NAMES = (
    "RateLimitError", "ServiceUnavailableError", "InternalServerError", "APIConnectionError", "Timeout",
)
_FATAL_NAMES = (
    "AuthenticationError", "PermissionDeniedError", "UnsupportedParamsError",
    "ContextWindowExceededError", "BadRequestError", "NotFoundError",
)
_DAILY_MARKERS = ("perday", "per day", "daily", "requests_per_day")
_FALLBACK_OPTIONS = frozenset({
    "fallbacks", "context_window_fallbacks", "context_window_fallback_dict", "default_fallbacks", "model_list",
})


def _exception_types(names: tuple[str, ...]) -> tuple[type[Exception], ...]:
    return tuple(kind for name in names if isinstance(kind := getattr(litellm.exceptions, name, None), type))


def _retryable(error: BaseException) -> bool:
    if isinstance(error, (QuotaError, *_exception_types(_FATAL_NAMES))):
        return False
    if not isinstance(error, _exception_types(_RETRY_NAMES)):
        return False
    try:
        # Inspect only in memory; never persist or log provider exception text.
        text = str(error).lower()
        return not any(marker in text for marker in _DAILY_MARKERS)
    except Exception:
        return False  # Failed classification must not spend more quota.


def _error_type(error: Exception) -> str:
    # Use our fixed labels, not arbitrary exception class names/messages.
    for name in (*_FATAL_NAMES, "Timeout", *_RETRY_NAMES):
        kind = getattr(litellm.exceptions, name, None)
        if isinstance(kind, type) and isinstance(error, kind):
            return name
    return "OtherError"


def _retry_after_seconds(error: BaseException) -> float:
    """Best-effort numeric or HTTP-date Retry-After, with no exception logging."""
    for source in (getattr(error, "response", None), error):
        headers = getattr(source, "headers", None)
        if headers is None:
            continue
        try:
            raw = headers.get("retry-after")
            if raw is None:
                raw = headers.get("Retry-After")
            if raw is None:
                raw = next((value for name, value in headers.items()
                            if isinstance(name, str) and name.lower() == "retry-after"), None)
            if raw is None:
                continue
            try:
                seconds = float(raw)
            except (ValueError, TypeError, OverflowError):
                date = parsedate_to_datetime(raw)
                if date.tzinfo is None:
                    date = date.replace(tzinfo=timezone.utc)
                seconds = date.timestamp() - time.time()
            if math.isfinite(seconds) and seconds >= 0:
                return seconds
        except (AttributeError, ValueError, TypeError, OverflowError):
            continue
    return 0.0


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 30
    wait_seconds: float = 10.0

    @classmethod
    def from_env(cls) -> RetryPolicy:
        return cls(
            max_attempts=parse_count(
                os.environ.get("MINI_MAX_ATTEMPTS", "30"), "MINI_MAX_ATTEMPTS", minimum=1, maximum=90,
            ),
            wait_seconds=parse_seconds(os.environ.get("MINI_RETRY_WAIT_SECONDS", "10"), "MINI_RETRY_WAIT_SECONDS"),
        )


def _validate_layers(model: LitellmModel, call_kwargs: dict) -> None:
    if os.environ.get("MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT") != "1":
        raise QuotaConfigError("Require MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT=1; nested Mini retries are forbidden")
    configured = model.config.model_kwargs
    effective_retries = call_kwargs.get("num_retries", configured.get("num_retries"))
    if type(effective_retries) is not int or effective_retries != 0:
        raise QuotaConfigError("LiteLLM num_retries must explicitly equal integer 0")
    for options in (configured, call_kwargs):
        if _FALLBACK_OPTIONS.intersection(options):
            raise QuotaConfigError("Model fallback options are forbidden")
        if {"retry_policy", "retry_strategy", "retry_on_status_codes"}.intersection(options):
            raise QuotaConfigError("Additional provider retry policies are forbidden")
        if "max_retries" in options and (type(options["max_retries"]) is not int or options["max_retries"] != 0):
            raise QuotaConfigError("Additional provider retry layers are forbidden")


class FreeTierModel(LitellmModel):
    # Also fail immediately if the caller forgot to disable Mini's outer loop:
    # that loop must never retry a configuration, corruption or cap exception.
    abort_exceptions = [*LitellmModel.abort_exceptions, QuotaError]

    def _query(self, messages: list[dict[str, str]], **kwargs):
        # The pilot owns this list; ordinary models gain no telemetry state.
        events = getattr(self, "_pilot_dispatch_events", None)
        clock_events = getattr(self, "_pilot_clock_events", None)
        if not isinstance(events, list):
            events = None
        if not isinstance(clock_events, list):
            clock_events = None
        if events is not None or clock_events is not None:
            query_index = getattr(self, "_pilot_query_index", 0) + 1
            self._pilot_query_index = query_index
        _validate_layers(self, kwargs)
        policy = RetryPolicy.from_env()
        gate = RequestGate.from_env()
        clock_index = 0

        def drain_clock_events(reservation=None):
            nonlocal clock_index
            if clock_events is None:
                return
            source = getattr(gate, "clock_events", [])
            for event in source[clock_index:]:
                identity = {"query_index": query_index,
                            "attempt_number": attempt.retry_state.attempt_number}
                if reservation is not None:
                    identity["reservation"] = reservation
                clock_events.append({**event, **identity})
            clock_index = len(source)

        fixed = wait_fixed(policy.wait_seconds)
        for attempt in Retrying(
            reraise=True,
            stop=stop_after_attempt(policy.max_attempts),
            retry=retry_if_exception(_retryable),
            wait=lambda state: max(fixed(state), _retry_after_seconds(state.outcome.exception())),
            sleep=time.sleep,
        ):
            with attempt:
                reservation = None
                try:
                    reservation = gate.reserve()  # Durable before even entering the SDK.
                finally:
                    drain_clock_events(reservation)
                if events is not None:
                    identity = {
                        "query_index": query_index,
                        "reservation": reservation,
                        "attempt_number": attempt.retry_state.attempt_number,
                    }
                    events.append({**identity, "event": "reservation"})
                try:
                    # Native dispatch preserves tools, model kwargs and auth behavior.
                    response = super()._query(messages, **kwargs)
                except Exception as error:
                    error_type = _error_type(error)
                    retry_after_seconds = _retry_after_seconds(error)
                    try:
                        gate.record_error(
                            reservation, error_type, retry_after_seconds=retry_after_seconds,
                        )
                    finally:
                        drain_clock_events(reservation)
                    if events is not None:
                        events.append({
                            **identity,
                            "event": "error",
                            "error_type": error_type,
                            "retry_after_seconds": retry_after_seconds,
                        })
                    raise
                try:
                    gate.record_response(reservation)
                finally:
                    drain_clock_events(reservation)
                if events is not None:
                    events.append({**identity, "event": "response"})
                return response
        raise AssertionError("Retry loop completed without a response or exception")

    def _calculate_cost(self, response) -> dict:
        result = super()._calculate_cost(response)
        cost = result["cost"]
        known = bool(cost > 0 and math.isfinite(cost))
        # Mini may require numeric zero for its arithmetic when pricing is
        # unavailable. Exported accounting must not mistake that for free usage.
        return {**result, "cost": cost if known else 0.0, "cost_known": known, "cost_usd": cost if known else None}
