import hashlib
import logging
import secrets
from collections.abc import Callable
from datetime import timedelta
from functools import partial
from typing import Protocol, cast, override

import requests
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import views as auth_views
from django.contrib.auth.models import User
from django.core import signing
from django.forms.forms import NON_FIELD_ERRORS
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone
from python_freeipa import ClientMeta, exceptions

from core.account_invitation_reconcile import (
    invitation_is_for_email,
    load_account_invitation_from_token,
    reconcile_account_invitation_for_username,
)
from core.account_security import send_account_security_notice
from core.auth_throttle import (
    RATE_LIMITED_ERROR_CODE,
    charge_login_attempt,
    clear_account_block,
    clear_client_attempts,
    daily_failures,
    endpoint_name,
    freeipa_cost_budget_error,
    password_guess_rate_limit_error,
    record_completed_login,
    record_password_failure,
    set_device_cookie,
)
from core.form_payloads import TEXT_INPUT_ATTRS, form_errors, form_errors_response, form_field_payload, form_payload
from core.freeipa.auth_backend import INVALID_CREDENTIALS_MESSAGE
from core.freeipa.circuit_breaker import FREEIPA_AVAILABILITY_ERRORS
from core.freeipa.client import (
    build_freeipa_client,
    freeipa_request_timeout,
    freeipa_user_call,
    is_connect_failure,
    try_freeipa_hosts,
    with_freeipa_service_client_retry,
)
from core.freeipa.user import FreeIPAUser
from core.freeipa.utils import invalidate_user_cache, invalidate_users_list_cache
from core.logging_extras import log_security_event, recovery_refusal
from core.rate_limit import (
    _rate_limit_cache_key,
    charge_counter,
    claim_once,
    claimed_until,
    clear_rate_limit,
    clear_throttle,
    count_request,
    count_untrusted_mail,
    judge_hit,
    release_claim,
    request_client_ip,
)
from core.text import normalize_str
from core.tokens import make_password_reset_token, read_browser_approval_token, read_password_reset_token
from core.views_utils import (
    MSG_SERVICE_UNAVAILABLE,
    get_username,
    json_anonymous_only,
    json_error,
    json_methods_only,
    request_data,
)

from .forms_auth import (
    ExpiredPasswordChangeForm,
    FreeIPAAuthenticationForm,
    PasswordResetRequestForm,
    PasswordResetSetForm,
    SyncTokenForm,
)
from .password_reset import (
    account_link_mismatch,
    find_user_for_password_reset,
    normalize_last_password_change,
    send_browser_approval_email,
    send_password_reset_email,
    send_password_reset_success_email,
)

logger = logging.getLogger(__name__)
PENDING_ACCOUNT_INVITATION_TOKEN_SESSION_KEY = "pending_account_invitation_token"


def _serialize_auth_recovery_form(
    *,
    form: PasswordResetRequestForm | PasswordResetSetForm | ExpiredPasswordChangeForm | SyncTokenForm,
    exclude_hidden_fields: bool = False,
) -> dict[str, object]:
    payload = form_payload(form, partial(form_field_payload, allowed_attrs=TEXT_INPUT_ATTRS))
    if exclude_hidden_fields:
        payload["fields"] = [field for field in payload["fields"] if field["widget"] != "hidden"]
    return payload


def _reject_password_reset_link(message: str, *, reason: str, username: str = "", **details: str) -> JsonResponse:
    """Log why a link is refused, and answer with `message`."""
    log_security_event(
        logger,
        logging.WARNING,
        "Password reset confirm rejected",
        event="astra.security.auth.password_reset.rejected",
        reason=reason,
        username=username,
        stacklevel=2,
        **details,
    )
    return json_error(message, status=400)


def _load_password_reset_confirm_state(token_string: str) -> dict[str, object] | JsonResponse:
    """The verified link's details, or the JSON error that rejects it."""
    normalized_token = normalize_str(token_string)
    if not normalized_token:
        return _reject_password_reset_link("No token provided.", reason="missing_token")

    try:
        token = read_password_reset_token(normalized_token)
    except signing.SignatureExpired:
        return _reject_password_reset_link(
            "This password reset link has expired. Please request a new one.", reason="expired"
        )
    except signing.BadSignature:
        return _reject_password_reset_link(
            "This password reset link is invalid. Please request a new one.", reason="bad_link"
        )

    username = normalize_str(token.get("u"))
    token_email = normalize_str(token.get("e")).lower()
    if token.get("n", 0) >= settings.PASSWORD_RESET_MAX_ATTEMPTS:
        return _reject_password_reset_link(
            "Too many failed attempts with this link. Please request a new one.",
            reason="attempt_limit",
            username=username,
            token_email=token_email,
        )

    if not username:
        return _reject_password_reset_link(
            "This password reset link is invalid. Please request a new one.",
            reason="missing_username",
            token_email=token_email,
        )

    user = find_user_for_password_reset(username)
    if user is None:
        return _reject_password_reset_link(
            "This password reset link is invalid. Please request a new one.",
            reason=recovery_refusal(),
            username=username,
            token_email=token_email,
        )

    user_email = normalize_str(user.email).lower()
    mismatch = account_link_mismatch(token, user)
    if mismatch == "email":
        return _reject_password_reset_link(
            "This password reset link is no longer valid. Please request a new one.",
            reason="email_changed",
            username=username,
            token_email=token_email,
            user_email=user_email,
        )

    if mismatch == "password":
        return _reject_password_reset_link(
            "Your password has changed since you requested this link. Please request a new password reset email.",
            reason="password_changed",
            username=username,
            token_email=token_email,
            user_email=user_email,
            token_lpc=normalize_last_password_change(token.get("lpc")),
            user_lpc=normalize_last_password_change(user.last_password_change),
        )

    try:
        has_otp = bool(FreeIPAUser.otp_tokens(username))
    except Exception:  # noqa: BLE001  the OTP field only appears when tokens are known; FreeIPA rejects a missing OTP anyway
        logger.debug("Password reset: OTP token lookup failed username=%s", username, exc_info=True)
        has_otp = False

    return {
        "token": token,
        "username": username,
        "user_email": user_email,
        "has_otp": has_otp,
    }


_PASSWORD_RESET_THROTTLED_MESSAGE = "Too many password reset attempts. Please try again later."


def _password_reset_budget_spent(
    request: HttpRequest,
    *,
    scope: str,
    key_parts: list[str],
    limit: int,
    username: str,
    blocked: list[str] | None = None,
) -> bool:
    """Charge one hit to a password-reset scope; True once its budget is spent."""
    return not charge_counter(
        group="auth",
        scope=scope,
        key_parts=key_parts,
        limit=limit,
        window_seconds=settings.AUTH_RATE_LIMIT_PASSWORD_RESET_WINDOW_SECONDS,
        username=username,
        endpoint=endpoint_name(request),
        blocked=blocked,
    )


_RESET_MAIL_COOLDOWN_SCOPE = "auth.password_reset_target"
_BROWSER_APPROVAL_MAIL_COOLDOWN_SCOPE = "auth.browser_approval_target"
# How long after a window's second mail each window allows only one.
_MAIL_REPEAT_PERIOD = timedelta(days=1)


def _account_mail_cooldown_spent(*, username: str, scope: str, endpoint: str) -> bool:
    """Charge one mailed link to `username`; True when this one must not be sent.

    Links do not invalidate each other, so a recent mail still serves the owner. A window allows
    two mails the first time (a quick retry), then one per window until a day has passed since a
    window's second mail. Whenever a request is refused, the newest mail is under one window old.
    A reset that replaces the password voids them all, so it calls `_clear_account_mail_cooldowns`.
    """
    window_seconds = settings.AUTH_RATE_LIMIT_PASSWORD_RESET_TARGET_WINDOW_SECONDS
    repeat_marker = _rate_limit_cache_key(f"{scope}.repeat", [username])
    repeat_until = claimed_until(repeat_marker)
    hit = count_request(scope=scope, key_parts=[username], window_seconds=window_seconds)
    # The window whose second mail set the marker is the one that allows two.
    window_started = hit.window_ends - timedelta(seconds=window_seconds)
    is_repeat = repeat_until is not None and repeat_until - _MAIL_REPEAT_PERIOD < window_started
    limit = 1 if is_repeat else 2
    if not judge_hit(
        hit,
        group="auth",
        counter=scope.removeprefix("auth."),
        blocked=username,
        limit=limit,
        window_seconds=window_seconds,
        username=username,
        endpoint=endpoint,
    ):
        return True
    if hit.count == 2:
        claim_once(repeat_marker, ttl_seconds=int(_MAIL_REPEAT_PERIOD.total_seconds()))
    return False


def _clear_account_mail_cooldowns(username: str) -> None:
    """Let new links be mailed at once, after a reset attempt replaced the password and voided the old ones.

    Only whoever holds a link from the mailbox gets this far, so strangers cannot use it to flood the inbox.
    """
    for scope in (_RESET_MAIL_COOLDOWN_SCOPE, _BROWSER_APPROVAL_MAIL_COOLDOWN_SCOPE):
        clear_rate_limit(scope=f"{scope}.repeat", key_parts=[username])
        clear_throttle(scope=scope, key_parts=[username], reason="password_replaced", username=username)


def _link_budget_spent(
    request: HttpRequest,
    *,
    token_string: str,
    read_token: Callable[[str], dict[str, object]],
    scope: str,
) -> bool:
    """Cheap per-link throttle that runs before any FreeIPA lookup.

    Only bounds lookups for one link: fresh reset links are minted after each failure, so the
    password-changing POST is charged per username and client by `_password_reset_confirm_post_error`.
    """
    normalized_token = normalize_str(token_string)
    if not normalized_token:
        return False
    try:
        payload = read_token(normalized_token)
    except signing.BadSignature:
        # Not a link we issued (or expired): it is refused without any lookup, and a throttle row
        # keyed on a string the client made up would only let it grow the table.
        return False

    username = normalize_str(payload.get("u"))
    return _password_reset_budget_spent(
        request,
        scope=f"{scope}_{'post' if request.method == 'POST' else 'get'}",
        key_parts=[request_client_ip(request), normalized_token],
        limit=settings.AUTH_RATE_LIMIT_PASSWORD_RESET_LIMIT,
        username=username,
        # Never the token: whoever reads it in the log could use the link.
        blocked=[request_client_ip(request), username],
    )


def _password_reset_confirm_post_error(
    request: HttpRequest,
    *,
    username: str,
    has_otp: bool,
) -> tuple[int, str] | None:
    """Throttle a confirm POST that is about to replace `username`'s password.

    Keyed on the username from the verified link and on the client, neither of which a new
    link resets. A submitted OTP is a guess, so it also draws on the shared password-guess budgets.
    """
    limit = settings.AUTH_RATE_LIMIT_PASSWORD_RESET_LIMIT
    if _password_reset_budget_spent(
        request,
        scope="auth.password_reset_confirm_client",
        key_parts=[request_client_ip(request)],
        limit=limit,
        username=username,
    ) or _password_reset_budget_spent(
        request, scope="auth.password_reset_confirm_user", key_parts=[username], limit=limit, username=username
    ):
        return 429, _PASSWORD_RESET_THROTTLED_MESSAGE
    if has_otp:
        return password_guess_rate_limit_error(
            request,
            uid=username,
            endpoint="password-reset-confirm",
            message=_PASSWORD_RESET_THROTTLED_MESSAGE,
            # Only the mailbox owner holds a link, and each link caps its own attempts.
            mailbox_proven=True,
        )
    return None


def _reissue_password_reset_token(
    *,
    username: str,
    user_email: str,
    token: dict[str, object],
    token_claim_key: str,
) -> str:
    """Return a link that works after a failed attempt that may have changed the password.

    A link is bound to the password's last-change stamp and is single use. When the stamp moved
    (the temp password was set), the new stamp makes a fresh link; when it did not, the old link
    is released so it can be used again. The first issue time is kept and the attempt count grows,
    so a chain of links cannot outlive the original expiry or the attempt limit. A replaced
    password is told to the owner, since the attempt otherwise leaves no trace.
    """
    refreshed = find_user_for_password_reset(username)
    refreshed_lpc = normalize_last_password_change(refreshed.last_password_change) if refreshed else ""
    if refreshed_lpc == normalize_last_password_change(token.get("lpc")):
        release_claim(token_claim_key)
    else:
        log_security_event(
            logger,
            logging.WARNING,
            "Password replaced by a failed reset",
            event="astra.security.auth.password_reset.password_replaced",
            username=username,
        )
        _clear_account_mail_cooldowns(username)
        send_account_security_notice(
            username=username,
            change=(
                "A password reset link for your account was used unsuccessfully, and your password was replaced "
                "with a temporary one. If this was not you, request a new password reset link."
            ),
        )

    payload = {"u": username, "e": user_email, "lpc": refreshed_lpc, "iat": token["iat"], "n": token.get("n", 0) + 1}
    invitation_token = normalize_str(token.get("i"))
    if invitation_token:
        payload["i"] = invitation_token
    return make_password_reset_token(payload)


class FreeIPALoginView(auth_views.LoginView):
    """LoginView that can redirect / message based on FreeIPA backend signals."""

    template_name = "core/login.html"
    authentication_form = FreeIPAAuthenticationForm

    @override
    def dispatch(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        if request.user.is_authenticated:
            return redirect("home")

        invite_token = ""
        if request.method == "GET":
            invite_token = normalize_str(request.GET.get("invite"))
        if invite_token and load_account_invitation_from_token(invite_token) is not None:
            request.session[PENDING_ACCOUNT_INVITATION_TOKEN_SESSION_KEY] = invite_token
        return super().dispatch(request, *args, **kwargs)

    @override
    def get_success_url(self) -> str:
        next_url = self.get_redirect_url()
        if next_url:
            return next_url

        username = get_username(self.request)
        if username:
            return reverse("user-profile", kwargs={"username": username})

        return super().get_success_url()

    def _log_failure(self, reason: str, *, level: int = logging.WARNING) -> None:
        log_security_event(
            logger,
            level,
            "Login failed",
            event="astra.security.auth.login_failed",
            endpoint="login",
            reason=reason,
            username=self.request.POST.get("username"),
            stacklevel=2,
        )

    def form_invalid(self, form) -> HttpResponse:
        request: HttpRequest = self.request

        if form.has_error(NON_FIELD_ERRORS, code=RATE_LIMITED_ERROR_CODE):
            self._log_failure("rate_limited", level=logging.INFO)
            # Skip the invalid-credentials warning below: this guess never reached FreeIPA.
            # Offered for every throttle, so it says nothing about the account.
            return self.render_to_response(
                self.get_context_data(form=form, offer_browser_approval=True), status=429
            )

        if getattr(request, "_freeipa_password_expired", False):
            self._log_failure("password_expired", level=logging.INFO)
            return redirect("password-expired")

        msg = getattr(request, "_freeipa_auth_error", None)
        if msg:
            # The backend sets a specific outcome (locked, disabled) where the message is generic.
            outcome = getattr(request, "_freeipa_auth_outcome", None) or (
                "invalid_credentials" if msg == INVALID_CREDENTIALS_MESSAGE else "backend_auth_error"
            )
            self._log_failure(outcome)
            form.errors.pop(NON_FIELD_ERRORS, None)
            form.add_error(None, msg)
        elif request.method == "POST":
            self._log_failure("invalid_credentials")

        return super().form_invalid(form)

    def form_valid(self, form) -> HttpResponse:
        response = super().form_valid(form)
        user = form.get_user()
        log_security_event(
            logger,
            logging.INFO,
            "Login succeeded",
            event="astra.security.auth.login_succeeded",
            endpoint="login",
            # Before the next line clears it: a success after many wrong passwords may be a guess that worked.
            account_day=daily_failures(self.request, user.username),
            username=user.username,
        )
        record_completed_login(self.request, user.username)
        set_device_cookie(response, user)

        invite_token = normalize_str(
            self.request.POST.get("invite")
            or self.request.GET.get("invite")
            or self.request.session.get(PENDING_ACCOUNT_INVITATION_TOKEN_SESSION_KEY)
        )
        if not invite_token:
            return response

        invitation = load_account_invitation_from_token(invite_token)
        if invitation is None:
            return response

        username = get_username(self.request)
        if not username:
            return response

        if invitation_is_for_email(invitation, user.email):
            reconcile_account_invitation_for_username(
                invitation=invitation,
                username=username,
                now=timezone.now(),
            )
        else:
            messages.info(
                self.request,
                "That invitation was sent to a different email address, so it was not applied to your account.",
            )
        self.request.session.pop(PENDING_ACCOUNT_INVITATION_TOKEN_SESSION_KEY, None)

        return response


class _SendAccountLink(Protocol):
    def __call__(self, *, username: str, email: str, last_password_change: str) -> None: ...


def _account_link_request(
    request: HttpRequest,
    *,
    endpoint: str,
    request_scope: str,
    cooldown_scope: str,
    throttled_message: str,
    success_message: str,
    send_link: _SendAccountLink,
) -> HttpResponse:
    """Mail a link to whoever the typed username or email belongs to; the answer never says if anyone does."""
    if request.method == "GET":
        return JsonResponse({"form": _serialize_auth_recovery_form(form=PasswordResetRequestForm())})

    data = request_data(request)
    form = PasswordResetRequestForm(data)
    typed_name = normalize_str(data.get("username_or_email")).lower()
    # Keyed on the client alone: a per-identifier key would give one client a fresh budget per
    # account it names, each costing FreeIPA lookups and a mail.
    if _password_reset_budget_spent(
        request,
        scope=request_scope,
        key_parts=[request_client_ip(request)],
        limit=settings.AUTH_RATE_LIMIT_PASSWORD_RESET_REQUEST_LIMIT,
        username=typed_name,
    ) or freeipa_cost_budget_error(request, endpoint=endpoint, message=throttled_message, typed_name=typed_name):
        # Not through the form: adding an error would validate what a refused client posted.
        return json_error(throttled_message, status=429)

    if form.is_valid():
        event_group = f"astra.security.auth.{endpoint.replace('-', '_')}"
        identifier = form.cleaned_data["username_or_email"]
        user = find_user_for_password_reset(identifier)
        username = identifier if user is None else normalize_str(user.username)
        email = "" if user is None else normalize_str(user.email)
        if user is None:
            outcome = recovery_refusal()
        elif not username or not email:
            outcome = "ineligible"
        # Per account, whatever name or address reached it. When spent, skip the mail but
        # answer as usual: a 429 here would tell the sender the account exists.
        elif _account_mail_cooldown_spent(username=username, scope=cooldown_scope, endpoint=endpoint):
            outcome = "cooldown"
        else:
            outcome = "mailed"
            try:
                send_link(
                    username=username,
                    email=email,
                    last_password_change=normalize_last_password_change(user.last_password_change),
                )
                count_untrusted_mail()
            except Exception as error:  # noqa: BLE001  logged; the answer must not differ
                outcome = "mail_failed"
                log_security_event(
                    logger,
                    logging.ERROR,
                    "Account link email send failed",
                    event=f"{event_group}.email_send_failed",
                    endpoint=endpoint,
                    username=username,
                    typed=identifier,
                    error=error,
                    traceback=True,
                )
        log_security_event(
            logger,
            logging.INFO,
            f"{endpoint.replace('-', ' ').capitalize()} requested",
            event=f"{event_group}.requested",
            endpoint=endpoint,
            outcome=outcome,
            username=username,
            typed=identifier,
        )

        messages.success(request, success_message)
        return JsonResponse({"ok": True})

    return form_errors_response(form)


@json_methods_only("GET", "POST")
@json_anonymous_only
def password_reset_request_api(request: HttpRequest) -> HttpResponse:
    def send_link(*, username: str, email: str, last_password_change: str) -> None:
        pending_invitation_token = normalize_str(request.session.get(PENDING_ACCOUNT_INVITATION_TOKEN_SESSION_KEY))
        if pending_invitation_token and load_account_invitation_from_token(pending_invitation_token) is None:
            pending_invitation_token = ""
        send_password_reset_email(
            username=username,
            email=email,
            last_password_change=last_password_change,
            invitation_token=pending_invitation_token or None,
        )
        if pending_invitation_token:
            request.session.pop(PENDING_ACCOUNT_INVITATION_TOKEN_SESSION_KEY, None)

    return _account_link_request(
        request,
        endpoint="password-reset",
        request_scope="auth.password_reset_request",
        cooldown_scope=_RESET_MAIL_COOLDOWN_SCOPE,
        throttled_message=_PASSWORD_RESET_THROTTLED_MESSAGE,
        success_message=(
            "If an account exists for that username/email, a password reset email has been sent. "
            "Reset links are valid for an hour; if you requested several, use the most recent one, "
            "and check your spam folder. If nothing arrives, contact support."
        ),
        send_link=send_link,
    )


@json_methods_only("GET", "POST")
@json_anonymous_only
def browser_approval_request_api(request: HttpRequest) -> HttpResponse:
    # Its own scopes: a stranger's approval requests must not hold back anyone's reset mail.
    return _account_link_request(
        request,
        endpoint="browser-approval",
        request_scope="auth.browser_approval_request",
        cooldown_scope=_BROWSER_APPROVAL_MAIL_COOLDOWN_SCOPE,
        throttled_message="Too many browser approval requests. Please try again later.",
        success_message=(
            "If an account exists for that username/email, an email with a link to approve this browser has been "
            "sent. Open the link in the browser you want to sign in from. Check your spam folder; if nothing "
            "arrives, contact support."
        ),
        send_link=send_browser_approval_email,
    )


@json_methods_only("GET", "POST")
@json_anonymous_only
def browser_approval_confirm_api(request: HttpRequest) -> HttpResponse:
    """Approve this browser from a mailed link: GET names the account, POST sets its device cookie.

    Only the POST changes anything, since mail scanners follow links. The cookie is the ordinary
    device cookie, so it gets past a block and no further. Apart from this client's login attempts,
    no count, block or session is touched.
    """
    token_string = normalize_str(request.GET.get("token"))
    if _link_budget_spent(
        request, token_string=token_string, read_token=read_browser_approval_token, scope="auth.browser_approval_confirm"
    ):
        return json_error("Too many browser approval attempts. Please try again later.", status=429)

    def refuse(reason: str, *, username: str = "") -> JsonResponse:
        log_security_event(
            logger,
            logging.WARNING,
            "Browser approval refused",
            event="astra.security.auth.browser_approval.refused",
            reason=reason,
            username=username,
        )
        return json_error("This link is invalid or has expired. Please request a new one.", status=400)

    try:
        token = read_browser_approval_token(token_string)
    except signing.BadSignature:
        return refuse("bad_link")

    username = normalize_str(token.get("u"))
    if request.method == "POST":
        # The cookie is bound to the password date, so a cached one must not decide.
        invalidate_user_cache(username)
    user = find_user_for_password_reset(username)
    if user is None:
        return refuse(recovery_refusal(), username=username)
    mismatch = account_link_mismatch(token, user)
    if mismatch is not None:
        return refuse(f"{mismatch}_changed", username=username)

    if request.method == "GET":
        return JsonResponse({"username": user.username})

    log_security_event(
        logger,
        logging.INFO,
        "Browser approved",
        event="astra.security.auth.browser_approval.approved",
        username=user.username,
    )
    response = JsonResponse({"ok": True})
    set_device_cookie(response, user)
    # An owner who mistyped their way to this client's limit could otherwise not use the approval yet.
    clear_client_attempts(request, user.username, reason="approval")
    send_account_security_notice(username=user.username, change="A browser was approved to sign in to your account.")
    messages.success(request, "This browser is approved. Please log in.")
    return response


def _log_password_reset_error(message: str, kind: str, *, username: str, error: Exception) -> None:
    log_security_event(
        logger,
        logging.ERROR,
        message,
        event=f"astra.security.auth.password_reset.{kind}",
        endpoint="password-reset-confirm",
        username=username,
        error=error,
        traceback=True,
        stacklevel=2,
    )


def _password_reset_confirm_rejection(form: PasswordResetSetForm, *, token_string: str, status: int = 400) -> JsonResponse:
    """A form rejection that also hands back the link to retry with, since a failed attempt may have replaced it."""
    return JsonResponse({"ok": False, "errors": form_errors(form), "token": token_string}, status=status)


@json_methods_only("GET", "POST")
@json_anonymous_only
def password_reset_confirm_api(request: HttpRequest) -> HttpResponse:
    token_string = normalize_str(request.GET.get("token"))
    if _link_budget_spent(
        request, token_string=token_string, read_token=read_password_reset_token, scope="auth.password_reset_confirm"
    ):
        return json_error(_PASSWORD_RESET_THROTTLED_MESSAGE, status=429)

    state = _load_password_reset_confirm_state(token_string)
    if isinstance(state, JsonResponse):
        return state

    token = cast(dict[str, object], state["token"])
    username = str(state["username"])
    user_email = str(state["user_email"])
    token_lpc = normalize_last_password_change(token.get("lpc"))

    log_security_event(
        logger,
        logging.INFO,
        "Password reset link accepted",
        event="astra.security.auth.password_reset.accepted",
        method=request.method,
        token_email=normalize_str(token.get("e")).lower(),
        username=username,
    )

    has_otp = bool(state["has_otp"])

    form = PasswordResetSetForm(
        request_data(request) if request.method == "POST" else None,
        require_otp=has_otp,
        password_user=User(username=username, email=user_email),
    )
    if request.method == "GET":
        return JsonResponse(
            {
                "username": username,
                "has_otp": has_otp,
                "form": _serialize_auth_recovery_form(form=form, exclude_hidden_fields=True),
            }
        )

    if form.is_valid():
        new_password = form.cleaned_data["password"]
        otp = form.cleaned_data["otp"] or None

        if has_otp and not otp:
            form.add_error("otp", "One-time password is required for this account.")
            return _password_reset_confirm_rejection(form, token_string=token_string)

        post_error = _password_reset_confirm_post_error(request, username=username, has_otp=has_otp)
        if post_error is not None:
            form.add_error(None, post_error[1])
            return _password_reset_confirm_rejection(form, token_string=token_string, status=post_error[0])

        # FreeIPA can only check the OTP together with a known password, and the user's own is
        # unknown here. So set a random temporary password first, then use the user's
        # password-change endpoint with OTP. This avoids leaving the user's chosen password set if
        # OTP validation fails (it does cost the user their old password, hence the throttles above).
        # See docs/password-reset-security.md.
        temp_password = secrets.token_urlsafe(32)
        claim_material = f"{username}\0{token_lpc}".encode()
        token_claim_key = f"astra:auth:password-reset-state-used:{hashlib.sha256(claim_material).hexdigest()}"
        if not claim_once(token_claim_key, ttl_seconds=settings.PASSWORD_RESET_TOKEN_TTL_SECONDS):
            return _reject_password_reset_link(
                "This password reset link is no longer valid. Please request a new one.",
                reason="already_used",
                username=username,
                token_email=user_email,
            )

        try:
            def set_temporary_password(svc: ClientMeta) -> str:
                svc.user_mod(username, o_userpassword=temp_password)
                return svc.current_host

            write_host = with_freeipa_service_client_retry(FreeIPAUser.get_client, set_temporary_password)

            client = build_freeipa_client(write_host)
            # python-freeipa signature: change_password(username, new_password, old_password, otp=None)
            client.change_password(username, new_password, temp_password, otp=otp)
        except exceptions.PWChangePolicyError:
            form.add_error(None, "Password change rejected by policy. Please choose a stronger password.")
        except exceptions.PWChangeInvalidPassword:
            # Most commonly: wrong/missing OTP for OTP-enabled accounts. FreeIPA's lockout counts it.
            record_password_failure(request, username)
            form.add_error("otp" if has_otp else None, "Incorrect value.")
        except exceptions.FreeIPAError as error:
            _log_password_reset_error("Password reset failed", "freeipa_error", username=username, error=error)
            form.add_error(None, "Unable to reset password due to a FreeIPA error.")
        except Exception as error:  # noqa: BLE001  logged
            _log_password_reset_error(
                "Password reset failed (unexpected)", "unexpected_error", username=username, error=error
            )
            if settings.DEBUG:
                form.add_error(None, f"Unable to reset password (debug): {error}")
            else:
                form.add_error(None, "Unable to reset password due to an internal error.")
        else:
            # Sessions are checked against this cached record's password date; the directory list
            # would otherwise re-seed it with the old one.
            invalidate_user_cache(username)
            invalidate_users_list_cache()
            invitation_token = normalize_str(token.get("i"))
            if invitation_token:
                invitation = load_account_invitation_from_token(invitation_token)
                if invitation is not None and invitation_is_for_email(invitation, user_email):
                    reconcile_account_invitation_for_username(
                        invitation=invitation,
                        username=username,
                        now=timezone.now(),
                    )

            request.session.pop(PENDING_ACCOUNT_INVITATION_TOKEN_SESSION_KEY, None)

            try:
                send_password_reset_success_email(username=username, email=user_email)
            except Exception as error:  # noqa: BLE001  logged; the password is already changed
                _log_password_reset_error(
                    "Password reset success email send failed",
                    "success_email_send_failed",
                    username=username,
                    error=error,
                )
            messages.success(request, "Password updated. Please log in.")
            log_security_event(
                logger,
                logging.INFO,
                "Password reset completed",
                event="astra.security.auth.password_reset.completed",
                email=user_email,
                username=username,
            )

            # The link proved the mailbox, so strangers' failures no longer hold the owner out. The
            # reset revoked every device cookie; this browser gets a new one so it still gets in
            # if the block is renewed. Only this branch runs it: the link's account, a reset that worked.
            clear_account_block(username, reason="reset")
            clear_client_attempts(request, username, reason="reset")
            _clear_account_mail_cooldowns(username)
            response = JsonResponse({"ok": True})
            try:
                refreshed = find_user_for_password_reset(username)
            except Exception as error:  # noqa: BLE001  logged
                # The password is already changed; the owner just logs in without the cookie.
                _log_password_reset_error(
                    "Password reset device cookie lookup failed",
                    "device_cookie_lookup_failed",
                    username=username,
                    error=error,
                )
            else:
                if refreshed is not None:
                    set_device_cookie(response, refreshed)
            return response

        # Every failure above may have replaced the password with the temp one, which moves the
        # stamp the link is bound to; hand back a link that still works for the retry.
        token_string = _reissue_password_reset_token(
            username=username,
            user_email=user_email,
            token=token,
            token_claim_key=token_claim_key,
        )

    return _password_reset_confirm_rejection(form, token_string=token_string)


def _set_device_cookie_after_change(response: HttpResponse, *, username: str) -> None:
    """Keep this browser known after it changed `username`'s password, which revoked every device cookie."""
    try:
        user = FreeIPAUser.get(username, respect_privacy=False)
    except Exception:  # noqa: BLE001  the password is changed; the next login sets the cookie. Already logged.
        return
    if user is not None:
        set_device_cookie(response, user)


def _log_form_failure(
    message: str,
    event_group: str,
    username: str,
    reason: str,
    *,
    endpoint: str,
    kind: str = "failed",
    level: int = logging.INFO,
    error: Exception | None = None,
) -> None:
    """Log why an expired-password change or an OTP sync failed."""
    log_security_event(
        logger,
        level,
        message,
        event=f"{event_group}.{kind}",
        endpoint=endpoint,
        reason=reason,
        username=username,
        error=error,
        traceback=level == logging.ERROR,
        stacklevel=2,
    )


@json_methods_only("GET", "POST")
@json_anonymous_only
def password_expired_api(request: HttpRequest) -> HttpResponse:
    """Change-password form for an expired password.

    FreeIPA often requires a password change when the password is expired.
    This uses python-freeipa's `change_password` endpoint (does not require an authenticated session).
    """

    if request.method == "GET":
        initial_username = request.session.get("_freeipa_pwexp_username")
        form = ExpiredPasswordChangeForm(initial={"username": initial_username} if initial_username else None)
        return JsonResponse({"form": _serialize_auth_recovery_form(form=form)})

    form = ExpiredPasswordChangeForm(request_data(request))
    if form.is_valid():
        typed_name = form.cleaned_data["username"]
        current_password = form.cleaned_data["current_password"]
        otp = form.cleaned_data["otp"] or None
        new_password = form.cleaned_data["new_password"]
        log_failure = partial(
            _log_form_failure,
            "Expired password change failed",
            "astra.security.auth.password_expired",
            typed_name,
            endpoint="password-expired",
        )

        cost_error = freeipa_cost_budget_error(
            request,
            endpoint="password-expired",
            message="Too many password change attempts. Please try again later.",
            typed_name=typed_name,
        )
        if cost_error is not None:
            log_failure("rate_limited")
            form.add_error(None, cost_error[1])
            return form_errors_response(form, status=cost_error[0])

        username, rate_limit_error = charge_login_attempt(
            request,
            typed_name,
            endpoint="password-expired",
            message="Too many password change attempts. Please try again later.",
        )
        if rate_limit_error is not None:
            log_failure("rate_limited")
            form.add_error(None, rate_limit_error[1])
            return form_errors_response(form, status=rate_limit_error[0])
        if username is None:
            log_failure("invalid_credentials")
            form.add_error("current_password", "Current password is incorrect.")
            return form_errors_response(form)

        try:
            client = build_freeipa_client()
            with freeipa_user_call():
                # python-freeipa signature: change_password(username, new_password, old_password, otp=None)
                client.change_password(username, new_password, current_password, otp=otp)
            invalidate_user_cache(username)
            invalidate_users_list_cache()
            log_security_event(
                logger,
                logging.INFO,
                "Expired password changed",
                event="astra.security.auth.password_expired.changed",
                endpoint="password-expired",
                username=username,
            )
            send_account_security_notice(username=username, change="Your password was changed.")

            request.session.pop("_freeipa_pwexp_username", None)

            messages.success(request, "Password changed. Please log in.")
            response = JsonResponse({"ok": True})
            _set_device_cookie_after_change(response, username=username)
            return response
        except exceptions.PWChangePolicyError as error:
            log_failure("policy", error=error)
            form.add_error(None, "Password change rejected by policy. Please choose a stronger password.")
        except exceptions.PWChangeInvalidPassword as error:
            record_password_failure(request, username)
            log_failure("invalid_credentials", error=error)
            form.add_error("current_password", "Current password is incorrect.")
        except exceptions.PasswordExpired as error:
            # Still expired is fine; user is here to change it.
            log_failure("password_expired", error=error)
            form.add_error(None, "Password is expired; please change it below.")
        except exceptions.Unauthorized as error:
            log_failure("unauthorized", error=error)
            form.add_error(None, "Unable to change password. Please check your username and current password.")
        except FREEIPA_AVAILABILITY_ERRORS as error:
            log_failure("freeipa_unavailable", level=logging.WARNING, error=error)
            form.add_error(None, MSG_SERVICE_UNAVAILABLE)
        except exceptions.FreeIPAError as error:
            log_failure("freeipa_error", kind="freeipa_error", level=logging.WARNING, error=error)
            form.add_error(None, "Unable to change password due to a FreeIPA error.")
        except Exception as error:  # noqa: BLE001  logged
            log_failure("unexpected_error", kind="unexpected_error", level=logging.ERROR, error=error)
            if settings.DEBUG:
                form.add_error(None, f"Unable to change password (debug): {error}")
            else:
                form.add_error(None, "Unable to change password due to an internal error.")

    return form_errors_response(form)


@json_methods_only("GET", "POST")
@json_anonymous_only
def otp_sync_api(request: HttpRequest) -> HttpResponse:
    """Noggin-style OTP sync.

    This is intentionally *not* behind login: users may need it when their
    token has drifted and they can't log in.

    FreeIPA supports syncing via a special endpoint:
    POST https://<host>/ipa/session/sync_token
    with form data: user, password, first_code, second_code, token (optional).
    """

    if request.method == "GET":
        return JsonResponse({"form": _serialize_auth_recovery_form(form=SyncTokenForm())})

    form = SyncTokenForm(request_data(request))
    if form.is_valid():
        typed_name = form.cleaned_data["username"]
        password = form.cleaned_data["password"]
        first_code = form.cleaned_data["first_code"]
        second_code = form.cleaned_data["second_code"]
        token = form.cleaned_data["token"] or None
        log_failure = partial(
            _log_form_failure, "OTP sync failed", "astra.security.auth.otp_sync", typed_name, endpoint="otp-sync"
        )

        cost_error = freeipa_cost_budget_error(
            request,
            endpoint="otp-sync",
            message="Too many OTP sync attempts. Please try again later.",
            typed_name=typed_name,
        )
        if cost_error is not None:
            log_failure("rate_limited")
            form.add_error(None, cost_error[1])
            return form_errors_response(form, status=cost_error[0])

        username, rate_limit_error = charge_login_attempt(
            request,
            typed_name,
            endpoint="otp-sync",
            message="Too many OTP sync attempts. Please try again later.",
        )
        if rate_limit_error is not None:
            log_failure("rate_limited")
            form.add_error(None, rate_limit_error[1])
            return form_errors_response(form, status=rate_limit_error[0])
        if username is None:
            log_failure("invalid_credentials")
            form.add_error(None, "The username, password or token codes are not correct.")
            return form_errors_response(form)

        data = {
            "user": username,
            "password": password,
            "first_code": first_code,
            "second_code": second_code,
            "token": token or "",
        }

        try:
            session = requests.Session()
            with freeipa_user_call():
                # The sync changes the token, so only a failure to connect may move on to the next host.
                response = try_freeipa_hosts(
                    lambda host: session.post(
                        url=f"https://{host}/ipa/session/sync_token",
                        data=data,
                        verify=settings.FREEIPA_VERIFY_SSL,
                        timeout=freeipa_request_timeout(),
                    ),
                    retry_on=is_connect_failure,
                )
            if response.ok and "Token sync rejected" not in response.text:
                log_security_event(
                    logger,
                    logging.INFO,
                    "OTP token synced",
                    event="astra.security.auth.otp_sync.synced",
                    endpoint="otp-sync",
                    username=username,
                )
                messages.success(request, "Token successfully synchronized")
                return JsonResponse({"ok": True})

            record_password_failure(request, username)
            log_failure("invalid_credentials")
            form.add_error(None, "The username, password or token codes are not correct.")
        except FREEIPA_AVAILABILITY_ERRORS as error:
            log_failure("freeipa_unavailable", level=logging.WARNING, error=error)
            form.add_error(None, MSG_SERVICE_UNAVAILABLE)
        except requests.exceptions.RequestException as error:
            log_failure("request_failed", level=logging.WARNING, error=error)
            form.add_error(None, "No IPA server available")
        except Exception as error:  # noqa: BLE001  logged
            log_failure("unexpected_error", kind="unexpected_error", level=logging.ERROR, error=error)
            if settings.DEBUG:
                form.add_error(None, f"Something went wrong (debug): {error}")
            else:
                form.add_error(None, "Something went wrong")

    return form_errors_response(form)
