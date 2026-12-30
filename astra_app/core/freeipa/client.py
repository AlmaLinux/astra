import json
import logging
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import override

import requests
from django.conf import settings
from django.core.signals import setting_changed
from django.dispatch import receiver
from python_freeipa import ClientMeta, exceptions
from urllib3.exceptions import ConnectTimeoutError, MaxRetryError, NewConnectionError
from urllib3.exceptions import SSLError as Urllib3SSLError

from core.freeipa.circuit_breaker import freeipa_breaker, is_freeipa_availability_error
from core.freeipa.e2e_registry import (
    get_e2e_auth_client,
    get_e2e_service_client,
    is_e2e_fake_freeipa_enabled,
)
from core.freeipa.exceptions import FreeIPAUnavailableError
from core.freeipa.hosts import parse_freeipa_hosts
from core.logging_extras import current_exception_log_fields

logger = logging.getLogger("core.backends")

_service_client_local = threading.local()
_viewer_username_local = threading.local()

# Threads of one worker that may serve anonymous requests needing FreeIPA: half of gunicorn's `threads`,
# so a slow FreeIPA and strangers' requests together always leave the rest to signed-in users.
_anonymous_slots = threading.BoundedSemaphore(2)
# Per thread, the current web request: unset outside one, so commands and startup are never capped.
_web_request_local = threading.local()


@dataclass
class WebRequestFreeIPA:
    """What one web request holds of the anonymous FreeIPA cap."""

    holds_slot: bool = False
    refused: bool = False


@contextmanager
def freeipa_web_request() -> Iterator[WebRequestFreeIPA]:
    """Scope one web request for the anonymous cap.

    The first FreeIPA call of an anonymous request takes a slot and keeps it until the request ends, so
    a request is only ever refused before it has changed anything in FreeIPA, never between two writes.
    """
    if hasattr(_web_request_local, "state"):
        # A request made from inside another on this thread (the test client) shares its slot.
        yield _web_request_local.state
        return
    state = WebRequestFreeIPA()
    _web_request_local.state = state
    try:
        yield state
    finally:
        del _web_request_local.state
        if state.holds_slot:
            _anonymous_slots.release()


def _take_anonymous_slot() -> None:
    """Admit this thread's FreeIPA call, or raise FreeIPAUnavailableError when the cap stays full."""
    if not hasattr(_web_request_local, "state") or _get_current_viewer_username() is not None:
        return
    state: WebRequestFreeIPA = _web_request_local.state
    if state.holds_slot:
        return
    # A refusal is final for the request: a later call must not succeed after a skipped one.
    if not state.refused:
        if _anonymous_slots.acquire(timeout=settings.FREEIPA_ANONYMOUS_WAIT_SECONDS):
            state.holds_slot = True
            return
        state.refused = True
        # Imported here because it loads models, and this module is also imported before Django is set up.
        from core.rate_limit import claim_once

        # An error once an hour, so a person hears of it: FreeIPA answering slowly opens no circuit breaker.
        first = claim_once("freeipa.anonymous_cap.alerted", ttl_seconds=60 * 60)
        logger.log(
            logging.ERROR if first else logging.WARNING,
            "astra.freeipa.anonymous_cap_exhausted",
            extra={"event": "astra.freeipa.anonymous_cap_exhausted", "component": "freeipa", "outcome": "refused"},
        )
    raise FreeIPAUnavailableError("Too many anonymous requests are waiting on FreeIPA")


def _freeipa_rpc_span_data_from_body(body: object) -> dict[str, object] | None:
    if isinstance(body, bytes):
        try:
            body_text = body.decode("utf-8")
        except UnicodeDecodeError:
            return None
    elif isinstance(body, str):
        body_text = body
    else:
        return None

    try:
        payload = json.loads(body_text)
    except (TypeError, ValueError):
        return None

    if not isinstance(payload, dict):
        return None

    method = payload.get("method")
    if not isinstance(method, str):
        return None

    normalized_method = method.strip()
    if not normalized_method:
        return None

    span_data: dict[str, object] = {"freeipa.rpc_method": normalized_method}
    params = payload.get("params")
    if isinstance(params, list):
        if params and isinstance(params[0], list):
            span_data["freeipa.rpc_arg_count"] = len(params[0])
        if len(params) > 1 and isinstance(params[1], dict):
            # Only key names: option values include passwords and OTP seeds, which must never reach Sentry.
            span_data["freeipa.rpc_option_keys"] = sorted(str(key) for key in params[1])

    return span_data


def _freeipa_response_size_bytes(response: requests.Response) -> int | None:
    content_length = response.headers.get("Content-Length") if response.headers is not None else None
    if isinstance(content_length, str):
        normalized_content_length = content_length.strip()
        if normalized_content_length:
            try:
                parsed_content_length = int(normalized_content_length)
            except ValueError:
                parsed_content_length = None
            if parsed_content_length is not None and parsed_content_length >= 0:
                return parsed_content_length

    buffered_content = getattr(response, "_content", None)
    if isinstance(buffered_content, bytes):
        return len(buffered_content)

    return None


def _annotate_freeipa_response_span(response: requests.Response, *_args: object, **_kwargs: object) -> requests.Response:
    raw_response = response.raw
    connection = getattr(raw_response, "connection", None) or getattr(raw_response, "_connection", None)
    span = getattr(connection, "_sentrysdk_span", None)
    if span is None:
        return response

    request_body = response.request.body if response.request is not None else None
    span_data = _freeipa_rpc_span_data_from_body(request_body)
    if span_data is None:
        return response

    response_size_bytes = _freeipa_response_size_bytes(response)
    if response_size_bytes is not None:
        span_data["freeipa.rpc_response_bytes"] = response_size_bytes

    rpc_method = span_data["freeipa.rpc_method"]
    span.name = f"{span.name} [{rpc_method}]"
    span.set_attributes(span_data)
    return response

def freeipa_request_timeout() -> tuple[int, int]:
    """The (connect, read) timeout for every request to FreeIPA."""
    return settings.FREEIPA_CONNECT_TIMEOUT_SECONDS, settings.FREEIPA_REQUEST_TIMEOUT_SECONDS


@contextmanager
def freeipa_user_call() -> Iterator[None]:
    """Gate a FreeIPA call made with a user's own credentials by the circuit breaker.

    These calls can't go through `with_freeipa_service_client_retry`, which would re-login as the
    service account on `Unauthorized`. Logging is left to the caller, who knows the context.
    """
    # Before the breaker: a refused call must neither count as a failure nor keep the half-open probe.
    _take_anonymous_slot()
    if not freeipa_breaker.allow_request():
        raise FreeIPAUnavailableError("FreeIPA circuit breaker is open")

    try:
        yield
    except Exception as exc:
        if is_freeipa_availability_error(exc):
            freeipa_breaker.record_failure()
        else:
            # FreeIPA answered (e.g. a wrong password), which is all the breaker asks.
            freeipa_breaker.reset()
        raise
    freeipa_breaker.reset()


class _FreeIPATimeoutSession(requests.Session):
    def __init__(self, default_timeout: float | tuple[float, float]) -> None:
        super().__init__()
        self.default_timeout = default_timeout
        self.hooks["response"].append(_annotate_freeipa_response_span)

    @override
    def request(self, method: str, url: str, **kwargs: object) -> requests.Response:
        if "timeout" not in kwargs or kwargs.get("timeout") is None:
            kwargs["timeout"] = self.default_timeout
        return super().request(method, url, **kwargs)


def is_connect_failure(exc: Exception) -> bool:
    """Whether `exc` happened before the request was sent, so repeating it on another host can't duplicate a write.

    A dropped connection or a read timeout is not one: the server may already have applied the change.
    """
    if isinstance(exc, requests.exceptions.ConnectTimeout):
        return True
    if isinstance(exc, requests.exceptions.ConnectionError) and exc.args and isinstance(exc.args[0], MaxRetryError):
        return isinstance(exc.args[0].reason, NewConnectionError | ConnectTimeoutError | Urllib3SSLError)
    return False


def try_freeipa_hosts[T](
    attempt: Callable[[str], T], *, retry_on: Callable[[Exception], bool], first_host: str | None = None
) -> T:
    """Run `attempt` against the configured hosts in order and return the first result.

    Moves on to the next host only when `retry_on` accepts the error; the last host's error
    (or any other error) propagates, so callers and the circuit breaker see one failure per call.
    `first_host` (when configured) is tried first, then the rest in their configured order.
    """
    hosts = parse_freeipa_hosts(settings.FREEIPA_HOST)
    if first_host in hosts:
        hosts = (first_host, *(host for host in hosts if host != first_host))
    failed: list[tuple[str, Exception]] = []
    for host in hosts[:-1]:
        try:
            result = attempt(host)
        except Exception as exc:
            if not retry_on(exc):
                raise
            failed.append((host, exc))
        else:
            break
    else:
        host = hosts[-1]
        result = attempt(host)

    for failed_host, exc in failed:
        logger.warning(
            "astra.freeipa.failover failed_host=%s host_used=%s error_type=%s",
            failed_host,
            host,
            type(exc).__name__,
            extra={
                "event": "astra.freeipa.failover",
                "component": "freeipa",
                "outcome": "failover",
                "correlation_id": "freeipa.failover",
                "failed_host": failed_host,
                "host_used": host,
                "error_type": type(exc).__name__,
            },
        )
    return result


def build_freeipa_client(first_host: str | None = None) -> ClientMeta:
    """A client that tries the configured hosts in order.

    Pass the `current_host` of the client that just wrote something this client must see (a temporary
    password): replicas lag, so the follow-up call has to start on the host that took the write.

    python-freeipa routes every connecting call (login, change_password) through
    `_wrap_in_dns_discovery`; replacing it on the instance applies our ordered failover without
    DNS discovery. After a success the client stays on that host for its RPC calls (`current_host`).
    """
    if is_e2e_fake_freeipa_enabled():
        return get_e2e_service_client()

    client = ClientMeta(host=parse_freeipa_hosts(settings.FREEIPA_HOST)[0], verify_ssl=settings.FREEIPA_VERIFY_SSL)
    client._session = _FreeIPATimeoutSession(freeipa_request_timeout())

    def failover_wrap[T](function: Callable[..., T], *args: object, **kwargs: object) -> T:
        def attempt(host: str) -> T:
            client._current_host = host
            return function(*args, **kwargs)

        # Logging in changes nothing, so any availability error may move on. Other calls (a password
        # change) may already have been applied, so only a failure to connect may.
        retry_on = is_freeipa_availability_error if function == client._login else is_connect_failure
        return try_freeipa_hosts(attempt, retry_on=retry_on, first_host=first_host)

    client._wrap_in_dns_discovery = failover_wrap
    return client


def get_freeipa_client(username: str, password: str, *, first_host: str | None = None) -> ClientMeta:
    """Log in as the user; `first_host` as for `build_freeipa_client`."""
    if is_e2e_fake_freeipa_enabled():
        return get_e2e_auth_client(username=username, password=password)

    client = build_freeipa_client(first_host)
    client.login(username, password)
    return client


def _get_freeipa_service_client_cached() -> ClientMeta:
    if hasattr(_service_client_local, "client"):
        return _service_client_local.client

    if is_e2e_fake_freeipa_enabled():
        client = get_e2e_service_client()
        _service_client_local.client = client
        return client

    client = get_freeipa_client(settings.FREEIPA_SERVICE_USER, settings.FREEIPA_SERVICE_PASSWORD)
    _service_client_local.client = client
    return client


def clear_freeipa_service_client_cache() -> None:
    if hasattr(_service_client_local, "client"):
        delattr(_service_client_local, "client")


@receiver(setting_changed)
def _clear_service_client_on_fake_freeipa_toggle(*, setting: str, **kwargs: object) -> None:
    # The cached client is either real or fake; override_settings flipping the
    # mode must not keep handing out the other kind (it would hit live FreeIPA).
    if setting in {"ASTRA_E2E_MODE", "ASTRA_E2E_FAKE_FREEIPA_ENABLED"}:
        clear_freeipa_service_client_cache()



def set_current_viewer_username(username: str | None) -> None:
    if username is None:
        if hasattr(_viewer_username_local, "username"):
            delattr(_viewer_username_local, "username")
        return

    normalized = str(username).strip()
    if not normalized:
        if hasattr(_viewer_username_local, "username"):
            delattr(_viewer_username_local, "username")
        return

    _viewer_username_local.username = normalized


def clear_current_viewer_username() -> None:
    if hasattr(_viewer_username_local, "username"):
        delattr(_viewer_username_local, "username")


def _get_current_viewer_username() -> str | None:
    if not hasattr(_viewer_username_local, "username"):
        return None

    username = _viewer_username_local.username
    if isinstance(username, str) and username.strip():
        return username
    return None


def is_freeipa_noop(exc: Exception) -> bool:
    """FreeIPA refuses a write of what is already there."""
    return isinstance(exc, exceptions.BadRequest) and "no modifications to be performed" in str(exc).lower()


def with_freeipa_service_client_retry[T](get_client: Callable[[], ClientMeta], fn: Callable[[ClientMeta], T]) -> T:
    """Run `fn` with the service client; the single place FreeIPA RPC failures are logged.

    Re-logs in once when the cached session has expired, and feeds the
    circuit breaker so callers fail fast while FreeIPA is unreachable.
    """
    _take_anonymous_slot()
    if not freeipa_breaker.allow_request():
        raise FreeIPAUnavailableError("FreeIPA circuit breaker is open")

    try:
        try:
            result = fn(get_client())
        except exceptions.Unauthorized:
            clear_freeipa_service_client_cache()
            result = fn(get_client())
    except Exception as exc:
        if isinstance(exc, exceptions.PasswordExpired):
            clear_freeipa_service_client_cache()
        if is_freeipa_availability_error(exc):
            # The cached client is stuck to its host; the next login must start again from the first one.
            clear_freeipa_service_client_cache()
            freeipa_breaker.record_failure()

        if is_freeipa_noop(exc):
            logger.info("FreeIPA service account operation was a no-op: %s", exc, extra=current_exception_log_fields())
        elif isinstance(exc, exceptions.PasswordExpired):
            logger.exception("FreeIPA service account password expired: %s", exc, extra=current_exception_log_fields())
        else:
            logger.exception("FreeIPA service account operation failed: %s", exc, extra=current_exception_log_fields())
        raise

    freeipa_breaker.reset()
    return result


__all__ = [
    "_annotate_freeipa_response_span",
    "_FreeIPATimeoutSession",
    "build_freeipa_client",
    "_freeipa_rpc_span_data_from_body",
    "get_freeipa_client",
    "_get_freeipa_service_client_cached",
    "clear_freeipa_service_client_cache",
    "freeipa_request_timeout",
    "freeipa_user_call",
    "freeipa_web_request",
    "is_connect_failure",
    "set_current_viewer_username",
    "try_freeipa_hosts",
    "clear_current_viewer_username",
    "_get_current_viewer_username",
    "with_freeipa_service_client_retry",
]
