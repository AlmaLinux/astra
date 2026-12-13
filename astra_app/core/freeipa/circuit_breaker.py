import logging
import socket
from collections.abc import Callable
from dataclasses import dataclass

import requests
from django.conf import settings
from django.core.cache import cache

from core.freeipa.exceptions import FreeIPAUnavailableError

logger = logging.getLogger("core.backends")


@dataclass(frozen=True)
class _CircuitBreaker:
    """Cache-backed breaker shared by all workers.

    It opens after FREEIPA_CIRCUIT_BREAKER_CONSECUTIVE_FAILURES availability
    failures and closes on the next success or when its cooldown expires.
    Cache errors never break requests: the breaker then just stays closed.
    """

    name: str
    open_key: str
    failures_key: str
    # Read lazily so override_settings applies.
    cooldown_seconds: Callable[[], int]

    def _log_transition(self, *, from_state: str, to_state: str, failure_count: int) -> None:
        cooldown_seconds = self.cooldown_seconds()
        logger.warning(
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

    def is_open(self) -> bool:
        try:
            return bool(cache.get(self.open_key))
        except Exception:
            return False

    def open(self, *, failure_count: int = 0) -> None:
        was_open = self.is_open()
        try:
            cache.add(self.open_key, True, timeout=self.cooldown_seconds())
        except Exception:
            return

        if not was_open and self.is_open():
            self._log_transition(from_state="closed", to_state="open", failure_count=failure_count)

    def reset(self) -> None:
        was_open = self.is_open()
        try:
            cache.delete(self.failures_key)
            cache.delete(self.open_key)
        except Exception:
            return

        if was_open:
            self._log_transition(from_state="open", to_state="closed", failure_count=0)

    def record_failure(self) -> None:
        try:
            cache.add(self.failures_key, 0, timeout=self.cooldown_seconds())
            failures = int(cache.incr(self.failures_key))
        except Exception:
            return

        if failures >= settings.FREEIPA_CIRCUIT_BREAKER_CONSECUTIVE_FAILURES:
            self.open(failure_count=failures)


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


def _is_freeipa_availability_error(exc: Exception) -> bool:
    """Whether `exc` means FreeIPA is unreachable (including an open breaker)."""
    return isinstance(
        exc,
        (
            FreeIPAUnavailableError,
            requests.exceptions.Timeout,
            requests.exceptions.ConnectionError,
            requests.exceptions.SSLError,
            socket.timeout,
        ),
    )


__all__ = [
    "_is_freeipa_availability_error",
    "elections_freeipa_breaker",
    "freeipa_breaker",
]
