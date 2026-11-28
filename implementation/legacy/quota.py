"""Conservative, local SDK-dispatch quota accounting (not HTTP/invoice accounting).

A ledger is permanently bound to one public scope/window and policy. All callers
sharing a quota must use the *same* ledger; other consumption must be subtracted
from its allowance before first use. There is no date inference, reset, refund,
or key handling. A crashed/uncertain dispatch still consumes its reservation.
"""

from __future__ import annotations

import fcntl
import json
import math
import os
import re
import time
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path


class QuotaError(RuntimeError):
    """Fail-closed local quota failure; never retry as a provider failure."""


class QuotaConfigError(QuotaError):
    pass


class QuotaExceeded(QuotaError):
    pass


class LedgerCorruptionError(QuotaError):
    pass


class LedgerMismatchError(QuotaError):
    pass


class ClockError(QuotaError):
    def __init__(self, diagnostics: dict):
        super().__init__("Quota clock reconciliation failed")
        self.diagnostics = diagnostics


SAFE_ERROR_TYPES = frozenset({
    "RateLimitError", "ServiceUnavailableError", "InternalServerError",
    "APIConnectionError", "Timeout", "AuthenticationError", "PermissionDeniedError",
    "UnsupportedParamsError", "BadRequestError", "ContextWindowExceededError",
    "NotFoundError", "OtherError",
})


def parse_count(value, name: str, *, maximum: int, minimum: int = 0) -> int:
    """Parse a bounded integer without accepting booleans or fractional values."""
    if isinstance(value, str) and re.fullmatch(r"[0-9]+", value):
        try:
            value = int(value)
        except ValueError:
            raise QuotaConfigError(f"{name} must be a bounded integer") from None
    if type(value) is not int or not minimum <= value <= maximum:
        raise QuotaConfigError(f"{name} must be an integer from {minimum} through {maximum}")
    return value


def parse_seconds(value, name: str, *, minimum: float = 0.0, allow_zero: bool = False) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        raise QuotaConfigError(f"{name} must be finite seconds") from None
    if isinstance(value, bool) or not math.isfinite(result) or result < minimum or (
        result == 0 and not allow_zero
    ):
        raise QuotaConfigError(f"{name} must be finite positive seconds (minimum {minimum})")
    return result


def _label(value, name: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 256 or any(
        ord(char) < 32 or ord(char) == 127 for char in value
    ):
        raise QuotaConfigError(f"{name} must be a short, nonempty public label")
    return value


def _finite_number(value) -> bool:
    try:
        return type(value) in (int, float) and math.isfinite(value) and value >= 0
    except OverflowError:
        return False


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate ledger field")
        result[key] = value
    return result


@dataclass
class _State:
    count: int = 0
    last_start: float | None = None
    last_event: float | None = None
    cooldown_until: float = 0.0
    pending: set[int] = field(default_factory=set)


@dataclass
class _ClockWait:
    monotonic: float | None = None
    waited: float = 0.0
    wall_delta: float | None = None


class RequestGate:
    """Reserve before each SDK dispatch, including every provider retry.

    The parent directory must already exist. Files are created 0600; existing
    non-private files, symlinks, hardlinks, replacement, and empty/torn ledgers
    fail closed. Cooperating processes hold flock throughout pacing waits.
    Clock/sleep injection is for offline tests; persisted timestamps remain epoch
    wall time. Monotonic time bounds in-process waits, not cross-boot wall jumps.
    """

    def __init__(
        self, ledger: str | os.PathLike, *, scope: str, window: str,
        allowance: int = 450, min_interval_seconds: float = 4.0,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
        monotonic: Callable[[], float] | None = None,
        clock_recovery_timeout_seconds: float = 30,
    ):
        self.path = Path(ledger)
        if not self.path.is_absolute():
            raise QuotaConfigError("MINI_QUOTA_LEDGER must be an absolute path")
        self.scope = _label(scope, "MINI_QUOTA_SCOPE")
        self.window = _label(window, "MINI_QUOTA_WINDOW")
        self.allowance = parse_count(allowance, "MINI_REQUEST_ALLOWANCE", maximum=450)
        self.min_interval_seconds = parse_seconds(
            min_interval_seconds, "MINI_MIN_INTERVAL_SECONDS", minimum=4.0,
        )
        self._clock = clock if clock is not None else time.time
        self._sleep = sleep if sleep is not None else time.sleep
        self._monotonic = monotonic if monotonic is not None else time.monotonic
        self.clock_recovery_timeout_seconds = parse_seconds(
            clock_recovery_timeout_seconds, "clock_recovery_timeout_seconds",
        )
        self.clock_events: list[dict] = []

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None, **clock_options) -> RequestGate:
        env = os.environ if environ is None else environ
        required = ("MINI_QUOTA_LEDGER", "MINI_QUOTA_SCOPE", "MINI_QUOTA_WINDOW")
        if any(not env.get(name) for name in required):
            raise QuotaConfigError("MINI_QUOTA_LEDGER, MINI_QUOTA_SCOPE and MINI_QUOTA_WINDOW are required")
        return cls(
            env["MINI_QUOTA_LEDGER"], scope=env["MINI_QUOTA_SCOPE"], window=env["MINI_QUOTA_WINDOW"],
            allowance=env.get("MINI_REQUEST_ALLOWANCE", "450"),
            min_interval_seconds=env.get("MINI_MIN_INTERVAL_SECONDS", "4"), **clock_options,
        )

    def _metadata(self) -> dict:
        return {
            "event": "metadata", "version": 1, "scope": self.scope, "window": self.window,
            "allowance": self.allowance, "min_interval_seconds": self.min_interval_seconds,
        }

    def _validate_file(self, stream) -> None:
        """Bound ledger size; filesystem permission policy is managed externally."""
        if os.fstat(stream.fileno()).st_size > 2_000_000:
            raise LedgerCorruptionError("Quota ledger exceeds its bounded event size")

    def _append(self, stream, *events: dict) -> None:
        self._validate_file(stream)
        stream.write("".join(json.dumps(event, allow_nan=False, sort_keys=True, separators=(",", ":")) + "\n"
                             for event in events))
        stream.flush()
        os.fsync(stream.fileno())

    @contextmanager
    def _locked(self):
        flags = os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC
        try:
            try:
                descriptor = os.open(self.path, flags | os.O_CREAT | os.O_EXCL, 0o600)
                created = True
            except FileExistsError:
                descriptor = os.open(self.path, flags)
                created = False
            with os.fdopen(descriptor, "r+", encoding="utf-8", newline="") as stream:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
                self._validate_file(stream)
                if created:
                    self._append(stream, self._metadata())
                    # Persist the new directory entry as well as the ledger data.
                    directory = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        os.fsync(directory)
                    finally:
                        os.close(directory)
                stream.seek(0)
                state = self._replay(stream.read())
                yield stream, state
                # Closing the descriptor also releases flock, including on errors.
        except (OSError, UnicodeError):
            raise QuotaError("Cannot safely read or persist quota ledger") from None

    def _replay(self, text: str) -> _State:
        if not text or not text.endswith("\n"):
            raise LedgerCorruptionError("Empty or torn quota ledger")
        try:
            rows = [json.loads(line, object_pairs_hook=_object) for line in text.splitlines()]
        except (ValueError, RecursionError):
            raise LedgerCorruptionError("Malformed quota ledger JSON") from None
        header = rows[0]
        if (
            not isinstance(header, dict) or set(header) != set(self._metadata())
            or header.get("event") != "metadata" or type(header.get("version")) is not int
            or type(header.get("allowance")) is not int
            or not _finite_number(header.get("min_interval_seconds"))
            or not isinstance(header.get("scope"), str) or not isinstance(header.get("window"), str)
        ):
            raise LedgerCorruptionError("Malformed quota ledger metadata")
        if header != self._metadata():
            raise LedgerMismatchError("Ledger scope/window/allowance/interval/version mismatch; never reset automatically")
        state = _State()
        for row in rows[1:]:
            if not isinstance(row, dict) or not _finite_number(row.get("timestamp")):
                raise LedgerCorruptionError("Malformed quota event")
            when = row["timestamp"]
            if state.last_event is not None and when < state.last_event:
                raise LedgerCorruptionError("Nonchronological quota events")
            event = row.get("event")
            if not isinstance(event, str):
                raise LedgerCorruptionError("Malformed quota event type")
            fields = {"event", "timestamp", "reservation"}
            if event == "cooldown":
                if set(row) != {"event", "timestamp", "until"} or not _finite_number(row["until"]) or row["until"] < when:
                    raise LedgerCorruptionError("Malformed cooldown event")
                state.cooldown_until = max(state.cooldown_until, row["until"])
            elif event in {"reservation", "error", "response"}:
                if event == "error":
                    fields.add("error_type")
                    if not isinstance(row.get("error_type"), str) or row["error_type"] not in SAFE_ERROR_TYPES:
                        raise LedgerCorruptionError("Unsafe quota error category")
                number = row.get("reservation")
                if set(row) != fields or type(number) is not int:
                    raise LedgerCorruptionError("Malformed reservation/outcome event")
                if event == "reservation":
                    earliest = max(state.cooldown_until, (state.last_start + self.min_interval_seconds)
                                   if state.last_start is not None else 0.0)
                    if number != state.count + 1 or (self.allowance > 0 and number > self.allowance) or when + 1e-6 < earliest:
                        raise LedgerCorruptionError("Invalid quota reservation sequence or pacing")
                    state.count = number
                    state.last_start = when
                    state.pending.add(number)
                elif number not in state.pending:
                    raise LedgerCorruptionError("Quota outcome has no pending reservation")
                else:
                    state.pending.remove(number)
            else:
                raise LedgerCorruptionError("Unknown quota event")
            state.last_event = when
        return state

    def _clock_diagnostics(self, wait: _ClockWait, operation: str, reason: str) -> dict:
        def finite(value):
            return value if value is not None and math.isfinite(value) else None

        return {
            "operation": operation, "reason_code": reason,
            "wall_delta_seconds": finite(wait.wall_delta),
            "monotonic_wait_seconds": finite(wait.waited),
            "recovery_timeout_seconds": self.clock_recovery_timeout_seconds,
        }

    def _clock_failure(self, wait: _ClockWait, operation: str, reason: str):
        diagnostics = self._clock_diagnostics(wait, operation, reason)
        self.clock_events.append({"event": "clock_error", **diagnostics})
        raise ClockError(diagnostics) from None

    def _read_clocks(self, wait: _ClockWait, operation: str, *,
                     after_sleep: bool, recovery_sleep: bool) -> tuple[float, float]:
        try:
            mono = self._monotonic()
        except Exception:
            self._clock_failure(wait, operation, "invalid_monotonic_clock")
        if not _finite_number(mono):
            self._clock_failure(wait, operation, "invalid_monotonic_clock")
        if wait.monotonic is not None:
            if mono < wait.monotonic or (after_sleep and mono == wait.monotonic):
                self._clock_failure(wait, operation, "invalid_monotonic_progress")
            if recovery_sleep:
                wait.waited += mono - wait.monotonic
        wait.monotonic = mono
        try:
            wall = self._clock()
        except Exception:
            wait.wall_delta = None
            self._clock_failure(wait, operation, "invalid_wall_clock")
        if not _finite_number(wall):
            wait.wall_delta = None
            self._clock_failure(wait, operation, "invalid_wall_clock")
        return wall, mono

    def _wait_for_clock(self, state: _State, operation: str, target: float = 0) -> float:
        """Reconcile under flock; only fault sleeps spend the operation's budget.

        Keep both the wall high-water mark and monotonic sleep deadlines. A wall
        jump cannot shorten an already required wait, nor hide a later rollback
        merely because the new reading is still above the last ledger event.
        """
        wait = _ClockWait()
        floor = state.last_event if state.last_event is not None else 0.0
        previous = None
        deadline = None
        recovering = after_sleep = recovery_sleep = False
        while True:
            wall, mono = self._read_clocks(
                wait, operation, after_sleep=after_sleep, recovery_sleep=recovery_sleep,
            )
            fault = wall < floor or (after_sleep and wall <= previous)
            if fault:
                if not recovering:
                    wait.wall_delta = wall - floor
                recovering = True
            if wait.waited > self.clock_recovery_timeout_seconds or (
                fault and wait.waited >= self.clock_recovery_timeout_seconds
            ):
                self._clock_failure(wait, operation, "clock_recovery_timeout")
            if recovering and not fault:
                self.clock_events.append({"event": "clock_recovered", **self._clock_diagnostics(
                    wait, operation, "clock_caught_up",
                )})
                recovering = False
            floor = max(floor, wall)
            # Anchor the initial pacing requirement, even during ledger catchup.
            if deadline is None:
                deadline = mono + max(0.0, target - wall)
                if not math.isfinite(deadline):
                    self._clock_failure(wait, operation, "invalid_monotonic_clock")
            remaining = max(target - wall, deadline - mono, 0.0)
            if not fault and remaining <= 0:
                return wall
            if fault:
                duration = min(max(floor - wall, 0.01), 1.0,
                               self.clock_recovery_timeout_seconds - wait.waited)
            else:
                if operation == "reservation":
                    operation = "pacing"
                duration = remaining
            # Also honor a recovery sleep's duration if the sleeper returns early.
            deadline = max(deadline, mono + duration)
            if not math.isfinite(deadline):
                self._clock_failure(wait, operation, "invalid_monotonic_clock")
            previous = wall
            self._sleep(duration)  # Deliberately hold the interprocess lock.
            after_sleep, recovery_sleep = True, fault

    def reserve(self) -> int:
        """Fsync one irreversible start reservation, then return its ordinal."""
        with self._locked() as (stream, state):
            if self.allowance > 0 and state.count >= self.allowance:
                raise QuotaExceeded("Local request allowance exhausted for this explicit window")
            target = max(state.cooldown_until, (state.last_start + self.min_interval_seconds)
                         if state.last_start is not None else 0.0)
            now = self._wait_for_clock(state, "reservation", target)
            number = state.count + 1
            self._append(stream, {"event": "reservation", "reservation": number, "timestamp": now})
            return number

    def _outcome(self, reservation: int, *, error_type: str | None = None, retry_after_seconds: float = 0) -> None:
        delay = parse_seconds(retry_after_seconds, "Retry-After", allow_zero=True)
        if error_type is not None and (not isinstance(error_type, str) or error_type not in SAFE_ERROR_TYPES):
            raise QuotaConfigError("Only safe public error categories may enter the quota ledger")
        with self._locked() as (stream, state):
            if type(reservation) is not int or reservation not in state.pending:
                raise QuotaError("Outcome must refer to a pending reservation")
            now = self._wait_for_clock(state, "outcome")
            row = {"event": "response" if error_type is None else "error", "reservation": reservation, "timestamp": now}
            if error_type is not None:
                row["error_type"] = error_type
            events = [row]
            if delay:
                until = now + delay
                if not math.isfinite(until):
                    raise QuotaConfigError("Retry-After exceeds finite wall time")
                events.append({"event": "cooldown", "timestamp": now, "until": until})
            self._append(stream, *events)

    def record_error(self, reservation: int, error_type: str, *, retry_after_seconds: float = 0) -> None:
        """Record only a whitelisted type; publish Retry-After to other callers."""
        if not isinstance(error_type, str):
            raise QuotaConfigError("Error category must be a safe public type label")
        self._outcome(reservation, error_type=error_type, retry_after_seconds=retry_after_seconds)

    def record_response(self, reservation: int) -> None:
        self._outcome(reservation)
