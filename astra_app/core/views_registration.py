import logging
import re
import time
from contextlib import AbstractContextManager
from functools import partial
from smtplib import SMTPRecipientsRefused
from urllib.parse import quote

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.models import User
from django.core import signing
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.urls import reverse
from django.utils import timezone
from python_freeipa import ClientMeta, exceptions

from core.account_invitation_reconcile import (
    invitation_is_for_email,
    load_account_invitation_from_token,
    reconcile_account_invitation_for_username,
)
from core.auth_throttle import emit_rate_limit_denial_log, freeipa_cost_budget_error
from core.email_context import token_email_context
from core.form_payloads import TEXT_INPUT_ATTRS, form_errors_response, form_field_payload, form_payload
from core.freeipa.circuit_breaker import is_freeipa_availability_error
from core.freeipa.client import build_freeipa_client, is_freeipa_noop, with_freeipa_service_client_retry
from core.freeipa.stageuser import CREATION_TIME_ATTR, stage_creation_timestamp, stage_user_expires_at
from core.freeipa.user import FreeIPAUser
from core.freeipa.utils import invalidate_user_cache, invalidate_users_list_cache, parse_freeipa_datetime
from core.logging_extras import log_security_event
from core.middleware import without_django_error_log
from core.public_urls import build_public_absolute_url
from core.rate_limit import (
    allow_request,
    allow_validation_mail_to,
    claim_once,
    clear_rate_limit,
    count_untrusted_mail,
    refund_request,
    refund_validation_mail_to,
    request_client_ip,
)
from core.templated_email import queue_templated_email
from core.text import normalize_str
from core.views_auth import PENDING_ACCOUNT_INVITATION_TOKEN_SESSION_KEY
from core.views_utils import (
    advisory_xact_lock,
    json_anonymous_only,
    json_error,
    json_methods_only,
    request_data,
)

from .forms_registration import (
    USERNAME_RE,
    PasswordSetForm,
    RegistrationAddressForm,
    RegistrationForm,
    ResendRegistrationEmailForm,
)
from .tokens import make_registration_activation_token, read_registration_activation_token

logger = logging.getLogger(__name__)

# Keyed on the username alone (see confirm_api): a short window that renews all day, and a long cap.
_RESEND_SCOPE = "auth.registration_resend"
_RESEND_LONG_SCOPE = "auth.registration_resend_long"
# Keyed on one registration (username and creation time): corrections of its address.
_ADDRESS_SCOPE = "auth.registration_address"
# The site-wide cap on new stage users; keyed on nothing else.
_GLOBAL_SCOPE = "auth.registration_global"

REGISTRATION_THROTTLED_MESSAGE = "Too many registration attempts. Please try again later."
REGISTRATION_TEMPORARILY_UNAVAILABLE_MESSAGE = (
    "Registration is temporarily unavailable. Please try again in a few minutes. "
    "If the problem continues, contact support."
)
REGISTRATION_ACTIVATION_TEMPORARY_VERIFICATION_FAILURE_MESSAGE = (
    "We could not verify your registration right now. Please try the activation link again in a few minutes."
)
REGISTRATION_CONFIRM_TEMPORARY_VERIFICATION_FAILURE_MESSAGE = (
    "We could not verify your registration right now. Please try again in a few minutes or use the link from your email again."
)
REGISTRATION_CONFIRM_RESENT_MESSAGE = (
    "If a registration is pending for this username, its address validation email has been sent again. "
    "Make sure it did not land in your spam folder. Already activated? Please log in."
)
REGISTRATION_ACTIVATION_FOLLOW_UP_WARNING_MESSAGE = (
    "Your account may already be ready. Please try signing in. If you cannot sign in yet, wait a few minutes and try again."
)
RESEND_THROTTLED_MESSAGE = "Too many resend attempts. Please try again later."
# The one answer for every username to a browser that may not change its address.
REGISTRATION_ADDRESS_NOT_CHANGEABLE_MESSAGE = "This registration can't be changed from this browser."
REGISTRATION_ADDRESS_CHANGE_FAILED_MESSAGE = "Your address could not be changed, please try again later."
REGISTRATION_ADDRESS_CHANGED_MESSAGE = "We sent a link to the address shown below."
REGISTRATION_EMAIL_SEND_FAILED_MESSAGE = "We could not send you the address validation email, please retry later"
REGISTRATION_BUSY_MESSAGE = "This registration is being changed. Please try again in a moment."

# Which registration this browser made: its username and creation time, never the address.
_MARKER_SESSION_KEY = "_registration_marker"


def _log_registration(
    level: int,
    message: str,
    kind: str,
    *,
    username: str,
    error: Exception | None = None,
    traceback: bool = False,
    **fields: object,
) -> None:
    log_security_event(
        logger,
        level,
        message,
        event=f"astra.security.registration.{kind}",
        **fields,
        username=username,
        error=error,
        traceback=traceback,
        stacklevel=2,
    )


def _load_registration_stage_data(
    username: str,
    *,
    include_client: bool = False,
) -> dict[str, object] | tuple[ClientMeta, dict[str, object] | None] | None:
    not_found = object()
    stage_client: ClientMeta | None = None

    def _get_service_client() -> ClientMeta:
        nonlocal stage_client

        stage_client = FreeIPAUser.get_client()
        return stage_client

    def _load_stageuser(client: ClientMeta) -> object:
        try:
            # Everything: the creation time tells one registration of a username from the next.
            return client.stageuser_show(username, o_all=True)
        except exceptions.NotFound:
            return not_found

    stage = with_freeipa_service_client_retry(_get_service_client, _load_stageuser)
    if stage is not_found:
        stage_data = None
    elif not isinstance(stage, dict):
        stage_data = None
    else:
        result = stage.get("result")
        stage_data = result if isinstance(result, dict) else None

    if include_client:
        if stage_client is None:
            raise RuntimeError("Registration stage lookup did not return a client")
        return stage_client, stage_data

    return stage_data


def _stage_value(stage_data: dict[str, object], attr: str) -> str:
    """The first value of a stage user's attribute, or ""."""
    value = stage_data.get(attr)
    if isinstance(value, list):
        value = value[0] if value else ""
    return str(value or "")


def _link_ttl_seconds(stage_data: dict[str, object]) -> int:
    """How long a new link may live: it must not outlive the stage user, which the sweep may not have reached yet."""
    ttl_seconds = settings.EMAIL_VALIDATION_TOKEN_TTL_SECONDS
    expires_at = stage_user_expires_at(stage_data)
    if expires_at is None:
        return ttl_seconds
    return min(ttl_seconds, int((expires_at - timezone.now()).total_seconds()))


def _registration_lock(username: str) -> AbstractContextManager[bool]:
    """One change of a pending registration at a time; yields False if another holds it."""
    return advisory_xact_lock(f"registration:{username.lower()}", wait=False)


def _marked_creation_time(request: HttpRequest, username: str) -> str | None:
    """The creation time of the registration of `username` made in this browser, if it made one."""
    marker = request.session.get(_MARKER_SESSION_KEY)
    if marker is None or marker["username"] != username:
        return None
    return marker["created"]


def _load_marked_stage_data(username: str, created: str) -> dict[str, object] | None:
    """The stage user of the marked registration; None once it is gone, or the name registered again."""
    stage_data = _load_registration_stage_data(username)
    if stage_data is None:
        return None
    # An unreadable creation time reads as None, which matches nothing.
    if parse_freeipa_datetime(stage_data.get(CREATION_TIME_ATTR)) != parse_freeipa_datetime({"__datetime__": created}):
        return None
    return stage_data


def _marked_address(request: HttpRequest, username: str) -> str | None:
    """The address to show the browser that registered `username`, or None for the ordinary page."""
    created = _marked_creation_time(request, username)
    if created is None or freeipa_cost_budget_error(
        request, endpoint="register-confirm-status", message="", typed_name=username, own_client_budget=True
    ):
        return None
    try:
        stage_data = _load_marked_stage_data(username, created)
    except Exception as exc:  # noqa: BLE001  logged; the ordinary page needs no directory
        _log_registration(
            logging.WARNING, "Registration status lookup failed", "status_lookup_failed", username=username, error=exc
        )
        return None
    if stage_data is None:
        return None
    return _stage_value(stage_data, "mail") or None


def _pending_invitation_token(request: HttpRequest) -> str | None:
    """The invitation this browser arrived with, while it is still good."""
    token = normalize_str(request.session.get(PENDING_ACCOUNT_INVITATION_TOKEN_SESSION_KEY))
    if token and load_account_invitation_from_token(token) is not None:
        return token
    return None


def _is_invited_address(invitation_token: str | None, email: str) -> bool:
    # An invitee signing up with the invited address is not held up by the site-wide cap,
    # which strangers can spend. The per-client and per-inbox limits still apply.
    invitation = load_account_invitation_from_token(invitation_token or "")
    return invitation is not None and invitation_is_for_email(invitation, email)


def _registration_client_allowed(request: HttpRequest, *, endpoint: str, subject: str) -> bool:
    """Charge one registration attempt to the client."""
    limit = settings.AUTH_RATE_LIMIT_REGISTRATION_LIMIT
    window_seconds = settings.AUTH_RATE_LIMIT_REGISTRATION_WINDOW_SECONDS
    # Keyed on the client alone: the username and email are the attacker's choice, so keying
    # on them would give every made-up account its own budget.
    if allow_request(
        scope="auth.registration_initiation",
        key_parts=[request_client_ip(request)],
        limit=limit,
        window_seconds=window_seconds,
    ):
        return True
    emit_rate_limit_denial_log(
        request, endpoint=endpoint, limit=limit, window_seconds=window_seconds, subject=subject
    )
    return False


def _charge_registration_mail(request: HttpRequest, *, email: str, invited: bool, endpoint: str, subject: str) -> bool:
    """Spend the per-inbox and site-wide budgets; False once either is spent.

    Called only for an attempt that will write a stage user and send mail, so a taken name, a
    client already refused, or an invalid form cannot spend a budget that is shared with
    strangers. Bounds the mail (SES bounce rate) and FreeIPA writes that rotating addresses
    could buy. Refused before the write, so a denial reserves nothing.
    """
    if not allow_validation_mail_to(email):
        emit_rate_limit_denial_log(
            request,
            endpoint=endpoint,
            limit=settings.AUTH_RATE_LIMIT_VALIDATION_MAIL_LIMIT,
            window_seconds=settings.AUTH_RATE_LIMIT_VALIDATION_MAIL_WINDOW_SECONDS,
            subject=subject,
        )
        return False

    global_limit = settings.AUTH_RATE_LIMIT_REGISTRATION_GLOBAL_LIMIT
    global_window_seconds = settings.AUTH_RATE_LIMIT_REGISTRATION_GLOBAL_WINDOW_SECONDS
    if not invited and not allow_request(
        scope=_GLOBAL_SCOPE, key_parts=[], limit=global_limit, window_seconds=global_window_seconds
    ):
        # No mail will be sent, so retrying while the cap is spent must not use up the inbox.
        refund_validation_mail_to(email)
        emit_rate_limit_denial_log(
            request, endpoint=endpoint, limit=global_limit, window_seconds=global_window_seconds, subject=subject
        )
        # Once per window, so an attack does not flood the alert channel.
        if claim_once("auth.registration_global.alerted", ttl_seconds=global_window_seconds):
            _log_registration(
                logging.ERROR,
                "Block started",
                "block_started",
                block="registration_global",
                blocked="everyone",
                endpoint=endpoint,
                username=subject,
            )
        return False
    return True


def _refund_registration_mail(*, email: str, invited: bool) -> None:
    """Give back what was charged when FreeIPA refused the write: no mail will follow."""
    refund_validation_mail_to(email)
    if not invited:
        refund_request(scope=_GLOBAL_SCOPE, key_parts=[])


def _resend_budget_spent(request: HttpRequest, *, username: str, endpoint: str) -> bool:
    """Charge one mail to the pending registration of `username`; True once a budget is spent."""
    # Keyed on the username alone: each resend mails the registrant, so rotating client IPs
    # must not buy more emails to the same inbox.
    # Short windows renew all day, so a second, long window caps the total per stage user.
    for scope, limit, window_seconds in (
        (
            _RESEND_SCOPE,
            settings.AUTH_RATE_LIMIT_REGISTRATION_LIMIT,
            settings.AUTH_RATE_LIMIT_REGISTRATION_WINDOW_SECONDS,
        ),
        (
            _RESEND_LONG_SCOPE,
            settings.AUTH_RATE_LIMIT_REGISTRATION_RESEND_LIMIT,
            settings.AUTH_RATE_LIMIT_REGISTRATION_RESEND_WINDOW_SECONDS,
        ),
    ):
        if not allow_request(scope=scope, key_parts=[username], limit=limit, window_seconds=window_seconds):
            emit_rate_limit_denial_log(
                request, endpoint=endpoint, limit=limit, window_seconds=window_seconds, subject=username
            )
            return True
    return False


def _send_registration_email(
    *,
    username: str,
    email: str,
    first_name: str,
    last_name: str,
    ttl_seconds: int,
    invitation_token: str | None = None,
) -> None:
    # "exp" ends the link with the stage user, which a resent link would otherwise outlive.
    payload: dict[str, str | int] = {"u": username, "e": email, "exp": int(time.time()) + ttl_seconds}
    if invitation_token:
        payload["i"] = invitation_token
    queue_templated_email(
        recipients=[email],
        sender=settings.DEFAULT_FROM_EMAIL,
        template_name=settings.REGISTRATION_EMAIL_TEMPLATE_NAME,
        context={
            "username": username,
            "email": email,
            "first_name": first_name,
            "last_name": last_name,
            "full_name": f"{first_name} {last_name}".strip() or username,
            "confirm_url": build_public_absolute_url(reverse("register-confirm")) + f"?username={quote(username)}",
            **token_email_context(
                url_name="register-activate",
                url_key="activate_url",
                token=make_registration_activation_token(payload),
                ttl_seconds=ttl_seconds,
            ),
        },
        priority="high",
    )
    count_untrusted_mail()


def _load_registration_invitation_token(request: HttpRequest) -> str:
    invite_token = normalize_str(request.GET.get("invite"))
    invitation_token = ""
    if invite_token:
        invitation = load_account_invitation_from_token(invite_token)
        if invitation is not None:
            request.session[PENDING_ACCOUNT_INVITATION_TOKEN_SESSION_KEY] = invite_token
            invitation_token = invite_token
    if not invitation_token:
        session_invite_token = normalize_str(request.session.get(PENDING_ACCOUNT_INVITATION_TOKEN_SESSION_KEY))
        if session_invite_token and load_account_invitation_from_token(session_invite_token) is not None:
            invitation_token = session_invite_token
    return invitation_token


def _serialize_registration_form(*, form: RegistrationForm | ResendRegistrationEmailForm | PasswordSetForm) -> dict[str, object]:
    return form_payload(form, partial(form_field_payload, allowed_attrs=TEXT_INPUT_ATTRS))


@json_methods_only("GET", "POST")
@json_anonymous_only
def register_api(request: HttpRequest) -> HttpResponse:
    if request.method == "GET":
        form = RegistrationForm(initial={"invitation_token": _load_registration_invitation_token(request)})
        return JsonResponse(
            {"registration_open": settings.REGISTRATION_OPEN, "form": _serialize_registration_form(form=form)}
        )

    if not settings.REGISTRATION_OPEN:
        return json_error("Registration is closed at the moment.", status=403)

    data = request_data(request)
    typed_name = normalize_str(data.get("username")).lower() or normalize_str(data.get("email")).lower()

    # A throttled client gets only the message. Putting it on the form would validate the form,
    # and so answer whether the posted username is available.
    if not _registration_client_allowed(request, endpoint="register", subject=typed_name):
        return json_error(REGISTRATION_THROTTLED_MESSAGE, status=429)

    # Before the form and every FreeIPA call it makes, like the other anonymous FreeIPA routes.
    cost_error = freeipa_cost_budget_error(
        request, endpoint="register", message=REGISTRATION_THROTTLED_MESSAGE, typed_name=typed_name
    )
    if cost_error is not None:
        return json_error(cost_error[1], status=cost_error[0])

    form = RegistrationForm(data)
    if form.is_valid():
        username = form.cleaned_data["username"]
        first_name = form.cleaned_data["first_name"].strip()
        last_name = form.cleaned_data["last_name"].strip()
        email = form.cleaned_data["email"]
        invitation_token = form.cleaned_data["invitation_token"]

        common_name = f"{first_name} {last_name}".strip() or username

        freeipa_phase = "service_login"
        last_unauthorized_phase: str | None = None
        get_client_calls = 0
        stageuser_add_calls = 0
        duplicate_stageuser_result = object()
        duplicate_entry_error: exceptions.DuplicateEntry | None = None
        username_taken = False
        budget_ok: bool | None = None
        invited = _is_invited_address(invitation_token, email)
        created = stage_creation_timestamp()

        def _refund_registration_budgets() -> None:
            if budget_ok:
                _refund_registration_mail(email=email, invited=invited)

        def _get_service_client() -> ClientMeta:
            nonlocal freeipa_phase, get_client_calls, last_unauthorized_phase

            freeipa_phase = "service_login"
            get_client_calls += 1
            try:
                return FreeIPAUser.get_client()
            except exceptions.Unauthorized:
                last_unauthorized_phase = freeipa_phase
                raise

        def _create_stageuser(client: ClientMeta) -> object:
            nonlocal freeipa_phase, stageuser_add_calls, last_unauthorized_phase, duplicate_entry_error, username_taken
            nonlocal budget_ok

            freeipa_phase = "stageuser_add"
            stageuser_add_calls += 1
            try:
                # stageuser_add does not check groups, and activation refuses a group's name because
                # every user gets a private group of that name. Checking here, with active users,
                # names the field instead of failing later.
                for lookup in (client.user_show, client.group_show):
                    try:
                        lookup(username, o_all=False, o_no_members=True)
                    except exceptions.NotFound:
                        continue
                    username_taken = True
                    return duplicate_stageuser_result
                # Memoized: the retry after an expired service session must not charge twice.
                if budget_ok is None:
                    budget_ok = _charge_registration_mail(
                        request, email=email, invited=invited, endpoint="register", subject=username
                    )
                if not budget_ok:
                    return duplicate_stageuser_result
                return client.stageuser_add(
                    username,
                    o_givenname=first_name,
                    o_sn=last_name,
                    o_cn=common_name,
                    o_mail=email,
                    o_loginshell=settings.FREEIPA_DEFAULT_LOGIN_SHELL,
                    fasstatusnote="active",
                    fascreationtime=created,
                )
            except exceptions.Unauthorized:
                last_unauthorized_phase = freeipa_phase
                raise
            except exceptions.DuplicateEntry as e:
                # A pending registration holds the name, or some account holds the email.
                _refund_registration_budgets()
                duplicate_entry_error = e
                return duplicate_stageuser_result
            except exceptions.ValidationError:
                # FreeIPA is stricter than the form about some addresses (e.g. `a@[127.0.0.1]`).
                _refund_registration_budgets()
                raise

        try:
            result = with_freeipa_service_client_retry(_get_service_client, _create_stageuser)
            if budget_ok is False:
                return json_error(REGISTRATION_THROTTLED_MESSAGE, status=429)
            if result is duplicate_stageuser_result and username_taken:
                form.add_error("username", f"The username '{username}' is already taken.")
                return form_errors_response(form)
            if result is duplicate_stageuser_result:
                _log_registration(
                    logging.INFO,
                    "Registration duplicate entry",
                    "duplicate_entry",
                    email=email,
                    username=username,
                    error=duplicate_entry_error,
                )
                form.add_error(None, f"The username '{username}' or the email address '{email}' are already taken.")
                return form_errors_response(form)
        except exceptions.ValidationError as e:
            # FreeIPA often encodes field name inside the message; keep it generic.
            _log_registration(
                logging.INFO,
                "Registration validation error",
                "validation_error",
                email=email,
                username=username,
                error=e,
            )
            form.add_error(None, str(e))
            return form_errors_response(form)
        except exceptions.Unauthorized as e:
            retry_attempted = get_client_calls > 1 or stageuser_add_calls > 1
            _log_registration(
                logging.WARNING,
                "Registration FreeIPA Unauthorized",
                "freeipa_unauthorized",
                email=email,
                freeipa_phase=last_unauthorized_phase or freeipa_phase,
                freeipa_exception_class=e.__class__.__name__,
                retry_attempted=retry_attempted,
                retry_outcome="failed" if retry_attempted else "not_attempted",
                username=username,
                error=e,
            )
            form.add_error(None, REGISTRATION_TEMPORARILY_UNAVAILABLE_MESSAGE)
            return form_errors_response(form)
        except exceptions.FreeIPAError as e:
            _log_registration(
                logging.WARNING,
                "Registration FreeIPA error",
                "freeipa_error",
                email=email,
                username=username,
                error=e,
            )
            if settings.DEBUG:
                form.add_error(None, f"An error occurred while creating the account (debug): {e}")
            else:
                form.add_error(None, "An error occurred while creating the account, please try again.")
            return form_errors_response(form)
        except Exception as e:  # noqa: BLE001  logged
            _log_registration(
                logging.ERROR,
                "Registration unexpected error",
                "unexpected_error",
                email=email,
                username=username,
                error=e,
                traceback=True,
            )
            if settings.DEBUG:
                form.add_error(None, f"Unable to create account (debug): {e}")
            else:
                form.add_error(None, "Unable to create account due to an internal error.")
            return form_errors_response(form)

        # Anyone can spend a pending registrant's resends, so a new stage user (the old one is
        # gone) must not inherit a budget a stranger used up.
        for scope in (_RESEND_SCOPE, _RESEND_LONG_SCOPE):
            clear_rate_limit(scope=scope, key_parts=[username])

        # A new key, so that a session somebody planted in this browser gets no say over the address.
        request.session.cycle_key()
        request.session[_MARKER_SESSION_KEY] = {"username": username, "created": created}

        retry_attempted = get_client_calls > 1 or stageuser_add_calls > 1
        if retry_attempted:
            _log_registration(
                logging.INFO,
                "Registration FreeIPA Unauthorized recovered",
                "freeipa_unauthorized",
                email=email,
                freeipa_phase=last_unauthorized_phase or freeipa_phase,
                freeipa_exception_class="Unauthorized",
                retry_attempted=True,
                retry_outcome="recovered",
                username=username,
            )
        _log_registration(logging.INFO, "Registration started", "started", email=email, username=username)

        try:
            _send_registration_email(
                username=username,
                email=email,
                first_name=first_name,
                last_name=last_name,
                ttl_seconds=settings.EMAIL_VALIDATION_TOKEN_TTL_SECONDS,
                invitation_token=invitation_token,
            )
        except (ConnectionRefusedError, SMTPRecipientsRefused) as e:
            _log_registration(
                logging.ERROR,
                "Registration email send failed",
                "email_send_failed",
                email=email,
                username=username,
                error=e,
            )
            messages.error(request, "We could not send you the address validation email, please retry later")
        except Exception as e:  # noqa: BLE001  logged
            _log_registration(
                logging.ERROR,
                "Registration email send unexpected failure",
                "email_send_failed",
                email=email,
                username=username,
                error=e,
                traceback=True,
            )
            if settings.DEBUG:
                messages.error(request, f"We could not send the validation email (debug): {e}")
            else:
                messages.error(request, "We could not send you the address validation email, please retry later")

        return JsonResponse({"ok": True, "username": username})

    return form_errors_response(form)


@json_methods_only("GET", "POST")
@json_anonymous_only
def confirm_api(request: HttpRequest) -> HttpResponse:
    username = normalize_str(request.GET.get("username"))
    if not username:
        return json_error("No username provided", status=400)

    if request.method == "GET":
        form = ResendRegistrationEmailForm(initial={"username": username})
        payload = {"username": username, "form": _serialize_registration_form(form=form)}
        address = _marked_address(request, username)
        if address is not None:
            payload["email"] = address
        return JsonResponse(payload)

    form = ResendRegistrationEmailForm(request_data(request), initial={"username": username})
    if form.is_valid():
        # No registration can have this username; answer as for an unknown one, charging nothing.
        if not re.fullmatch(USERNAME_RE, username):
            messages.success(request, REGISTRATION_CONFIRM_RESENT_MESSAGE)
            return JsonResponse({"ok": True})

        # Before the username budgets: it bounds how many throttle rows one client can create.
        cost_error = freeipa_cost_budget_error(
            request,
            endpoint="register-confirm",
            message=RESEND_THROTTLED_MESSAGE,
            typed_name=username,
            site_wide_ceiling=True,
        )
        if cost_error is not None:
            return json_error(cost_error[1], status=cost_error[0])

        if _resend_budget_spent(request, username=username, endpoint="register-confirm"):
            return json_error(RESEND_THROTTLED_MESSAGE, status=429)

        # The stage user is only looked up to resend: anyone can open this page for any username,
        # so the GET must not reveal whether (or with which email) a registration is pending.
        try:
            stage_data = _load_registration_stage_data(username)
        except Exception as exc:
            if is_freeipa_availability_error(exc):
                raise

            _log_registration(
                logging.ERROR,
                "Registration confirm verification failed",
                "confirm.verification_failed",
                endpoint="register-confirm",
                username=username,
                error=exc,
                traceback=True,
            )
            return json_error(REGISTRATION_CONFIRM_TEMPORARY_VERIFICATION_FAILURE_MESSAGE, status=503)

        # No stage user (e.g. a stale page after activation): nothing to send to, but answering
        # differently would tell anyone posting here whether a registration is pending.
        if not isinstance(stage_data, dict):
            messages.success(request, REGISTRATION_CONFIRM_RESENT_MESSAGE)
            return JsonResponse({"ok": True})

        email = _stage_value(stage_data, "mail")
        ttl_seconds = _link_ttl_seconds(stage_data)

        # Other stage users may target the same inbox. Answering differently would reveal that
        # a registration is pending, so the send is skipped silently.
        if ttl_seconds <= 0 or not email or not allow_validation_mail_to(email):
            _log_registration(
                logging.WARNING,
                "Registration resend skipped (expired registration or per-address mail limit)",
                "resend_skipped",
                email=email,
                username=username,
            )
            messages.success(request, REGISTRATION_CONFIRM_RESENT_MESSAGE)
            return JsonResponse({"ok": True})

        try:
            _send_registration_email(
                username=username,
                email=email,
                first_name=_stage_value(stage_data, "givenname"),
                last_name=_stage_value(stage_data, "sn"),
                ttl_seconds=ttl_seconds,
                invitation_token=_pending_invitation_token(request),
            )
        except Exception as e:  # noqa: BLE001  logged
            _log_registration(
                logging.ERROR,
                "Resend registration email failed",
                "email_send_failed",
                email=email,
                username=username,
                error=e,
                traceback=True,
            )
            return json_error(REGISTRATION_EMAIL_SEND_FAILED_MESSAGE, status=502)
        _log_registration(logging.INFO, "Registration link resent", "link_resent", email=email, username=username)
        messages.success(request, REGISTRATION_CONFIRM_RESENT_MESSAGE)
        return JsonResponse({"ok": True})

    return form_errors_response(form)


@json_methods_only("POST")
@json_anonymous_only
def address_api(request: HttpRequest) -> HttpResponse:
    """Correct the address of the pending registration this browser made, and mail a new link there."""
    username = normalize_str(request.GET.get("username"))
    # Before anything that differs by username: every other browser gets this one answer, at no cost.
    created = _marked_creation_time(request, username)
    if created is None:
        return json_error(REGISTRATION_ADDRESS_NOT_CHANGEABLE_MESSAGE, status=403)
    if not settings.REGISTRATION_OPEN:
        return json_error("Registration is closed at the moment.", status=403)

    if not _registration_client_allowed(request, endpoint="register-address", subject=username):
        return json_error(REGISTRATION_THROTTLED_MESSAGE, status=429)
    cost_error = freeipa_cost_budget_error(
        request, endpoint="register-address", message=REGISTRATION_THROTTLED_MESSAGE, typed_name=username
    )
    if cost_error is not None:
        return json_error(cost_error[1], status=cost_error[0])

    form = RegistrationAddressForm(request_data(request))
    if not form.is_valid():
        return form_errors_response(form)

    with _registration_lock(username) as locked:
        if not locked:
            return json_error(REGISTRATION_BUSY_MESSAGE, status=409)
        return _change_marked_address(request, form=form, username=username, created=created)


def _change_marked_address(
    request: HttpRequest, *, form: RegistrationAddressForm, username: str, created: str
) -> HttpResponse:
    email = form.cleaned_data["email"]
    try:
        stage_data = _load_marked_stage_data(username, created)
    except Exception as exc:
        if is_freeipa_availability_error(exc):
            raise
        _log_registration(
            logging.WARNING,
            "Registration address lookup failed",
            "address_lookup_failed",
            email=email,
            username=username,
            error=exc,
        )
        return without_django_error_log(
            json_error(REGISTRATION_CONFIRM_TEMPORARY_VERIFICATION_FAILURE_MESSAGE, status=503)
        )
    ttl_seconds = 0 if stage_data is None else _link_ttl_seconds(stage_data)
    if stage_data is None or ttl_seconds <= 0:
        return json_error(REGISTRATION_ADDRESS_NOT_CHANGEABLE_MESSAGE, status=403)

    # The registration's own budget, so that a stranger's resends cannot stop its owner correcting it.
    change_budget = {"scope": _ADDRESS_SCOPE, "key_parts": [username, created]}
    limit = settings.AUTH_RATE_LIMIT_REGISTRATION_ADDRESS_LIMIT
    window_seconds = settings.AUTH_RATE_LIMIT_REGISTRATION_ADDRESS_WINDOW_SECONDS
    if not allow_request(**change_budget, limit=limit, window_seconds=window_seconds):
        emit_rate_limit_denial_log(
            request, endpoint="register-address", limit=limit, window_seconds=window_seconds, subject=username
        )
        return json_error(REGISTRATION_THROTTLED_MESSAGE, status=429)

    invitation_token = _pending_invitation_token(request)
    invited = _is_invited_address(invitation_token, email)
    if not _charge_registration_mail(
        request, email=email, invited=invited, endpoint="register-address", subject=username
    ):
        refund_request(**change_budget)
        return json_error(REGISTRATION_THROTTLED_MESSAGE, status=429)

    def _refund_budgets() -> None:
        _refund_registration_mail(email=email, invited=invited)
        refund_request(**change_budget)

    def _change_address(client: ClientMeta) -> exceptions.FreeIPAError | None:
        try:
            client.stageuser_mod(username, o_mail=email)
        except (exceptions.Unauthorized, exceptions.PasswordExpired):
            raise
        except exceptions.FreeIPAError as refusal:
            if is_freeipa_availability_error(refusal):
                raise
            # Returned, as the retry wrapper logs what is raised as an error.
            return refusal
        return None

    # FreeIPA refuses a change to what is already there; the link is just sent again.
    old_email = _stage_value(stage_data, "mail").lower()
    if email != old_email:
        try:
            refusal = with_freeipa_service_client_retry(FreeIPAUser.get_client, _change_address)
        except Exception as exc:
            _refund_budgets()
            if is_freeipa_availability_error(exc):
                raise
            _log_registration(
                logging.WARNING,
                "Registration address change failed",
                "address_change_failed",
                old=old_email,
                new=email,
                username=username,
                error=exc,
            )
            form.add_error(None, REGISTRATION_ADDRESS_CHANGE_FAILED_MESSAGE)
            return form_errors_response(form)
        if refusal is not None and not is_freeipa_noop(refusal):
            _refund_budgets()
            if isinstance(refusal, exceptions.DuplicateEntry):
                form.add_error("email", f"The email address '{email}' is already taken.")
            elif isinstance(refusal, exceptions.ValidationError):
                form.add_error("email", str(refusal))
            else:
                _log_registration(
                    logging.WARNING,
                    "Registration address change refused",
                    "address_change_refused",
                    old=old_email,
                    new=email,
                    username=username,
                    error=refusal,
                )
                form.add_error(None, REGISTRATION_ADDRESS_CHANGE_FAILED_MESSAGE)
            return form_errors_response(form)
        _log_registration(
            logging.INFO,
            "Registration address changed",
            "address_changed",
            old=old_email,
            new=email,
            username=username,
        )

    try:
        _send_registration_email(
            username=username,
            email=email,
            first_name=_stage_value(stage_data, "givenname"),
            last_name=_stage_value(stage_data, "sn"),
            ttl_seconds=ttl_seconds,
            invitation_token=invitation_token,
        )
    except Exception as exc:  # noqa: BLE001  the address is changed; "Send it again" can follow
        _log_registration(
            logging.WARNING,
            "Registration address change email failed",
            "email_send_failed",
            email=email,
            username=username,
            error=exc,
        )
        return without_django_error_log(json_error(REGISTRATION_EMAIL_SEND_FAILED_MESSAGE, status=502))
    if email == old_email:
        _log_registration(logging.INFO, "Registration link resent", "link_resent", email=email, username=username)
    messages.success(request, REGISTRATION_ADDRESS_CHANGED_MESSAGE)
    return JsonResponse({"ok": True})


def _log_rejected_link(
    reason: str, *, username: str = "", level: int = logging.WARNING, **addresses: str
) -> None:
    log_security_event(
        logger,
        level,
        "Registration link rejected",
        event="astra.security.registration.link_rejected",
        reason=reason,
        **addresses,
        username=username,
        stacklevel=2,
    )


@json_methods_only("GET", "POST")
@json_anonymous_only
def activate_api(request: HttpRequest) -> HttpResponse:
    token_string = normalize_str(request.GET.get("token"))
    if not token_string:
        _log_rejected_link("missing_token")
        return json_error("No token provided, please check your email validation link.", status=400)

    try:
        token = read_registration_activation_token(token_string)
    except signing.SignatureExpired:
        _log_rejected_link("expired")
        return json_error("This token is no longer valid, please register again.", status=400)
    except signing.BadSignature:
        _log_rejected_link("bad_link")
        return json_error("The token is invalid, please register again.", status=400)

    username = normalize_str(token.get("u"))
    proven_email = normalize_str(token.get("e"))
    invitation_token = normalize_str(token.get("i"))

    # One valid link can be replayed endlessly, each time costing a stage-user lookup.
    cost_error = freeipa_cost_budget_error(
        request,
        endpoint="register-activate",
        message="Too many requests. Please try again later.",
        typed_name=username,
    )
    if cost_error is not None:
        return json_error(cost_error[1], status=cost_error[0])

    activate = partial(
        _activate_registration,
        request,
        username=username,
        proven_email=proven_email,
        invitation_token=invitation_token,
    )
    if request.method == "GET":
        return activate()
    # An address change must not come between the comparison and the activation.
    with _registration_lock(username) as locked:
        if not locked:
            return json_error(REGISTRATION_BUSY_MESSAGE, status=409)
        return activate()


def _secure_activated_address(client: ClientMeta, username: str, proven_email: str) -> bool:
    """After a failed write, don't leave an account usable with an address nobody proved.

    False when the address could not be written; the account is then disabled.
    """
    try:
        client.user_mod(username, o_mail=proven_email)
        return True
    except Exception as exc:  # noqa: BLE001  the account is disabled instead
        if is_freeipa_noop(exc):
            return True
        _log_registration(
            logging.ERROR,
            "Activated account's address could not be written, disabling",
            "address_not_written",
            email=proven_email,
            username=username,
            error=exc,
        )
    try:
        client.user_disable(username)
    except Exception as exc:  # noqa: BLE001  logged for an operator to disable it
        _log_registration(
            logging.ERROR,
            "Activated account could not be disabled",
            "disable_failed",
            email=proven_email,
            username=username,
            error=exc,
        )
    return False


def _log_address_validated(username: str, proven_email: str) -> None:
    _log_registration(
        logging.INFO,
        "Email address validated",
        "email_validated",
        attr="mail",
        new=proven_email,
        username=username,
    )


def _activate_registration(
    request: HttpRequest, *, username: str, proven_email: str, invitation_token: str
) -> HttpResponse:
    try:
        client, stage_data = _load_registration_stage_data(username, include_client=True)
    except Exception as exc:
        if is_freeipa_availability_error(exc):
            raise

        _log_registration(
            logging.ERROR,
            "Registration activation verification failed",
            "activate.verification_failed",
            endpoint="register-activate",
            email=proven_email,
            username=username,
            error=exc,
            traceback=True,
        )
        return json_error(REGISTRATION_ACTIVATION_TEMPORARY_VERIFICATION_FAILURE_MESSAGE, status=503)

    if stage_data is None:
        _log_rejected_link("no_registration", email=proven_email, username=username)
        return json_error("This user cannot be found, please register again.", status=404)

    raw = stage_data.get("mail")
    if isinstance(raw, list):
        user_email = (raw[0] if raw else None)
    else:
        user_email = raw
    if normalize_str(user_email).lower() != proven_email.lower():
        # Ordinary: the first link, opened after the address was corrected.
        _log_rejected_link(
            "email_changed",
            level=logging.INFO,
            token_email=proven_email,
            user_email=normalize_str(user_email),
            username=username,
        )
        return json_error("The username and the email address don't match the token you used, please register again.", status=400)

    form = PasswordSetForm(
        request_data(request) if request.method == "POST" else None,
        password_user=User(username=username, email=normalize_str(user_email)),
    )
    if request.method == "GET":
        return JsonResponse({"username": username, "form": _serialize_registration_form(form=form)})

    if form.is_valid():
        password = form.cleaned_data["password"]
        try:
            client.stageuser_activate(username)
            _log_registration(
                logging.INFO, "Account activated", "activated", email=proven_email, username=username
            )
            if _marked_creation_time(request, username) is not None:
                del request.session[_MARKER_SESSION_KEY]
            # A batch lookup made before now may have remembered the username as unknown.
            invalidate_user_cache(username)
            invalidate_users_list_cache()

            # Set password as a privileged client. With it, the address the link proved: the
            # stage user's may have changed since it was compared.
            try:
                client.user_mod(username, o_userpassword=password, o_mail=proven_email)
            except Exception as e:  # noqa: BLE001  logged
                # Activating again cannot work, as the stage user is gone; a password reset does.
                _log_registration(
                    logging.ERROR,
                    "Activation succeeded but the password could not be set",
                    "password_not_set",
                    email=proven_email,
                    username=username,
                    error=e,
                )
                if _secure_activated_address(client, username, proven_email):
                    _log_address_validated(username, proven_email)
                    warning = (
                        "Your account has been created, but your password could not be set. "
                        'Use "Forgot password?" to choose one.'
                    )
                else:
                    warning = (
                        "Your account has been created, but it could not be set up completely. "
                        "Please contact support."
                    )
                messages.warning(request, warning)
                return JsonResponse({"ok": True})
            _log_address_validated(username, proven_email)

            # Try to un-expire it by changing it "as the user".
            try:
                # Start on the host that took the password above; replicas lag.
                c = build_freeipa_client(client.current_host)
                # python-freeipa signature: change_password(username, new_password, old_password, otp=None)
                c.change_password(username, password, password, otp=None)
            except exceptions.PWChangePolicyError as e:
                _log_registration(
                    logging.INFO,
                    "Activation succeeded but password policy rejected",
                    "password_rejected",
                    email=proven_email,
                    username=username,
                    error=e,
                )
                messages.warning(
                    request,
                    "Your account has been created, but the password you chose does not comply with policy and has been set as expired. Please log in and change it.",
                )
                return JsonResponse({"ok": True})
            except Exception as e:  # noqa: BLE001  logged; the account exists, so the user is told to change the password after login
                _log_registration(
                    logging.WARNING,
                    "Activation password unexpire step failed",
                    "password_unexpire_failed",
                    email=proven_email,
                    username=username,
                    error=e,
                )
                messages.warning(
                    request,
                    "Your account has been created, but an error occurred while setting your password. You may need to change it after logging in.",
                )
                return JsonResponse({"ok": True})

        except exceptions.FreeIPAError as e:
            _log_registration(
                logging.ERROR,
                "Activation failed",
                "activation_failed",
                email=proven_email,
                username=username,
                error=e,
            )
            form.add_error(None, "Something went wrong while creating your account, please try again later.")
        except Exception as e:  # noqa: BLE001  logged
            _log_registration(
                logging.ERROR,
                "Activation failed (unexpected)",
                "activation_failed",
                email=proven_email,
                username=username,
                error=e,
                traceback=True,
            )
            if settings.DEBUG:
                form.add_error(None, f"Something went wrong (debug): {e}")
            else:
                form.add_error(None, "Something went wrong while creating your account, please try again later.")
        else:
            follow_up_warning: str | None = None
            clear_pending_invitation_token = True
            if invitation_token:
                try:
                    invitation = load_account_invitation_from_token(invitation_token)
                    if invitation is not None:
                        reconcile_account_invitation_for_username(
                            invitation=invitation,
                            username=username,
                            now=timezone.now(),
                        )
                except Exception as exc:  # noqa: BLE001  logged; the account is active all the same
                    _log_registration(
                        logging.ERROR,
                        "Registration activation post-success follow-up failed",
                        "activate.follow_up_failed",
                        endpoint="register-activate",
                        email=proven_email,
                        username=username,
                        error=exc,
                        traceback=True,
                    )
                    follow_up_warning = REGISTRATION_ACTIVATION_FOLLOW_UP_WARNING_MESSAGE
                    clear_pending_invitation_token = False

            if clear_pending_invitation_token:
                request.session.pop(PENDING_ACCOUNT_INVITATION_TOKEN_SESSION_KEY, None)

            messages.success(request, "Congratulations, your account has been created! Go ahead and sign in to proceed.")
            if follow_up_warning is not None:
                messages.warning(request, follow_up_warning)
            return JsonResponse({"ok": True})

    return form_errors_response(form)
