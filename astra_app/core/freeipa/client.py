import json
import logging
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import override

import requests
from django.conf import settings
from django.core.signals import setting_changed
from django.dispatch import receiver
from python_freeipa import ClientMeta, exceptions

from core.freeipa.circuit_breaker import _is_freeipa_availability_error, freeipa_breaker
from core.freeipa.e2e_registry import (
    get_e2e_auth_client,
    get_e2e_service_client,
    is_e2e_fake_freeipa_enabled,
)
from core.freeipa.exceptions import FreeIPAUnavailableError
from core.logging_extras import current_exception_log_fields

logger = logging.getLogger("core.backends")

_service_client_local = threading.local()
_viewer_username_local = threading.local()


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
    if isinstance(span.description, str) and span.description:
        suffix = f"[{rpc_method}]"
        if suffix not in span.description:
            span.description = f"{span.description} {suffix}"

    span.set_tag("freeipa.rpc_method", rpc_method)
    span.update_data(span_data)
    return response

def freeipa_request_timeout() -> tuple[int, int]:
    """The (connect, read) timeout for every request to FreeIPA."""
    return settings.FREEIPA_CONNECT_TIMEOUT_SECONDS, settings.FREEIPA_REQUEST_TIMEOUT_SECONDS


@contextmanager
def freeipa_user_call() -> Iterator[None]:
    """Gate a FreeIPA call made with a user's own credentials by the circuit breaker.

    These calls can't go through `_with_freeipa_service_client_retry`, which would re-login as the
    service account on `Unauthorized`. Logging is left to the caller, who knows the context.
    """
    if not freeipa_breaker.allow_request():
        raise FreeIPAUnavailableError("FreeIPA circuit breaker is open")

    try:
        yield
    except Exception as exc:
        if _is_freeipa_availability_error(exc):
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


def _build_freeipa_client() -> ClientMeta:
    client = ClientMeta(host=settings.FREEIPA_HOST, verify_ssl=settings.FREEIPA_VERIFY_SSL)
    client._session = _FreeIPATimeoutSession(freeipa_request_timeout())
    return client


def _get_freeipa_client(username: str, password: str) -> ClientMeta:
    if is_e2e_fake_freeipa_enabled():
        return get_e2e_auth_client(username=username, password=password)

    client = _build_freeipa_client()
    client.login(username, password)
    return client


def _get_freeipa_service_client_cached() -> ClientMeta:
    if hasattr(_service_client_local, "client"):
        client = _service_client_local.client
        if client is not None:
            return client

    if is_e2e_fake_freeipa_enabled():
        client = get_e2e_service_client()
        _service_client_local.client = client
        return client

    client = _get_freeipa_client(settings.FREEIPA_SERVICE_USER, settings.FREEIPA_SERVICE_PASSWORD)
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


def _with_freeipa_service_client_retry[T](get_client: Callable[[], ClientMeta], fn: Callable[[ClientMeta], T]) -> T:
    """Run `fn` with the service client; the single place FreeIPA RPC failures are logged.

    Re-logs in once when the cached session has expired, and feeds the
    circuit breaker so callers fail fast while FreeIPA is unreachable.
    """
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
        if _is_freeipa_availability_error(exc):
            freeipa_breaker.record_failure()

        if isinstance(exc, exceptions.BadRequest) and "no modifications to be performed" in str(exc).lower():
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
    "_build_freeipa_client",
    "_freeipa_rpc_span_data_from_body",
    "_get_freeipa_client",
    "_get_freeipa_service_client_cached",
    "clear_freeipa_service_client_cache",
    "freeipa_request_timeout",
    "freeipa_user_call",
    "set_current_viewer_username",
    "clear_current_viewer_username",
    "_get_current_viewer_username",
    "_with_freeipa_service_client_retry",
]
