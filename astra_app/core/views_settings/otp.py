import base64
import io
import logging
import os
import time
from base64 import b32encode
from collections.abc import Callable
from typing import Final

import pyotp
import qrcode
from django import forms
from django.conf import settings
from django.http import HttpRequest, JsonResponse
from django.utils import timezone
from python_freeipa import ClientMeta, exceptions

from core.account_deletion import invalidate_sessions_for_freeipa_username
from core.account_security import send_account_security_notice
from core.auth_throttle import release_password_guess_reservations
from core.form_payloads import form_errors_response
from core.forms_selfservice import (
    OTP_WRONG_CODE_MESSAGE,
    OTPAddForm,
    OTPConfirmForm,
    OTPTokenActionForm,
    OTPTokenRenameForm,
    ReauthForm,
)
from core.freeipa.client import is_connect_failure, with_freeipa_service_client_retry
from core.freeipa.exceptions import FreeIPAUnavailableError
from core.freeipa.hosts import parse_freeipa_hosts
from core.freeipa.user import FreeIPAUser
from core.freeipa.utils import first_attr_ci, parse_freeipa_datetime
from core.ipa_utils import bool_from_ipa
from core.logging_extras import exception_log_fields
from core.text import normalize_str
from core.views_settings._helpers import _country_code_missing, _freeipa_write_budget_error, _reauthenticate
from core.views_utils import advisory_xact_lock, get_username, json_error, json_post_only

logger = logging.getLogger(__name__)


# Must be the same as KEY_LENGTH in ipaserver/plugins/otptoken.py.
# For maximum compatibility, must be a multiple of 5.
OTP_KEY_LENGTH: Final[int] = 35
# Session slot for the secret issued by the add step, which only the confirm step may enrol.
_OTP_PENDING_SESSION_KEY: Final[str] = "_otp_pending"


def _otp_provisioning(*, username: str, secret: str, description: str) -> tuple[str, str]:
    """Return the otpauth:// URI for an authenticator app and its QR code as base64 PNG."""
    # The first (preferred) host, so the label doesn't depend on which replica answered.
    host = parse_freeipa_hosts(settings.FREEIPA_HOST)[0]
    parts = host.split(".")
    realm = ".".join(parts[1:]).upper() if len(parts) > 1 else host.upper()
    issuer = f"{username}@{realm}" if realm else username
    otp_uri = str(pyotp.TOTP(secret).provisioning_uri(name=description or "(no name)", issuer_name=issuer))

    qr = qrcode.QRCode(box_size=6, border=2)
    qr.add_data(otp_uri)
    qr.make(fit=True)
    buf = io.BytesIO()
    qr.make_image(fill_color="black", back_color="white").save(buf, "PNG")
    return otp_uri, base64.b64encode(buf.getvalue()).decode("ascii")


@json_post_only
def settings_otp_add_api(request: HttpRequest) -> JsonResponse:
    """Reauthenticate and generate a new token secret; the token is only created once settings_otp_confirm_api verifies a code."""
    otp_add_form = OTPAddForm(request.POST, prefix="add")
    if not otp_add_form.is_valid():
        return form_errors_response(otp_add_form)

    if (reauth_error := _reauthenticate(request, otp_add_form)) is not None:
        return reauth_error

    description = normalize_str(otp_add_form.cleaned_data.get("description"))
    secret = b32encode(os.urandom(OTP_KEY_LENGTH)).decode("ascii")
    # Held server-side so the confirm step can only enrol a secret issued after a successful re-authentication.
    request.session[_OTP_PENDING_SESSION_KEY] = {"secret": secret, "description": description, "issued_at": time.time()}
    otp_uri, otp_qr_png_b64 = _otp_provisioning(username=get_username(request), secret=secret, description=description)
    return JsonResponse({"ok": True, "otp_uri": otp_uri, "otp_qr_png_b64": otp_qr_png_b64})


def _otp_country_code_missing(request: HttpRequest) -> JsonResponse | None:
    fu = FreeIPAUser.get(get_username(request), respect_privacy=False)
    return _country_code_missing(fu._user_data if fu else None)


@json_post_only
def settings_otp_confirm_api(request: HttpRequest) -> JsonResponse:
    pending = request.session.get(_OTP_PENDING_SESSION_KEY)
    if pending is None or time.time() - pending["issued_at"] > settings.OTP_ENROLMENT_MAX_AGE_SECONDS:
        request.session.pop(_OTP_PENDING_SESSION_KEY, None)
        return json_error("Your token setup has expired. Please add the token again.", status=400)

    otp_confirm_form = OTPConfirmForm(request.POST, prefix="confirm", secret=pending["secret"])
    if not otp_confirm_form.is_valid():
        return form_errors_response(otp_confirm_form)

    blocked = _otp_country_code_missing(request)
    if blocked is not None:
        return blocked
    if (throttled := _freeipa_write_budget_error(get_username(request))) is not None:
        return throttled

    # Single use once a token is made. Django saves no session for a 5xx, so after a failed write
    # below the secret stays until it expires.
    del request.session[_OTP_PENDING_SESSION_KEY]
    try:
        with_freeipa_service_client_retry(
            FreeIPAUser.get_client,
            lambda client: client.otptoken_add(
                o_ipatokenowner=get_username(request),
                o_description=pending["description"],
                o_type="totp",
                o_ipatokenotpkey=pending["secret"],
            ),
        )
    except Exception as error:
        logger.exception(
            "Failed to create OTP token username=%s", get_username(request), extra=exception_log_fields(error)
        )
        if settings.DEBUG and not isinstance(error, exceptions.FreeIPAError):
            return json_error(f"Cannot create the token (debug): {error}", status=502)
        return json_error("Cannot create the token.", status=502)

    _rotate_session(request, end_others=False)
    send_account_security_notice(username=get_username(request), change="A new OTP token was added to your account.")
    return JsonResponse({"ok": True})


def _otp_token_action_form[F: forms.Form](request: HttpRequest, form_class: type[F]) -> F | JsonResponse:
    """Validate a token action and charge it to the write budget.

    Both come before any FreeIPA call or lock, so looping on a token action that fails later
    (an unknown token id, say) is throttled like one that writes.
    """
    form = form_class(request.POST)
    if not form.is_valid():
        return form_errors_response(form)
    if (throttled := _freeipa_write_budget_error(get_username(request))) is not None:
        return throttled
    return form


def _counts_for_login(token: dict[str, object]) -> bool:
    """Whether FreeIPA takes this token's code at login: enabled, and inside its validity dates."""
    now = timezone.now()
    not_before = parse_freeipa_datetime(token.get("ipatokennotbefore"))
    not_after = parse_freeipa_datetime(token.get("ipatokennotafter"))
    return (
        not bool_from_ipa(token.get("ipatokendisabled"))
        and (not_before is None or not_before <= now)
        and (not_after is None or now <= not_after)
    )


def _surely_not_written(error: Exception) -> bool:
    """Whether a failed write cannot have changed anything; after any other error it may have."""
    refusals = (exceptions.Unauthorized, exceptions.NotFound, exceptions.ValidationError, exceptions.UnknownOption)
    return isinstance(error, (*refusals, FreeIPAUnavailableError)) or is_connect_failure(error)


def _check_otp_token_action(
    request: HttpRequest,
    form: forms.Form,
    *,
    protects_last_token_verb: str | None = None,
    enables_token: bool = False,
) -> JsonResponse | set[str]:
    """Check a charged token action against the user's tokens; return the ids of the enabled ones.

    `protects_last_token_verb` ("delete"/"disable") refuses it for the last enabled token.
    `enables_token` asks for the new token's code when no token is enabled yet.
    """
    blocked = _otp_country_code_missing(request)
    if blocked is not None:
        return blocked

    # The actions run as the service account, which may change anyone's tokens.
    tokens = FreeIPAUser.otp_tokens(get_username(request))
    owned_token_ids = {normalize_str(first_attr_ci(token, "ipatokenuniqueid", "")) for token in tokens}
    if form.cleaned_data["token"] not in owned_token_ids:
        return json_error("Token not found.", status=404)
    enabled_token_ids = {
        normalize_str(first_attr_ci(token, "ipatokenuniqueid", "")) for token in tokens if _counts_for_login(token)
    }
    if isinstance(form, ReauthForm):
        # With no token enabled, login takes the password alone and the code is the new token's.
        needs_new_code = enables_token and not enabled_token_ids
        if needs_new_code and not form.cleaned_data["otp"]:
            form.add_error("otp", OTP_WRONG_CODE_MESSAGE)
            return form_errors_response(form)
        if (reauth_error := _reauthenticate(request, form, with_otp=not needs_new_code)) is not None:
            return reauth_error
        if needs_new_code:
            # A right password is no guess: give its charge back now, so that wrong codes are
            # counted like wrong passwords rather than one sooner.
            release_password_guess_reservations(request)

    # FreeIPA's own last-token guard never fires for the service account, so enforce it here.
    if protects_last_token_verb and enabled_token_ids == {form.cleaned_data["token"]}:
        return json_error(f"Sorry, you cannot {protects_last_token_verb} your last active token.", status=400)
    return enabled_token_ids


def _rotate_session(request: HttpRequest, *, end_others: bool) -> None:
    """Give this browser a new session key after a token change, so a copied cookie stops working.

    A token that stops counting for login (deleted, disabled) may be removed because a session was
    stolen: then the user's other sessions end too and only this browser stays signed in.
    """
    request.session.cycle_key()
    if end_others:
        invalidate_sessions_for_freeipa_username(get_username(request), keep_session_key=request.session.session_key)


def _turn_two_factor_on(
    request: HttpRequest,
    form: forms.Form,
    *,
    enable: Callable[[], str],
    disable: Callable[[], object],
    failure_message: Callable[[exceptions.FreeIPAError], str],
) -> JsonResponse | None:
    """Enable a token while none is, and keep it only if its code then logs in.

    Without this, someone who no longer has that authenticator would be locked out at the next
    login. FreeIPA is asked because Astra does not hold the token's key. `enable` returns the host
    that took the write.
    """
    username = get_username(request)
    enabled = False
    try:
        host = enable()
        enabled = True
        # The password was just checked alone, so a refusal here is about the code.
        failed = _reauthenticate(request, form, rejection=("otp", OTP_WRONG_CODE_MESSAGE), first_host=host)
    except Exception as error:
        if not enabled and isinstance(error, exceptions.BadRequest) and "no modifications" in str(error).lower():
            # Enabled by someone else since the check, so not ours to switch off.
            return json_error("This token is already on. Reload the page to see its current state.", status=409)
        logger.exception("Failed to enable OTP token username=%s", username, extra=exception_log_fields(error))
        failed = json_error(
            failure_message(error) if isinstance(error, exceptions.FreeIPAError) else "Cannot enable the token.",
            status=502,
        )
        if not enabled and _surely_not_written(error):
            return failed
    if failed is None:
        return None

    try:
        disable()
    except Exception as error:
        # Even "no modifications" proves nothing: a replica may not have the enable yet.
        logger.exception(
            "Unconfirmed OTP token may stay enabled username=%s", username, extra=exception_log_fields(error)
        )
        send_account_security_notice(username=username, change="An OTP token on your account was enabled.")
        return json_error(
            "The code could not be confirmed and the token could not be switched off again, so it may now "
            "be on. Your next login would need its code: if you cannot get one, ask an administrator before "
            "you log out.",
            status=502,
        )
    return failed


def _otp_locked_token_write(
    request: HttpRequest,
    *,
    protects_last_token_verb: str | None,
    write: Callable[[ClientMeta, str], object],
    failure_message: Callable[[exceptions.FreeIPAError], str],
    undo: Callable[[ClientMeta, str], object] | None = None,
) -> JsonResponse | None:
    """Run a password-confirmed token write; return the error response if it was not made.

    `undo` reverses a `write` that enables a token, for when the user turns out not to have it.

    One token change per user runs at a time, so the last-token check and the write it guards
    cannot interleave. A second one is refused rather than queued: each waiter would hold an app
    thread for as long as FreeIPA takes to answer the first.
    """
    form = _otp_token_action_form(request, OTPTokenActionForm)
    if isinstance(form, JsonResponse):
        return form

    with advisory_xact_lock(f"otp_token:{get_username(request)}", wait=False) as locked:
        if not locked:
            return json_error("Another change to your tokens is in progress. Please try again.", status=409)
        enabled_token_ids = _check_otp_token_action(
            request, form, protects_last_token_verb=protects_last_token_verb, enables_token=undo is not None
        )
        if isinstance(enabled_token_ids, JsonResponse):
            return enabled_token_ids

        def run(step: Callable[[ClientMeta, str], object]) -> str:
            """Make the write and return the host that took it."""

            def on_client(client: ClientMeta) -> str:
                step(client, form.cleaned_data["token"])
                return client.current_host

            return with_freeipa_service_client_retry(FreeIPAUser.get_client, on_client)

        if undo is not None and not enabled_token_ids:
            return _turn_two_factor_on(
                request, form, enable=lambda: run(write), disable=lambda: run(undo), failure_message=failure_message
            )
        try:
            run(write)
        except exceptions.FreeIPAError as error:
            return json_error(failure_message(error), status=502)
    return None


def _otp_toggle(request: HttpRequest, *, disable: bool) -> JsonResponse:
    verb = "disable" if disable else "enable"
    error_response = _otp_locked_token_write(
        request,
        protects_last_token_verb=verb if disable else None,
        write=lambda client, token: client.otptoken_mod(a_ipatokenuniqueid=token, o_ipatokendisabled=disable),
        failure_message=lambda error: f"Cannot {verb} the token. {error}",
        undo=None if disable else lambda client, token: client.otptoken_mod(
            a_ipatokenuniqueid=token, o_ipatokendisabled=True
        ),
    )
    if error_response is not None:
        return error_response
    _rotate_session(request, end_others=disable)
    send_account_security_notice(
        username=get_username(request),
        change=f"An OTP token on your account was {'disabled' if disable else 'enabled'}.",
    )
    return JsonResponse({"ok": True})


@json_post_only
def settings_otp_enable_api(request: HttpRequest) -> JsonResponse:
    return _otp_toggle(request, disable=False)


@json_post_only
def settings_otp_disable_api(request: HttpRequest) -> JsonResponse:
    return _otp_toggle(request, disable=True)


@json_post_only
def settings_otp_delete_api(request: HttpRequest) -> JsonResponse:
    error_response = _otp_locked_token_write(
        request,
        protects_last_token_verb="delete",
        write=lambda client, token: client.otptoken_del(a_ipatokenuniqueid=token),
        failure_message=lambda _error: "Cannot delete the token.",
    )
    if error_response is not None:
        return error_response
    _rotate_session(request, end_others=True)
    send_account_security_notice(username=get_username(request), change="An OTP token on your account was deleted.")
    return JsonResponse({"ok": True})


@json_post_only
def settings_otp_rename_api(request: HttpRequest) -> JsonResponse:
    form = _otp_token_action_form(request, OTPTokenRenameForm)
    if isinstance(form, JsonResponse):
        return form
    if isinstance(checked := _check_otp_token_action(request, form), JsonResponse):
        return checked

    try:
        with_freeipa_service_client_retry(
            FreeIPAUser.get_client,
            lambda client: client.otptoken_mod(
                a_ipatokenuniqueid=form.cleaned_data["token"],
                o_description=normalize_str(form.cleaned_data.get("description")),
            ),
        )
    except exceptions.BadRequest as error:
        # Renaming to the current name is a no-op, not a failure.
        if "no modifications" not in str(error).lower():
            return json_error("Cannot rename the token.", status=502)
    except exceptions.FreeIPAError:
        return json_error("Cannot rename the token.", status=502)
    return JsonResponse({"ok": True})
