import logging
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

import requests
from django.conf import settings

from core.cache_tools import state_cache
from core.freeipa.exceptions import FreeIPAUnavailableError

logger = logging.getLogger("core.backends")

# How long the open marker outlives its cooldown. Past the cooldown it means
# "half-open", so it must survive until a probe succeeds.
_HALF_OPEN_RETENTION_SECONDS = 3600


@dataclass(eq=False)
class _CircuitBreaker:
    """Cache-backed breaker shared by all workers.

    It opens after FREEIPA_CIRCUIT_BREAKER_CONSECUTIVE_FAILURES availability
    failures. When the cooldown ends it goes half-open: one request probes
    FreeIPA while the rest keep failing fast, and the probe's outcome closes
    or reopens the breaker. Cache errors never break requests: the breaker
    then just stays closed.
    """

    name: str
    open_key: str
    failures_key: str
    # Read lazily so override_settings applies.
    cooldown_seconds: Callable[[], int]
    # Process-local (shared by this worker's threads): set when this process left
    # state in the cache that a success must clear, so `reset` can skip the cache otherwise.
    _needs_reset: threading.Event = field(default_factory=threading.Event, init=False, repr=False)

    def _log_transition(self, *, from_state: str, to_state: str, failure_count: int) -> None:
        cooldown_seconds = self.cooldown_seconds()
        # Only the start of an outage is an error: every failed probe reopens the breaker while it lasts.
        level = logging.ERROR if (from_state, to_state) == ("closed", "open") else logging.WARNING
        logger.log(
            level,
            "astra.freeipa.circuit_breaker.transition breaker_name=%s from_state=%s to_state=%s failure_count=%d cooldown_seconds=%d",
            self.name,
            from_state,
            to_state,
            failure_count,
            cooldown_seconds,
            extra={
                "event": "astra.freeipa.circuit_breaker.transition",
                "component": "freeipa",
                "from_state": from_state,
                "to_state": to_state,
                "outcome": "transition",
                "correlation_id": "freeipa.circuit_breaker",
                "breaker_name": self.name,
                "failure_count": failure_count,
                "cooldown_seconds": cooldown_seconds,
            },
        )

    @property
    def _probe_key(self) -> str:
        return f"{self.open_key}:probe"

    def _open_until(self) -> float | None:
        """When the cooldown ends, or None if the breaker is closed.

        The marker outlives its cooldown: a past value means half-open, so
        the breaker keeps failing fast until a probe succeeds.
        """
        try:
            return state_cache.get(self.open_key)
        except Exception:  # noqa: BLE001  the breaker's own state store is best-effort; logging every call would flood on a cache outage
            return None

    def is_open(self) -> bool:
        """Whether callers should degrade now. False while half-open, so a request can probe."""
        open_until = self._open_until()
        return open_until is not None and time.time() < open_until

    def allow_request(self) -> bool:
        """Whether this request may call FreeIPA. Costs one statement while closed.

        After the cooldown exactly one request wins the probe lease; the rest
        keep failing fast until the probe succeeds (`reset`) or fails (`record_failure`).
        """
        open_until = self._open_until()
        if open_until is None:
            return True
        if time.time() < open_until:
            return False

        try:
            if not state_cache.add(self._probe_key, True, timeout=self.cooldown_seconds()):
                return False
        except Exception:  # noqa: BLE001  state store is best-effort (see _open_until); let the request probe
            return True

        self._needs_reset.set()
        self._log_transition(from_state="open", to_state="half_open", failure_count=0)
        return True

    def open(self, *, failure_count: int = 0) -> None:
        open_until = self._open_until()
        if open_until is not None and time.time() < open_until:
            return

        cooldown = self.cooldown_seconds()
        try:
            state_cache.set(self.open_key, time.time() + cooldown, timeout=cooldown + _HALF_OPEN_RETENTION_SECONDS)
        except Exception:  # noqa: BLE001  state store is best-effort (see _open_until)
            return

        self._needs_reset.set()
        self._log_transition(
            from_state="closed" if open_until is None else "half_open",
            to_state="open",
            failure_count=failure_count,
        )

    def reset(self) -> None:
        """Clear failures and the open marker after a success.

        Only touches the cache when this process recorded a failure, opened the
        breaker or won a probe, so a success on a healthy breaker costs nothing
        extra. Failures recorded by another worker expire by themselves after the cooldown.
        """
        if not self._needs_reset.is_set():
            return
        # Clear before deleting so a failure recorded meanwhile is not forgotten.
        self._needs_reset.clear()

        try:
            was_open = state_cache.get(self.open_key) is not None
            state_cache.delete_many([self.failures_key, self.open_key, self._probe_key])
        except Exception:  # noqa: BLE001  state store is best-effort (see _open_until); retried on the next success
            self._needs_reset.set()
            return

        if was_open:
            self._log_transition(from_state="open", to_state="closed", failure_count=0)

    def record_failure(self) -> None:
        """Count an availability failure; the count lives one cooldown from its latest write."""
        self._needs_reset.set()
        try:
            open_until = state_cache.get(self.open_key)
            if open_until is None:
                # Not `incr`: it rewrites the counter with the cache's default timeout, so a
                # failure from a process that then exits would linger for that long.
                failures = int(state_cache.get(self.failures_key) or 0) + 1
                state_cache.set(self.failures_key, failures, timeout=self.cooldown_seconds())
        except Exception:  # noqa: BLE001  state store is best-effort (see _open_until)
            return

        # A failure once the cooldown has passed is the probe failing: reopen at once.
        if open_until is not None or failures >= settings.FREEIPA_CIRCUIT_BREAKER_CONSECUTIVE_FAILURES:
            self.open(failure_count=0 if open_until is not None else failures)


freeipa_breaker = _CircuitBreaker(
    name="freeipa.general",
    open_key="freeipa_circuit_open",
    failures_key="freeipa_circuit_consecutive_failures",
    cooldown_seconds=lambda: settings.FREEIPA_CIRCUIT_BREAKER_COOLDOWN_SECONDS,
)

# Elections fail closed on their own breaker, so an elections outage window is
# tuned independently of the general one.
elections_freeipa_breaker = _CircuitBreaker(
    name="freeipa.elections",
    open_key="freeipa_elections_circuit_open",
    failures_key="freeipa_elections_circuit_consecutive_failures",
    cooldown_seconds=lambda: settings.ELECTION_FREEIPA_CIRCUIT_BREAKER_SECONDS,
)


FREEIPA_AVAILABILITY_ERRORS = (
    FreeIPAUnavailableError,
    requests.exceptions.Timeout,
    requests.exceptions.ConnectionError,
    requests.exceptions.SSLError,
    socket.timeout,
)


def is_freeipa_availability_error(exc: Exception) -> bool:
    """Whether `exc` means FreeIPA is unreachable (including an open breaker)."""
    return isinstance(exc, FREEIPA_AVAILABILITY_ERRORS)


__all__ = [
    "FREEIPA_AVAILABILITY_ERRORS",
    "is_freeipa_availability_error",
    "elections_freeipa_breaker",
    "freeipa_breaker",
]
