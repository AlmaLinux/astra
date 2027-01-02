import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import override
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import sentry_sdk
from django.conf import settings
from django.contrib.auth import get_user as django_get_user
from django.contrib.auth.models import AnonymousUser
from django.contrib.auth.views import redirect_to_login
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpRequest, HttpResponse
from django.middleware.csp import ContentSecurityPolicyMiddleware as DjangoContentSecurityPolicyMiddleware
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import patch_cache_control
from django.utils.deprecation import MiddlewareMixin
from django.utils.functional import SimpleLazyObject
from django.views.decorators.csrf import requires_csrf_token

from config.logging_context import RequestLogContext, reset_request_log_context, set_request_log_context
from core.auth_throttle import endpoint_name, release_password_guess_reservations
from core.email_context import support_email_address
from core.freeipa.auth_backend import (
    SESSION_CHECKED_AT_KEY,
    SESSION_CREDENTIAL_FINGERPRINT_KEY,
    SESSION_USERNAME_KEY,
    credential_fingerprint,
)
from core.freeipa.circuit_breaker import freeipa_breaker, is_freeipa_availability_error
from core.freeipa.client import (
    clear_current_viewer_username,
    clear_freeipa_service_client_cache,
    freeipa_web_request,
    set_current_viewer_username,
)
from core.freeipa.user import DegradedFreeIPAUser, FreeIPAUser
from core.freeipa.utils import invalidate_user_cache
from core.logging_extras import current_exception_log_fields, exception_log_fields, redact_url_secrets
from core.rate_limit import request_client_ip
from core.text import normalize_str
from core.views_utils import RequestThrottled, get_username, json_error, try_get_username_from_user

logger = logging.getLogger(__name__)
access_logger = logging.getLogger("astra.access")
_ACCESS_LOG_TEMPLATE = '%({x-forwarded-for}i)s %(l)s %(u)s %(t)s "%(r)s" %(s)s %(b)s "%(f)s" "%(a)s"'
# Every access-log argument is shipped to Sentry Logs, so the atoms are an allow-list of exactly
# what the template references. Copying the WSGI environ (which under runserver includes the process
# environment) or response headers (a login redirect's Location) would export secrets.


def _format_access_log_timestamp() -> str:
    return timezone.now().strftime("[%d/%b/%Y:%H:%M:%S %z]")


def _response_body_size(response: HttpResponse | None) -> str:
    if response is None:
        return "-"

    explicit_length = normalize_str(response.get("Content-Length"))
    if explicit_length:
        return explicit_length

    try:
        return str(len(response.content))
    except AttributeError:  # streaming responses have no content
        return "-"


def _build_access_log_atoms(
    request,
    *,
    status_code: int,
    response: HttpResponse | None,
    client_ip: str | None,
    user_id: str | None,
) -> dict[str, object]:
    query_string = redact_url_secrets(str(request.META.get("QUERY_STRING") or ""))
    request_path = redact_url_secrets(request.path)
    full_path = request_path if not query_string else f"{request_path}?{query_string}"
    request_line = f"{request.method} {full_path} HTTP/1.1"
    # The page a secret link leads to is the next request's (same-origin) Referer.
    referer = redact_url_secrets(str(request.META.get("HTTP_REFERER") or "-"))
    user_agent = str(request.META.get("HTTP_USER_AGENT") or "-")
    remote_host = client_ip or "-"

    return {
        "l": "-",
        "u": user_id or "-",
        "t": _format_access_log_timestamp(),
        "r": request_line,
        "s": status_code,
        "b": _response_body_size(response),
        "f": referer,
        "a": user_agent,
        "{x-forwarded-for}i": str(request.META.get("HTTP_X_FORWARDED_FOR") or remote_host),
    }


def _wants_json_response(request) -> bool:
    """True when the client expects a JSON response (API call, .json endpoint)."""
    accept = str(request.headers.get("Accept") or "")
    # A bare HttpRequest (not built from a WSGI/ASGI environ) leaves content_type as None.
    content_type = request.content_type or ""
    return (
        request.path_info.endswith(".json")
        or "application/json" in accept
        or content_type.startswith("application/json")
    )


def _degraded_session_user(request: HttpRequest, username: str) -> DegradedFreeIPAUser | AnonymousUser:
    """The session's user while FreeIPA cannot be asked, if the session passed a check recently.

    Degraded mode skips the password and active-state checks, so a session that was revoked
    meanwhile (password changed, account disabled) must not get back in just because FreeIPA is down.
    """
    if time.time() - request.session.get(SESSION_CHECKED_AT_KEY, 0) > settings.SESSION_FRESHNESS_SECONDS:
        return AnonymousUser()
    return DegradedFreeIPAUser(username)


def _lazy_request_user(request: HttpRequest) -> SimpleLazyObject:
    """A `request.user` resolved on first use, during which `request.user` itself reads as anonymous.

    Sentry reads `request.user` for every error it records. For an error logged by the lookup itself,
    that would start the lookup again, log again, and so on: one request then hangs and floods Sentry.
    """

    def resolve() -> object:
        current_user = request.user
        request.user = AnonymousUser()
        try:
            return _get_freeipa_or_default_user(request)
        finally:
            request.user = current_user

    return SimpleLazyObject(resolve)


def _get_freeipa_or_default_user(request):
    # Prefer Django's standard session-based user restoration first.
    user = django_get_user(request)
    if user.is_authenticated:
        return user

    # If this is a FreeIPA session, we store the username directly so it survives reloads.
    username = request.session.get(SESSION_USERNAME_KEY)

    if username:
        # Changes made directly in FreeIPA only reach the user cache when its entry expires (an hour).
        # Re-read at most once per window so a lock or password change ends sessions promptly.
        # The read comes first because DatabaseCache.add counts the whole cache table on every call,
        # and nearly every request is inside the window. The add keeps the once-per-window race atomic.
        freshness_key = f"astra:session-freshness:{username}"
        if cache.get(freshness_key) is None and cache.add(
            freshness_key, True, timeout=settings.SESSION_FRESHNESS_SECONDS
        ):
            invalidate_user_cache(username)
        try:
            # The viewer is the session owner, so privacy redaction leaves their own record intact.
            freeipa_user = FreeIPAUser.get(username)
        except Exception as exc:
            if is_freeipa_availability_error(exc):
                return _degraded_session_user(request, username)
            raise
        if freeipa_user is None:
            return AnonymousUser()
        # A missing stored fingerprint (session from before fingerprints) fails the comparison on purpose.
        if (
            not freeipa_user.is_active
            or request.session.get(SESSION_CREDENTIAL_FINGERPRINT_KEY) != credential_fingerprint(freeipa_user)
        ):
            request.session.flush()
            return AnonymousUser()
        # Renewed at half the window so a session in regular use is always inside it, without a write per request.
        now = int(time.time())
        if now - request.session.get(SESSION_CHECKED_AT_KEY, 0) >= settings.SESSION_FRESHNESS_SECONDS // 2:
            request.session[SESSION_CHECKED_AT_KEY] = now
        return freeipa_user

    return user


class FreeIPAAuthenticationMiddleware:
    """Authentication middleware that can restore FreeIPA users without a DB row.

    Django's default AuthenticationMiddleware restores the user via backend.get_user(user_id).
    Our backend historically needed an in-memory id->username cache; this middleware prefers the
    username stored in session during login.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # If an upstream middleware already attached an authenticated user,
        # preserve it. Otherwise, wrap request.user so we can restore a FreeIPA
        # user from session-stored username even if Django resolves to
        # AnonymousUser (e.g. when no DB row exists).
        upstream_user = getattr(request, "user", None)
        upstream_is_authenticated = False
        if upstream_user is not None and not isinstance(upstream_user, SimpleLazyObject):
            try:
                upstream_is_authenticated = bool(getattr(upstream_user, "is_authenticated", False))
            except Exception:  # noqa: BLE001  an unresolvable upstream user counts as unauthenticated
                upstream_is_authenticated = False

        # Read session username once; used for both user restoration and viewer context.
        session_username: str | None = request.session.get(SESSION_USERNAME_KEY)

        if not upstream_is_authenticated:
            if session_username and freeipa_breaker.is_open():
                request.user = _degraded_session_user(request, session_username)
            else:
                request.user = _lazy_request_user(request)

        # Expose the viewer username to the FreeIPAUser ingestion boundary so
        # privacy redaction (fasIsPrivate) can happen at initialization time.
        #
        # Important: do not force evaluation of `request.user` here when it's a
        # SimpleLazyObject; that evaluation may trigger FreeIPAUser.get() before
        # the viewer context is set.
        viewer_username = get_username(request, allow_user_fallback=False) or None
        if not viewer_username and upstream_is_authenticated:
            viewer_username = try_get_username_from_user(upstream_user) or None
        set_current_viewer_username(viewer_username)

        # Activate the user's timezone for this request so template tags/filters
        # (and timezone.localtime) reflect the user's configured FreeIPA timezone.
        activated = False
        try:
            tz_name = ""
            try:
                user = request.user
            except Exception as exc:
                if session_username and is_freeipa_availability_error(exc):
                    user = _degraded_session_user(request, session_username)
                    request.user = user
                else:
                    raise

            if isinstance(user, DegradedFreeIPAUser):
                return self.get_response(request)
            if isinstance(user, FreeIPAUser):
                tz_name = user.timezone

            if not tz_name:
                tz_name = settings.TIME_ZONE

            try:
                timezone.activate(ZoneInfo(tz_name))
            except (ZoneInfoNotFoundError, ValueError):
                timezone.activate(ZoneInfo("UTC"))

            activated = True
            return self.get_response(request)
        finally:
            if activated:
                timezone.deactivate()
            clear_current_viewer_username()


class FreeIPAServiceClientReuseMiddleware:
    """Request-scoped reuse of the FreeIPA service client.

    Service-account operations can happen multiple times per request
    (profile page + groups + permissions, etc.). Reusing the logged-in client
    reduces repeated logins, but we must prevent reuse across requests.

    It also scopes the anonymous FreeIPA cap (`freeipa_web_request`): a refused request is answered 503
    whatever the view made of it, since a swallowed refusal would read as "no such account".
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # Default to reusing the service client across requests (per worker
        # thread) to cut down on repeated admin logins. If you run an async
        # server with concurrent requests in the same thread and see issues,
        # set FREEIPA_SERVICE_CLIENT_REUSE_ACROSS_REQUESTS=0.
        if not settings.FREEIPA_SERVICE_CLIENT_REUSE_ACROSS_REQUESTS:
            clear_freeipa_service_client_cache()
        try:
            with freeipa_web_request() as freeipa:
                response = self.get_response(request)
            return _freeipa_unavailable_response(request) if freeipa.refused else response
        finally:
            if not settings.FREEIPA_SERVICE_CLIENT_REUSE_ACROSS_REQUESTS:
                clear_freeipa_service_client_cache()


class StaleRequestMiddleware:
    """Drop a request that already waited too long for an app thread, before any work is done for it.

    Under overload the queue would otherwise be served in order, mostly to clients that gave up.
    Signed-in users may wait longer, so they are served first; the cookie is not checked, as it only
    decides who is shed first. The reverse proxy stamps `X-Request-Start` (Unix milliseconds); without
    a usable one nothing is dropped.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not self._waited_too_long(request):
            return self.get_response(request)

        response = HttpResponse(status=503)
        response["Retry-After"] = str(settings.REQUEST_QUEUE_MAX_SECONDS)
        return without_django_error_log(response)

    @staticmethod
    def _waited_too_long(request: HttpRequest) -> bool:
        try:
            started_ms = int(request.META.get("HTTP_X_REQUEST_START", ""))
        except ValueError:
            return False

        max_seconds = (
            settings.REQUEST_QUEUE_MAX_SIGNED_IN_SECONDS
            if settings.SESSION_COOKIE_NAME in request.COOKIES
            else settings.REQUEST_QUEUE_MAX_SECONDS
        )
        # Integers on the left: an absurd header value must not overflow a float.
        return time.time_ns() // 1_000_000 - started_ms > max_seconds * 1000


class PasswordGuessReservationMiddleware:
    """Refund the password-guess budget charged before a FreeIPA check that was not a wrong password.

    The budgets are charged up front so parallel checks cannot overshoot them (see
    `password_guess_rate_limit_error`); a success, an expired password or an outage must not keep
    the charge, and a view has too many exits to refund at each.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        try:
            return self.get_response(request)
        finally:
            try:
                release_password_guess_reservations(request)
            except Exception:
                # A charge left in place only makes the budget stricter; the response must still go out.
                logger.exception(
                    "Could not refund password-guess reservations", extra=current_exception_log_fields()
                )


class SentryRequestContextMiddleware:
    """Attach searchable per-request metadata to Sentry logs/events."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        client_ip = request_client_ip(request) or None
        request_id = normalize_str(request.META.get("HTTP_X_REQUEST_ID")) or None

        user_id: str | None = None
        if request.user.is_authenticated:
            user_id = try_get_username_from_user(request.user)
            if user_id:
                sentry_sdk.set_user({"id": user_id, "username": user_id})
            else:
                sentry_sdk.set_user(None)
        else:
            sentry_sdk.set_user(None)

        for name, value in (("client_ip", client_ip), ("request_id", request_id)):
            if value:
                # Errors carry tags; traces and logs carry attributes.
                sentry_sdk.set_tag(name, value)
                sentry_sdk.set_attribute(name, value)

        # Also on the request, for what Django logs about it once this middleware is done.
        request.log_context = RequestLogContext(
            client_ip=client_ip,
            user_id=user_id,
            request_id=request_id,
            request_path=redact_url_secrets(request.path),
            request_method=request.method,
        )
        context_token = set_request_log_context(request.log_context)
        try:
            return self.get_response(request)
        finally:
            reset_request_log_context(context_token)

    def process_view(
        self, request: HttpRequest, view_func: Callable[..., HttpResponse], view_args: tuple, view_kwargs: dict
    ) -> None:
        # Only now is the URL resolved.
        request.log_context["endpoint"] = endpoint_name(request)


class StructuredAccessLogMiddleware:
    """Emit structured, user-aware access logs from Django request context."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        started_at = time.monotonic()
        response = None
        error: Exception | None = None

        try:
            response = self.get_response(request)
            return response
        except Exception as exc:  # noqa: BLE001 - re-raised after observability log
            error = exc
            raise
        finally:
            duration_seconds = time.monotonic() - started_at
            duration_ms = int(round(duration_seconds * 1000))
            status_code = response.status_code if response is not None else 500
            if status_code >= 500:
                outcome = "server_error"
            elif status_code >= 400:
                outcome = "client_error"
            else:
                outcome = "success"

            extra: dict[str, int | str] = {
                "event": "astra.http.access",
                "component": "http",
                "outcome": outcome,
                "http_status": status_code,
                "request_method": request.method,
                "request_path": redact_url_secrets(request.path),
                # Lets the log filters match the monitor's own User-Agent instead of searching the message.
                "user_agent": str(request.META.get("HTTP_USER_AGENT") or ""),
                "duration_ms": duration_ms,
            }

            request_query = redact_url_secrets(normalize_str(request.META.get("QUERY_STRING")))
            if request_query:
                extra["request_query"] = request_query

            request_id = normalize_str(request.META.get("HTTP_X_REQUEST_ID"))
            if request_id:
                extra["request_id"] = request_id

            client_ip = request_client_ip(request)
            if client_ip:
                extra["client_ip"] = client_ip

            user_id = try_get_username_from_user(request.user) if request.user.is_authenticated else None
            if user_id:
                extra["user_id"] = user_id

            if error is not None:
                extra |= exception_log_fields(error)

            access_atoms = _build_access_log_atoms(
                request,
                status_code=status_code,
                response=response,
                client_ip=client_ip,
                user_id=user_id,
            )
            access_logger.info(_ACCESS_LOG_TEMPLATE, access_atoms, extra=extra)


class LoginRequiredMiddleware:
    """Require an authenticated user for most pages.

    Exemptions:
    - Auth flows (login/logout/password reset)
    - Registration pages and canonical read endpoints
    - SES webhook
    - Django admin and static/media
    - Election public exports (ballots/audit JSON) and the public algorithm docs page

    For JSON endpoints, return a JSON 403 instead of redirecting.
    """

    def __init__(self, get_response):
        self.get_response = get_response

        self._allowed_prefixes: tuple[str, ...] = (
            settings.STATIC_URL,
            settings.MEDIA_URL,
            "/register",
            "/password-reset",
            "/browser-approval",
            "/admin/",
            "/api/v1/elections/ballot/verify",
            "/api/v1/auth/",
            "/elections/ballot/verify",
            "/elections/algorithm/",
            "/ses/event-webhook/",
            "/agreements/",
        )
        # Exact-match paths that must not be treated as prefixes.
        self._allowed_exact: frozenset[str] = frozenset({
            "/login",
            "/logout",
            "/otp/sync",
            "/password-expired",
            "/robots.txt",
            "/favicon.ico",
            "/healthz",
            "/readyz",
            "/privacy-policy",
            "/coc",
            "/elections/algorithm",
        })

    def __call__(self, request):
        # path_info, not path: request.path is prefixed with SCRIPT_NAME, which a client can inject.
        path = request.path_info

        # Allow webhook/static/admin and auth-related URLs.
        if path.rstrip('/') in self._allowed_exact or any(path.startswith(p) for p in self._allowed_prefixes):
            return self.get_response(request)

        # Keep election public exports public (auditable public artifacts).
        if path.startswith("/elections/") and "/public/" in path and path.endswith(".json"):
            return self.get_response(request)

        if request.user.is_authenticated:
            return self.get_response(request)

        # For JSON endpoints, avoid redirecting (clients expect JSON).
        if _wants_json_response(request):
            return json_error("Authentication required.", status=403)

        return redirect_to_login(request.get_full_path())


def _api_error_response(message: str, *, status: int) -> HttpResponse:
    response = json_error(message, status=status)
    # The error skipped the view's own cache decorators; per-user errors must not be cached.
    patch_cache_control(response, private=True, no_cache=True)
    return response


class ApiJsonErrorMiddleware(MiddlewareMixin):
    """Answer Http404/PermissionDenied raised by /api/ views with the JSON error body the Vue reads.

    Django's default handlers render HTML, which shared/http.ts can't read. Errors raised outside
    a view (an unknown URL, a CSRF rejection) never reach `process_exception`; `api_page_not_found`
    and `api_csrf_failure`, set as `handler404` and `CSRF_FAILURE_VIEW`, cover those. An unexpected
    exception is answered by `api_server_error` (`handler500`), after Django has logged it.
    """

    def process_exception(self, request: HttpRequest, exception: Exception) -> HttpResponse | None:
        if isinstance(exception, RequestThrottled):
            if request.path_info.startswith("/api/"):
                return _api_error_response(str(exception), status=429)
            return HttpResponse(str(exception), status=429, content_type="text/plain")
        if not request.path_info.startswith("/api/"):
            return None
        if isinstance(exception, Http404):
            return _api_error_response("Not found.", status=404)
        if isinstance(exception, PermissionDenied):
            return _api_error_response(str(exception) or "Permission denied.", status=403)
        return None


@dataclass(frozen=True)
class _ErrorPage:
    title: str
    message: str


_FORBIDDEN_PAGE = _ErrorPage("You can't open this page", "Your account doesn't have access to it.")
_NOT_FOUND_PAGE = _ErrorPage("We can't find that page", "The address may be mistyped, or the page was removed.")
_OUT_OF_DATE_PAGE = _ErrorPage("This page is out of date", "Go back, reload it and try again.")
_SERVER_ERROR_PAGE = _ErrorPage(
    "Something went wrong", "It's not your fault, and we have been told. Try again in a few minutes."
)


def _static_error_page(request: HttpRequest, page: _ErrorPage, *, status: int) -> HttpResponse:
    """An error page that needs nothing but the template: it must render while Astra is broken."""
    # The cookie alone tells which first button to offer; reading the session could need the database.
    signed_in = settings.SESSION_COOKIE_NAME in request.COOKIES
    context = {
        "title": page.title,
        "message": page.message,
        "home_url": "/" if signed_in else settings.LOGIN_URL,
        "home_label": "Go to My Profile" if signed_in else "Log in",
        "support_email": support_email_address(),
    }
    # No request, so no context processors. `using` keeps the lookup from reaching the email templates.
    return HttpResponse(render_to_string("core/error_static.html", context, using="django"), status=status)


def _error_page(request: HttpRequest, page: _ErrorPage, *, status: int) -> HttpResponse:
    """The error page inside the site's own shell, or the static one if that cannot be built."""
    try:
        # CommonMiddleware refuses some requests before `request.user` exists.
        user = request.user if hasattr(request, "user") else AnonymousUser()
        if user.is_authenticated:
            # Raises while the database is down, where the shell would render without most of its menu.
            user.get_all_permissions()
            home_url = reverse("user-profile", args=[user.get_username()])
            home_label = "Go to My Profile"
        else:
            home_url = reverse("login")
            home_label = "Log in"
        context = {
            "title": page.title,
            "message": page.message,
            "home_url": home_url,
            "home_label": home_label,
            "support_email": support_email_address(),
            # A flash message waiting for the next page must survive a missing image or a stray link.
            "messages": (),
        }
        content = render_to_string("core/error.html", context, request=request, using="django")
    except Exception:
        logger.exception("Could not render the error page status=%s", status, extra=current_exception_log_fields())
        return _static_error_page(request, page, status=status)
    return HttpResponse(content, status=status)


@requires_csrf_token
def api_page_not_found(request: HttpRequest, exception: Exception) -> HttpResponse:
    if request.path_info.startswith("/api/"):
        return _api_error_response("Not found.", status=404)
    return _error_page(request, _NOT_FOUND_PAGE, status=404)


@requires_csrf_token
def api_permission_denied(request: HttpRequest, exception: Exception) -> HttpResponse:
    if request.path_info.startswith("/api/"):
        return _api_error_response("Permission denied.", status=403)
    return _error_page(request, _FORBIDDEN_PAGE, status=403)


def api_server_error(request: HttpRequest) -> HttpResponse:
    # Django logs the exception and fires got_request_exception (Sentry) before it calls
    # handler500, so only the response body changes here.
    if request.path_info.startswith("/api/"):
        return _api_error_response("Internal server error.", status=500)
    return _static_error_page(request, _SERVER_ERROR_PAGE, status=500)


def api_csrf_failure(request: HttpRequest, reason: str = "") -> HttpResponse:
    if request.path_info.startswith("/api/"):
        return _api_error_response("CSRF verification failed.", status=403)
    return _error_page(request, _OUT_OF_DATE_PAGE, status=403)


class ContentSecurityPolicyMiddleware(DjangoContentSecurityPolicyMiddleware):
    """Django's CSP middleware, minus /admin/.

    Jazzmin and the admin CSV-import templates rely on inline scripts and styles, and Django's
    CSP settings are global, so the admin sends no policy at all, enforced or report-only.
    """

    @override
    def process_response(self, request: HttpRequest, response: HttpResponse) -> HttpResponse:
        if request.path_info.startswith("/admin/"):
            response._csp_config = {}
            response._csp_ro_config = {}
        return super().process_response(request, response)


class FreeIPAUnavailableMiddleware(MiddlewareMixin):
    """Render a friendly 503 when FreeIPA is unavailable."""

    def process_exception(self, request, exception):
        if not is_freeipa_availability_error(exception):
            return None

        logger.warning(
            "FreeIPA unavailable during request path=%s event=astra.freeipa.unavailable",
            redact_url_secrets(request.path),
            exc_info=False,
            extra={
                "event": "astra.freeipa.unavailable",
                "component": "middleware",
                "outcome": "error",
                "request_path": redact_url_secrets(request.path),
            }
            | exception_log_fields(exception),
        )
        return _freeipa_unavailable_response(request)


def without_django_error_log(response: HttpResponse) -> HttpResponse:
    """Mark a 5xx sent on purpose as already logged.

    `django.request` logs every 5xx as an error: a flood would raise one alert per refused request,
    and each event carries the request body.
    """
    response._has_been_logged = True
    return response


def _freeipa_unavailable_response(request: HttpRequest) -> HttpResponse:
    if _wants_json_response(request):
        return without_django_error_log(
            json_error("AlmaLinux Accounts is temporarily unavailable. Please try again later.", status=503)
        )

    html = (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        "<title>Service Unavailable</title></head><body>"
        "<main style=\"max-width:40rem;margin:4rem auto;font-family:sans-serif;\">"
        "<h1>Service unavailable</h1>"
        "<p>AlmaLinux Accounts is temporarily unavailable. Please try again later.</p>"
        "</main></body></html>"
    )
    return without_django_error_log(HttpResponse(html, status=503))
