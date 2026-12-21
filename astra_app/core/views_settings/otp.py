import base64
import io
import logging
import os
import time
from base64 import b32encode
from contextlib import AbstractContextManager
from typing import Final

import pyotp
import qrcode
from django import forms
from django.conf import settings
from django.http import HttpRequest, JsonResponse
from python_freeipa import exceptions

from core.account_deletion import invalidate_sessions_for_freeipa_username
from core.account_security import send_account_security_notice
from core.form_payloads import form_errors_response
from core.forms_selfservice import (
    OTPAddForm,
    OTPConfirmForm,
    OTPTokenActionForm,
    OTPTokenRenameForm,
    ReauthForm,
)
from core.freeipa.client import with_freeipa_service_client_retry
from core.freeipa.hosts import parse_freeipa_hosts
from core.freeipa.user import FreeIPAUser
from core.freeipa.utils import first_attr_ci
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

    # Single use: the secret is spent whether or not FreeIPA accepts the token.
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


def _otp_token_action_form[F: forms.Form](
    request: HttpRequest, form_class: type[F], *, protects_last_token_verb: str | None = None
) -> F | JsonResponse:
    """Validate a token action; `protects_last_token_verb` ("delete"/"disable") refuses it for the last enabled token."""
    form = form_class(request.POST)
    if not form.is_valid():
        return form_errors_response(form)
    blocked = _otp_country_code_missing(request)
    if blocked is not None:
        return blocked

    # The actions run as the service account, which may change anyone's tokens.
    tokens = FreeIPAUser.otp_tokens(get_username(request))
    owned_token_ids = {normalize_str(first_attr_ci(token, "ipatokenuniqueid", "")) for token in tokens}
    if form.cleaned_data["token"] not in owned_token_ids:
        return json_error("Token not found.", status=404)
    if (throttled := _freeipa_write_budget_error(get_username(request))) is not None:
        return throttled
    if isinstance(form, ReauthForm) and (reauth_error := _reauthenticate(request, form)) is not None:
        return reauth_error

    # FreeIPA's own last-token guard never fires for the service account, so enforce it here.
    if protects_last_token_verb:
        enabled_token_ids = {
            normalize_str(first_attr_ci(token, "ipatokenuniqueid", ""))
            for token in tokens
            if not bool_from_ipa(token.get("ipatokendisabled"))
        }
        if enabled_token_ids == {form.cleaned_data["token"]}:
            return json_error(f"Sorry, you cannot {protects_last_token_verb} your last active token.", status=400)
    return form


def _rotate_session(request: HttpRequest, *, end_others: bool) -> None:
    """Give this browser a new session key after a token change, so a copied cookie stops working.

    A token that stops counting for login (deleted, disabled) may be removed because a session was
    stolen: then the user's other sessions end too and only this browser stays signed in.
    """
    request.session.cycle_key()
    if end_others:
        invalidate_sessions_for_freeipa_username(get_username(request), keep_session_key=request.session.session_key)


def _otp_last_token_lock(request: HttpRequest) -> AbstractContextManager[None]:
    """Serialise a user's token changes, so the last-token check and the write it guards cannot interleave."""
    return advisory_xact_lock(f"otp_token:{get_username(request)}")


def _otp_toggle(request: HttpRequest, *, disable: bool) -> JsonResponse:
    with _otp_last_token_lock(request):
        form = _otp_token_action_form(
            request, OTPTokenActionForm, protects_last_token_verb="disable" if disable else None
        )
        if isinstance(form, JsonResponse):
            return form

        try:
            with_freeipa_service_client_retry(
                FreeIPAUser.get_client,
                lambda client: client.otptoken_mod(
                    a_ipatokenuniqueid=form.cleaned_data["token"], o_ipatokendisabled=disable
                ),
            )
        except exceptions.FreeIPAError as error:
            return json_error(f"Cannot {'disable' if disable else 'enable'} the token. {error}", status=502)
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
    with _otp_last_token_lock(request):
        form = _otp_token_action_form(request, OTPTokenActionForm, protects_last_token_verb="delete")
        if isinstance(form, JsonResponse):
            return form

        try:
            with_freeipa_service_client_retry(
                FreeIPAUser.get_client,
                lambda client: client.otptoken_del(a_ipatokenuniqueid=form.cleaned_data["token"]),
            )
        except exceptions.FreeIPAError:
            return json_error("Cannot delete the token.", status=502)
    _rotate_session(request, end_others=True)
    send_account_security_notice(username=get_username(request), change="An OTP token on your account was deleted.")
    return JsonResponse({"ok": True})


@json_post_only
def settings_otp_rename_api(request: HttpRequest) -> JsonResponse:
    form = _otp_token_action_form(request, OTPTokenRenameForm)
    if isinstance(form, JsonResponse):
        return form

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
