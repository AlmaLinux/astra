import logging
from collections.abc import Callable

import requests
from django import forms
from django.conf import settings
from django.http import HttpRequest, JsonResponse
from django.urls import reverse
from python_freeipa import exceptions

from core.account_security import send_account_security_notice
from core.auth_throttle import endpoint_name, password_guess_rate_limit_error, record_password_failure
from core.country_codes import country_code_status_from_user_data
from core.form_payloads import form_errors_response
from core.freeipa.circuit_breaker import freeipa_breaker
from core.freeipa.client import get_freeipa_client
from core.freeipa.user import DegradedFreeIPAUser, FreeIPAUser
from core.ipa_user_attrs import _update_user_attrs
from core.logging_extras import exception_log_fields, log_security_event
from core.models import AccountDeletionRequest
from core.rate_limit import allow_request, request_client_ip
from core.text import normalize_str
from core.views_utils import (
    MSG_SERVICE_UNAVAILABLE,
    country_code_required_message,
    get_username,
    json_error,
    settings_url,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# JSON API plumbing
# ---------------------------------------------------------------------------


def _country_code_missing(user_data: dict | None) -> JsonResponse | None:
    """Settings changes are blocked until the user has a valid country code (a compliance requirement)."""
    if country_code_status_from_user_data(user_data).is_valid:
        return None
    return json_error(country_code_required_message("change settings"), status=400)


def _settings_user(request: HttpRequest) -> FreeIPAUser | JsonResponse:
    """Load the viewer's full FreeIPA record for a change, or the error explaining why changes can't be made now."""
    if isinstance(request.user, DegradedFreeIPAUser) or freeipa_breaker.is_open():
        return json_error(MSG_SERVICE_UNAVAILABLE, status=503)
    try:
        fu = FreeIPAUser.get(get_username(request), respect_privacy=False)
    except requests.exceptions.ConnectionError:
        return json_error(MSG_SERVICE_UNAVAILABLE, status=503)
    if not fu:
        return json_error("Unable to load your FreeIPA profile.", status=503)
    return fu


def _update_failed_response(error: Exception, *, label: str, username: str) -> JsonResponse:
    if isinstance(error, requests.exceptions.ConnectionError):
        return json_error(MSG_SERVICE_UNAVAILABLE, status=503)
    logger.exception("Failed to update %s username=%s", label, username, extra=exception_log_fields(error))
    if settings.DEBUG:
        return json_error(f"Failed to update {label} (debug): {error}", status=500)
    return json_error(f"Failed to update {label} due to an internal error.", status=500)


def _skipped_field_names(form: forms.Form, skipped_attrs: list[str], *, country_attr: str = "") -> list[str]:
    """Name the form fields behind the FreeIPA attributes the server refused, so the UI can label them."""
    field_names = {name.lower(): name for name in form.fields}
    return ["country_code" if attr == country_attr else field_names.get(attr.lower(), attr) for attr in skipped_attrs]


def _freeipa_write_budget_error(username: str) -> JsonResponse | None:
    """Charge one settings write to the user's budget; a 429 once spent.

    Every write is replicated to all FreeIPA servers, so a signed-in user looping on one
    could otherwise load the directory without limit.
    """
    if allow_request(
        scope="settings.freeipa_write",
        key_parts=[username],
        limit=settings.AUTH_RATE_LIMIT_SETTINGS_FREEIPA_WRITE_LIMIT,
        window_seconds=settings.AUTH_RATE_LIMIT_SETTINGS_FREEIPA_WRITE_WINDOW_SECONDS,
    ):
        return None
    logger.warning("Settings write throttled username=%s", username)
    return json_error("Too many changes. Please try again later.", status=429)


def _apply_attr_changes(
    *,
    username: str,
    form: forms.Form,
    label: str,
    gate_user_data: dict | None,
    addattrs: list[str],
    setattrs: list[str],
    delattrs: list[str],
    security_notice: str | None = None,
    refused: Callable[[exceptions.ValidationError], JsonResponse | None] | None = None,
) -> JsonResponse:
    """Save a settings tab's attribute changes, gated on a country code unless gate_user_data is None.

    `security_notice` is emailed to the owner when the save changed something. `refused` answers a
    value FreeIPA rejects with a message for the form, or None when it can't tell what was wrong.
    """
    if not (addattrs or setattrs or delattrs):
        return JsonResponse({"ok": True, "changed": False, "skipped_fields": []})
    if gate_user_data is not None and (blocked := _country_code_missing(gate_user_data)) is not None:
        return blocked
    if (throttled := _freeipa_write_budget_error(username)) is not None:
        return throttled
    try:
        skipped, applied = _update_user_attrs(username, addattrs=addattrs, setattrs=setattrs, delattrs=delattrs)
    except Exception as error:  # noqa: BLE001  _update_failed_response logs it and answers with an error
        if (
            refused is not None
            and isinstance(error, exceptions.ValidationError)
            and (response := refused(error)) is not None
        ):
            return response
        return _update_failed_response(error, label=label, username=username)
    if applied and security_notice is not None:
        send_account_security_notice(username=username, change=security_notice)
    return JsonResponse({"ok": True, "changed": applied, "skipped_fields": _skipped_field_names(form, skipped)})


def _allow_destructive_action(
    request: HttpRequest,
    *,
    scope: str,
    username: str,
    limit: int,
    window_seconds: int,
) -> bool:
    allowed = allow_request(
        scope=scope,
        key_parts=[username, request_client_ip(request)],
        limit=limit,
        window_seconds=window_seconds,
    )
    if not allowed:
        logger.warning("Rate limit denied scope=%s username=%s", scope, username)
    return allowed


def _password_recheck_throttle_error(request: HttpRequest, username: str) -> JsonResponse | None:
    """Charge the shared password-guess budget before re-checking the session user's password.

    Without it a stolen session could keep guessing the current password, or lock the owner out.
    """
    error = password_guess_rate_limit_error(
        request,
        uid=username,
        endpoint=endpoint_name(request),
        message="Too many password attempts. Please try again later.",
        signed_in=True,
    )
    return None if error is None else json_error(error[1], status=error[0])


def _reauthenticate(
    request: HttpRequest,
    form: forms.Form,
    *,
    password_field: str = "password",
    with_otp: bool = True,
    rejection: tuple[str, str] | None = None,
    first_host: str | None = None,
) -> JsonResponse | None:
    """Re-check the session user's password (and current OTP, if the form has one) before a sensitive action.

    `form` must be valid. Returns the response to send when the check is throttled or fails, else None.
    `with_otp=False` sends the password alone. `rejection` is the (field, message) a refusal by
    FreeIPA puts on the form, for a check where the password is already known to be right.
    `first_host` is the replica to ask first, for a check of something just written there.
    """
    username = get_username(request)
    throttled = _password_recheck_throttle_error(request, username)
    if throttled is not None:
        return throttled
    # FreeIPA expects the current OTP appended to the password for OTP-enabled accounts.
    password = form.cleaned_data[password_field]
    if with_otp:
        password += normalize_str(form.cleaned_data.get("otp"))
    try:
        get_freeipa_client(username, password, first_host=first_host)
    except (exceptions.InvalidSessionPassword, exceptions.Unauthorized) as error:
        record_password_failure(request, username)
        log_security_event(
            logger,
            logging.INFO,
            "Reauthentication rejected",
            event="astra.security.auth.reauthentication.rejected",
            endpoint=endpoint_name(request),
            username=username,
            error=error,
        )
        form.add_error(*(rejection or (password_field, "Unable to verify your current password.")))
        return form_errors_response(form)
    except Exception as error:  # noqa: BLE001  logged
        # An outage must not read as a wrong password: the user would retry and burn the guess budget.
        log_security_event(
            logger,
            logging.ERROR,
            "Reauthentication failed",
            event="astra.security.auth.reauthentication.failed",
            endpoint=endpoint_name(request),
            username=username,
            error=error,
            traceback=True,
        )
        form.add_error(None, "Unable to verify your current password right now. Please try again later.")
        return form_errors_response(form, status=503)
    log_security_event(
        logger,
        logging.INFO,
        "Reauthentication succeeded",
        event="astra.security.auth.reauthentication.succeeded",
        endpoint=endpoint_name(request),
        username=username,
    )
    return None


def _active_account_deletion_request(username: str) -> AccountDeletionRequest | None:
    return (
        AccountDeletionRequest.objects.filter(username=username, status__in=AccountDeletionRequest.ACTIVE_STATUSES)
        .order_by("-created_at", "-pk")
        .first()
    )


def _build_settings_route_config(request: HttpRequest) -> dict[str, object]:
    return {
        "profile_url": settings_url(tab="profile"),
        "emails_url": settings_url(tab="emails"),
        "socials_url": settings_url(tab="socials"),
        "keys_url": settings_url(tab="keys"),
        "security_url": settings_url(tab="security"),
        "privacy_url": settings_url(tab="privacy"),
        "membership_url": settings_url(tab="membership"),
        "agreements_url": settings_url(tab="agreements"),
        "user_profile_url": reverse("user-profile", kwargs={"username": get_username(request)}),
        "agreement_detail_url_template": settings_url(tab="agreements", agreement="__agreement_cn__"),
        "profile_submit_url": reverse("api-settings-profile"),
        "emails_submit_url": reverse("api-settings-emails"),
        "socials_submit_url": reverse("api-settings-socials"),
        "keys_submit_url": reverse("api-settings-keys"),
        "password_submit_url": reverse("api-settings-password"),
        "privacy_submit_url": reverse("api-settings-privacy"),
        "agreement_sign_url": reverse("api-settings-agreement-sign"),
        "otp_add_url": reverse("api-settings-otp-add"),
        "otp_confirm_url": reverse("api-settings-otp-confirm"),
        "otp_enable_url": reverse("api-settings-otp-enable"),
        "otp_disable_url": reverse("api-settings-otp-disable"),
        "otp_delete_url": reverse("api-settings-otp-delete"),
        "otp_rename_url": reverse("api-settings-otp-rename"),
        "avatar_upload_url": reverse("api-settings-avatar-upload"),
        "avatar_delete_url": reverse("api-settings-avatar-delete"),
        "account_deletion_submit_url": reverse("api-settings-account-deletion-request"),
        "account_deletion_cancel_url": reverse("api-settings-account-deletion-cancel"),
        "membership_terminate_url_template": reverse(
            "api-settings-membership-terminate",
            kwargs={"membership_type_code": "__membership_type_code__"},
        ),
    }
