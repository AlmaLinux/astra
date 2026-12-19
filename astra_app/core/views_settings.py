import base64
import hashlib
import io
import logging
import os
import time
from base64 import b32encode
from functools import partial
from types import SimpleNamespace
from typing import Any, Final

import pyotp
import qrcode
import requests
from django import forms
from django.conf import settings
from django.contrib.auth.models import User
from django.core import signing
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import IntegrityError, transaction
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.utils.module_loading import import_string
from django.views.decorators.cache import cache_control
from django.views.decorators.http import require_GET
from python_freeipa import exceptions

from core import signals as astra_signals
from core.account_deletion import get_account_deletion_blockers
from core.account_security import send_account_security_notice, send_email_change_notice
from core.agreements import (
    AgreementForUser,
    get_agreement_for_user,
    has_enabled_agreements,
    list_agreements_for_user,
    render_agreement_markdown,
)
from core.auth_throttle import password_guess_rate_limit_error, record_password_failure
from core.avatar_storage import avatar_path_handler
from core.country_codes import country_code_status_from_user_data, is_valid_country_alpha2, normalize_country_alpha2
from core.email_context import token_email_context, user_email_context
from core.form_payloads import TEXT_INPUT_ATTRS, form_errors_response, form_field_payload, form_payload
from core.forms_selfservice import (
    AccountDeletionRequestForm,
    EmailsForm,
    KeysForm,
    MembershipTerminationForm,
    OTPAddForm,
    OTPConfirmForm,
    OTPTokenActionForm,
    OTPTokenRenameForm,
    PasswordChangeFreeIPAForm,
    PrivacySettingsForm,
    ProfileForm,
    ReauthForm,
    normalize_locale_tag,
)
from core.freeipa.agreement import FreeIPAFASAgreement
from core.freeipa.auth_backend import stamp_freeipa_session
from core.freeipa.circuit_breaker import freeipa_breaker
from core.freeipa.client import _build_freeipa_client, _get_freeipa_client, _with_freeipa_service_client_retry
from core.freeipa.user import DegradedFreeIPAUser, FreeIPAUser
from core.freeipa.utils import _first_attr_ci, _get_attr_ci
from core.images import InvalidImageError, normalized_png
from core.ipa_user_attrs import (
    _add_change,
    _add_change_list_setattr,
    _get_full_user,
    _split_lines,
    _split_list_field,
    _update_user_attrs,
    _value_to_csv,
    _value_to_text,
)
from core.ipa_utils import bool_from_ipa, bool_to_ipa
from core.logging_extras import current_exception_log_fields, exception_log_fields
from core.membership import get_valid_memberships, terminate_membership
from core.models import (
    AccountDeletionRequest,
    IPAUser,
    MembershipLog,
    MembershipTerminationFeedback,
    MembershipType,
)
from core.rate_limit import allow_request, allow_validation_mail_to, claim_once, request_client_ip
from core.settings_tabs import is_settings_tab
from core.signals import membership_self_terminated, send_on_commit
from core.templated_email import queue_templated_email
from core.tokens import make_settings_email_validation_token, read_settings_email_validation_token
from core.views_utils import (
    MSG_SERVICE_UNAVAILABLE,
    _normalize_str,
    country_code_required_message,
    get_username,
    json_error,
    json_get_only,
    json_post_only,
    settings_context,
    settings_url,
)

logger = logging.getLogger(__name__)


# Must be the same as KEY_LENGTH in ipaserver/plugins/otptoken.py.
# For maximum compatibility, must be a multiple of 5.
OTP_KEY_LENGTH: Final[int] = 35
# Session slot for the secret issued by the add step, which only the confirm step may enrol.
_OTP_PENDING_SESSION_KEY: Final[str] = "_otp_pending"
AVATAR_MAX_SIZE: Final[int] = 512


# (direct_updates, addattrs, setattrs, delattrs, old_country, new_country)
type ProfileChanges = tuple[dict[str, object], list[str], list[str], list[str], str, str]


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
        fu = _get_full_user(get_username(request))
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
) -> JsonResponse:
    """Save a settings tab's attribute changes, gated on a country code unless gate_user_data is None.

    `security_notice` is emailed to the owner when the save changed something.
    """
    if not (addattrs or setattrs or delattrs):
        return JsonResponse({"ok": True, "changed": False, "skipped_fields": []})
    if gate_user_data is not None and (blocked := _country_code_missing(gate_user_data)) is not None:
        return blocked
    try:
        skipped, applied = _update_user_attrs(username, addattrs=addattrs, setattrs=setattrs, delattrs=delattrs)
    except Exception as error:  # noqa: BLE001  _update_failed_response logs it and answers with an error
        return _update_failed_response(error, label=label, username=username)
    if applied and security_notice is not None:
        send_account_security_notice(username=username, change=security_notice)
    return JsonResponse({"ok": True, "changed": applied, "skipped_fields": _skipped_field_names(form, skipped)})


# ---------------------------------------------------------------------------
# Shared builders
# ---------------------------------------------------------------------------


def _send_email_validation_email(
    *,
    username: str,
    name: str,
    attr: str,
    email_to_validate: str,
) -> None:
    base_ctx = user_email_context(username=username)
    queue_templated_email(
        recipients=[email_to_validate],
        sender=settings.DEFAULT_FROM_EMAIL,
        template_name=settings.EMAIL_VALIDATION_EMAIL_TEMPLATE_NAME,
        context={
            **base_ctx,
            "name": name or base_ctx["full_name"],
            "attr": attr,
            "email_to_validate": email_to_validate,
            **token_email_context(
                url_name="settings-email-validate",
                url_key="validate_url",
                token=make_settings_email_validation_token({"u": username, "a": attr, "v": email_to_validate}),
                ttl_seconds=settings.EMAIL_VALIDATION_TOKEN_TTL_SECONDS,
            ),
        },
        priority="high",
    )


def _detect_avatar_provider(user: object, *, size: int = 140) -> tuple[str | None, str | None]:
    """Return (provider_path, avatar_url) for the first provider that yields a URL."""

    for provider_path in settings.AVATAR_PROVIDERS:
        try:
            provider_cls = import_string(provider_path)
        except ImportError:
            logger.warning("Avatar provider %s cannot be imported", provider_path, exc_info=True)
            continue

        get_url = getattr(provider_cls, "get_avatar_url", None)
        if not callable(get_url):
            continue

        try:
            url = str(get_url(user, size, size)).strip()
        except Exception:  # noqa: BLE001  logged; a failing provider falls through to the next one
            # A provider that fails (e.g. Libravatar DNS) falls through to the next one.
            logger.warning("Avatar provider %s failed", provider_path, exc_info=True)
            continue

        if url:
            return provider_path, url

    return None, None


def _avatar_manage_url_for_provider(provider_path: str | None) -> str | None:
    if not provider_path:
        return None

    if provider_path.endswith("LibRAvatarProvider"):
        return "https://www.libravatar.org/"
    if provider_path.endswith("GravatarAvatarProvider"):
        return "https://gravatar.com/"

    return None


def _avatar_provider_label(provider_path: str | None) -> str:
    if not provider_path:
        return "unknown"
    if provider_path.endswith("LocalS3AvatarProvider"):
        return "local"
    if provider_path.endswith("LibRAvatarProvider"):
        return "libravatar"
    if provider_path.endswith("GravatarAvatarProvider"):
        return "gravatar"
    if provider_path.endswith("DefaultAvatarProvider"):
        return "default"
    return provider_path.rsplit(".", 1)[-1]


def _invalidate_avatar_cache(user: object) -> None:
    try:
        from avatar.utils import invalidate_cache

        invalidate_cache(user)
    except Exception:  # noqa: BLE001  logged; must not block the avatar change
        # Cache keys depend on the django-avatar runtime; a failure must not block the avatar change.
        logger.warning("Avatar cache invalidation failed", exc_info=True)


def _country_attr() -> str:
    return str(settings.SELF_SERVICE_ADDRESS_COUNTRY_ATTR).strip()


def _profile_initial(data: dict[str, Any], *, country_attr: str) -> dict[str, object]:
    return {
        "givenname": _first_attr_ci(data, "givenname", "") or "",
        "sn": _first_attr_ci(data, "sn", "") or "",
        "country_code": _first_attr_ci(data, country_attr, "") or "",
        "fasPronoun": _value_to_csv(_get_attr_ci(data, "fasPronoun", "")),
        "fasLocale": normalize_locale_tag(_first_attr_ci(data, "fasLocale", "") or ""),
        "fasTimezone": _first_attr_ci(data, "fasTimezone", "") or "",
        "fasWebsiteUrl": _value_to_text(_get_attr_ci(data, "fasWebsiteUrl", "")),
        "fasRssUrl": _value_to_text(_get_attr_ci(data, "fasRssUrl", "")),
        "fasIRCNick": _value_to_text(_get_attr_ci(data, "fasIRCNick", "")),
        "fasGitHubUsername": _first_attr_ci(data, "fasGitHubUsername", "") or "",
        "fasGitLabUsername": _first_attr_ci(data, "fasGitLabUsername", "") or "",
    }


def _emails_initial(data: dict[str, Any]) -> dict[str, object]:
    return {
        "mail": _first_attr_ci(data, "mail", "") or "",
        "fasRHBZEmail": _first_attr_ci(data, "fasRHBZEmail", "") or "",
    }


def _keys_initial(data: dict[str, Any]) -> dict[str, object]:
    gpg = _get_attr_ci(data, "fasGPGKeyId", [])
    ssh = _get_attr_ci(data, "ipasshpubkey", [])
    if isinstance(gpg, str):
        gpg = [gpg]
    if isinstance(ssh, str):
        ssh = [ssh]
    return {
        "fasGPGKeyId": "\n".join(gpg or []),
        "ipasshpubkey": "\n".join(ssh or []),
    }


def _is_private(data: dict[str, Any]) -> bool:
    return bool_from_ipa(_get_attr_ci(data, "fasIsPrivate", "FALSE"), default=False)


def _form_invalid_values(form: forms.Form, *, max_value_length: int = 200) -> dict[str, str]:
    values: dict[str, str] = {}
    data = form.data
    for field_name in form.errors.keys():
        name = str(field_name)
        if name == "__all__":
            continue

        if hasattr(data, "getlist"):
            # QueryDict-backed forms can have repeated values for a key.
            raw_list = [str(v) for v in data.getlist(name)]
            raw_value = "\n".join(raw_list)
        else:
            raw_value = str(data.get(name, "") or "")

        normalized = _normalize_str(raw_value)
        if len(normalized) > max_value_length:
            normalized = f"{normalized[: max_value_length - 3]}..."
        values[name] = normalized
    return values


def _log_invalid_form(*, form_label: str, username: str, form: forms.Form) -> None:
    errors = dict(form.errors)
    if not errors:
        return

    logger.warning(
        "%s form validation failed username=%s fields=%s errors=%s invalid_values=%s",
        form_label,
        username,
        sorted(errors.keys()),
        errors,
        _form_invalid_values(form),
    )


def _build_country_only_profile_changes_from_invalid_form(
    *,
    profile_form: ProfileForm,
    profile_initial: dict[str, object],
    country_attr: str,
    country_attr_lower: str,
) -> ProfileChanges | None:
    """Return a country-only change set when only non-required fields are invalid.

    This lets users satisfy country-code requirements even when other profile
    attributes fail validation in the same POST.
    """

    if not profile_form.errors:
        return None

    if "__all__" in profile_form.errors:
        return None

    old_country = str(profile_initial.get("country_code") or "").strip().upper()
    new_country = normalize_country_alpha2(profile_form.data.get("country_code"))
    if not new_country or not is_valid_country_alpha2(new_country):
        return None
    if new_country == old_country:
        return None

    if _normalize_str(profile_form.data.get("givenname")) != _normalize_str(profile_initial.get("givenname")):
        return None
    if _normalize_str(profile_form.data.get("sn")) != _normalize_str(profile_initial.get("sn")):
        return None

    required_fields = {"givenname", "sn", "country_code"}
    for field_name in profile_form.errors.keys():
        if field_name in required_fields:
            return None

    direct_updates: dict[str, object] = {}
    setattrs: list[str] = []
    if country_attr_lower in {"c", "st", "l", "postalcode"}:
        direct_updates[f"o_{country_attr_lower}"] = new_country
    else:
        setattrs.append(f"{country_attr}={new_country}")

    return direct_updates, [], setattrs, [], old_country, new_country


def _build_profile_changes(
    *,
    profile_form: ProfileForm,
    profile_initial: dict[str, object],
    data: dict[str, object],
    username: str,
    country_attr: str,
    country_attr_lower: str,
) -> ProfileChanges:
    """Build FreeIPA update lists for the profile tab."""
    direct_updates: dict[str, object] = {}
    addattrs: list[str] = []
    setattrs: list[str] = []
    delattrs: list[str] = []

    old_country = str(profile_initial.get("country_code") or "").strip().upper()
    new_country = str(profile_form.cleaned_data.get("country_code") or "").strip().upper()

    _add_change(
        updates=direct_updates, delattrs=delattrs,
        attr="givenname",
        current_value=profile_initial.get("givenname"),
        new_value=profile_form.cleaned_data["givenname"],
    )
    _add_change(
        updates=direct_updates, delattrs=delattrs,
        attr="sn",
        current_value=profile_initial.get("sn"),
        new_value=profile_form.cleaned_data["sn"],
    )
    new_cn = f"{profile_form.cleaned_data['givenname']} {profile_form.cleaned_data['sn']}".strip() or username
    current_cn = _first_attr_ci(data, "cn", "")
    _add_change(
        updates=direct_updates, delattrs=delattrs,
        attr="cn", current_value=current_cn, new_value=new_cn,
    )

    _add_change_list_setattr(
        addattrs=addattrs, setattrs=setattrs, delattrs=delattrs,
        attr="fasPronoun",
        current_values=_get_attr_ci(data, "fasPronoun", []),
        new_values=_split_list_field(profile_form.cleaned_data["fasPronoun"]),
    )
    _add_change(
        setattrs=setattrs, delattrs=delattrs,
        attr="fasLocale",
        current_value=normalize_locale_tag(profile_initial.get("fasLocale")),
        new_value=normalize_locale_tag(profile_form.cleaned_data["fasLocale"]),
    )
    _add_change(
        setattrs=setattrs, delattrs=delattrs,
        attr="fasTimezone",
        current_value=profile_initial.get("fasTimezone"),
        new_value=profile_form.cleaned_data["fasTimezone"],
    )
    _add_change_list_setattr(
        addattrs=addattrs, setattrs=setattrs, delattrs=delattrs,
        attr="fasWebsiteUrl",
        current_values=_get_attr_ci(data, "fasWebsiteUrl", []),
        new_values=_split_list_field(profile_form.cleaned_data["fasWebsiteUrl"]),
    )
    _add_change_list_setattr(
        addattrs=addattrs, setattrs=setattrs, delattrs=delattrs,
        attr="fasRssUrl",
        current_values=_get_attr_ci(data, "fasRssUrl", []),
        new_values=_split_list_field(profile_form.cleaned_data["fasRssUrl"]),
    )
    _add_change_list_setattr(
        addattrs=addattrs, setattrs=setattrs, delattrs=delattrs,
        attr="fasIRCNick",
        current_values=_get_attr_ci(data, "fasIRCNick", []),
        new_values=_split_list_field(profile_form.cleaned_data["fasIRCNick"]),
    )
    _add_change(
        setattrs=setattrs, delattrs=delattrs,
        attr="fasGitHubUsername",
        current_value=profile_initial.get("fasGitHubUsername"),
        new_value=profile_form.cleaned_data["fasGitHubUsername"],
    )
    _add_change(
        setattrs=setattrs, delattrs=delattrs,
        attr="fasGitLabUsername",
        current_value=profile_initial.get("fasGitLabUsername"),
        new_value=profile_form.cleaned_data["fasGitLabUsername"],
    )
    if country_attr_lower in {"c", "st", "l", "postalcode"}:
        _add_change(
            updates=direct_updates, delattrs=delattrs,
            attr=country_attr_lower,
            current_value=profile_initial.get("country_code"),
            new_value=profile_form.cleaned_data["country_code"],
            transform=str.upper,
        )
    else:
        _add_change(
            setattrs=setattrs, delattrs=delattrs,
            attr=country_attr,
            current_value=profile_initial.get("country_code"),
            new_value=profile_form.cleaned_data["country_code"],
            transform=str.upper,
        )

    return direct_updates, addattrs, setattrs, delattrs, old_country, new_country


def _build_emails_changes(
    *,
    emails_form: EmailsForm,
    emails_initial: dict[str, object],
) -> tuple[dict[str, object], list[str], list[str], list[tuple[str, str]]]:
    """Build FreeIPA update lists for the emails tab.

    Returns (direct_updates, setattrs, delattrs, pending_validations).
    """
    direct_updates: dict[str, object] = {}
    setattrs: list[str] = []
    delattrs: list[str] = []
    pending_validations: list[tuple[str, str]] = []

    current_mail = _normalize_str(emails_initial.get("mail")).lower()
    new_mail = _normalize_str(emails_form.cleaned_data["mail"]).lower()
    current_rhbz = _normalize_str(emails_initial.get("fasRHBZEmail")).lower()
    new_rhbz = _normalize_str(emails_form.cleaned_data["fasRHBZEmail"]).lower()

    if current_mail != new_mail and new_mail:
        if current_rhbz == new_mail and current_rhbz:
            direct_updates["o_mail"] = new_mail
        else:
            pending_validations.append(("mail", new_mail))

    if current_rhbz != new_rhbz:
        if new_rhbz:
            if current_mail == new_rhbz and current_mail:
                _add_change(
                    setattrs=setattrs, delattrs=delattrs,
                    attr="fasRHBZEmail",
                    current_value=current_rhbz, new_value=new_rhbz,
                )
            else:
                pending_validations.append(("fasRHBZEmail", new_rhbz))
        else:
            _add_change(
                setattrs=setattrs, delattrs=delattrs,
                attr="fasRHBZEmail",
                current_value=current_rhbz, new_value=new_rhbz,
            )

    return direct_updates, setattrs, delattrs, pending_validations


def _build_keys_changes(
    *,
    keys_form: KeysForm,
    data: dict[str, object],
) -> tuple[list[str], list[str], list[str]]:
    """Build FreeIPA update lists for the keys tab.

    Returns (addattrs, setattrs, delattrs).
    """
    addattrs: list[str] = []
    setattrs: list[str] = []
    delattrs: list[str] = []

    _add_change_list_setattr(
        addattrs=addattrs, setattrs=setattrs, delattrs=delattrs,
        attr="fasGPGKeyId",
        current_values=_get_attr_ci(data, "fasGPGKeyId", []),
        new_values=_split_lines(keys_form.cleaned_data["fasGPGKeyId"]),
    )
    _add_change_list_setattr(
        addattrs=addattrs, setattrs=setattrs, delattrs=delattrs,
        attr="ipasshpubkey",
        current_values=_get_attr_ci(data, "ipasshpubkey", []),
        new_values=_split_lines(keys_form.cleaned_data["ipasshpubkey"]),
    )

    return addattrs, setattrs, delattrs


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
        endpoint=request.resolver_match.view_name if request.resolver_match is not None else request.path,
        message="Too many password attempts. Please try again later.",
    )
    return None if error is None else json_error(error[1], status=error[0])


def _reauthenticate(request: HttpRequest, form: forms.Form, *, password_field: str = "password") -> JsonResponse | None:
    """Re-check the session user's password (and current OTP, if the form has one) before a sensitive action.

    `form` must be valid. Returns the response to send when the check is throttled or fails, else None.
    """
    username = get_username(request)
    throttled = _password_recheck_throttle_error(request, username)
    if throttled is not None:
        return throttled
    # FreeIPA expects the current OTP appended to the password for OTP-enabled accounts.
    password = form.cleaned_data[password_field] + _normalize_str(form.cleaned_data.get("otp"))
    try:
        _get_freeipa_client(username, password)
    except (exceptions.InvalidSessionPassword, exceptions.Unauthorized) as error:
        logger.info("Reauthentication rejected username=%s error=%s", username, error)
        record_password_failure(request, username)
        form.add_error(password_field, "Unable to verify your current password.")
        return form_errors_response(form)
    except Exception:
        # An outage must not read as a wrong password: the user would retry and burn the guess budget.
        logger.exception("Reauthentication failed username=%s", username, extra=current_exception_log_fields())
        form.add_error(None, "Unable to verify your current password right now. Please try again later.")
        return form_errors_response(form, status=503)
    return None


def _active_account_deletion_request(username: str) -> AccountDeletionRequest | None:
    return (
        AccountDeletionRequest.objects.filter(username=username, status__in=AccountDeletionRequest.ACTIVE_STATUSES)
        .order_by("-created_at", "-pk")
        .first()
    )


def _otp_provisioning(*, username: str, secret: str, description: str) -> tuple[str, str]:
    """Return the otpauth:// URI for an authenticator app and its QR code as base64 PNG."""
    host = settings.FREEIPA_HOST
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


# ---------------------------------------------------------------------------
# Detail payload
# ---------------------------------------------------------------------------


_SETTINGS_ALLOWED_WIDGET_ATTRS: Final[frozenset[str]] = TEXT_INPUT_ATTRS | {
    "accept",
    "class",
    "list",
    "multiple",
    "readonly",
    "rows",
    "step",
}


def _load_settings_email_validation_state(request: HttpRequest, *, token_string: str) -> dict[str, str] | JsonResponse:
    """Check an email validation token for the viewer, or return the JSON error explaining why it can't be used."""
    username = get_username(request)
    if not token_string:
        return json_error("No token provided, please check your email validation link.", status=400)

    try:
        token = read_settings_email_validation_token(token_string)
    except signing.SignatureExpired:
        return json_error("This token is no longer valid, please request a new validation email.", status=400)
    except signing.BadSignature:
        return json_error("The token is invalid, please request a new validation email.", status=400)

    token_user = _normalize_str(token.get("u"))
    attr = _normalize_str(token.get("a"))
    value = _normalize_str(token.get("v")).lower()

    if token_user != username:
        return json_error("This token does not belong to you.", status=403)

    if attr not in {"mail", "fasRHBZEmail"}:
        return json_error("The token is invalid, please request a validation email.", status=400)

    # Fail early when FreeIPA can't take the change anyway.
    fu = _settings_user(request)
    if isinstance(fu, JsonResponse):
        return fu

    return {
        "username": username,
        "old_email": _normalize_str(fu.email).lower(),
        "token_string": token_string,
        "attr": attr,
        "value": value,
    }


def _serialize_settings_form(*, form: forms.Form) -> dict[str, object]:
    return form_payload(form, partial(form_field_payload, allowed_attrs=_SETTINGS_ALLOWED_WIDGET_ATTRS))


def _requested_settings_view(request: HttpRequest) -> tuple[str, str, str | None]:
    """Return the (tab, highlight, agreement cn) a settings GET asks for, falling back to safe defaults."""
    requested_tab = _normalize_str(request.GET.get("tab")) or "profile"
    if not is_settings_tab(requested_tab):
        requested_tab = "profile"
    highlight = _normalize_str(request.GET.get("highlight"))
    if highlight != "country_code":
        highlight = ""
    return requested_tab, highlight, _normalize_str(request.GET.get("agreement")) or None


def _build_settings_payload(request: HttpRequest, *, fu: FreeIPAUser) -> dict[str, object]:
    """The settings page data for the tab/highlight/agreement the request asks for; Http404 for an unknown agreement."""
    requested_tab, highlight, agreement_cn = _requested_settings_view(request)
    data = fu._user_data
    username = get_username(request)

    email_is_blacklisted = False
    current_email = str(_first_attr_ci(data, "mail", "") or "").strip()
    if current_email:
        try:
            from django_ses.models import BlacklistedEmail

            email_is_blacklisted = BlacklistedEmail.objects.filter(email__iexact=current_email).exists()
        except ImportError:
            pass

    try:
        raw_otp_tokens = FreeIPAUser.otp_tokens(username)
    except Exception:  # noqa: BLE001  logged; the other settings tabs stay usable
        # The rest of the settings stay usable; the security tab then lists no tokens.
        logger.warning("Settings: OTP token lookup failed username=%s", username, exc_info=True)
        raw_otp_tokens = []
    otp_tokens = sorted(
        (
            {
                "description": str(_first_attr_ci(token, "description", "") or "").strip(),
                "unique_id": str(_first_attr_ci(token, "ipatokenuniqueid", "") or "").strip(),
                "disabled": bool_from_ipa(token.get("ipatokendisabled")),
            }
            for token in raw_otp_tokens
        ),
        key=lambda token: token["description"].casefold(),
    )

    agreement: AgreementForUser | None = None
    agreements = []

    try:
        show_agreements_tab = has_enabled_agreements()
    except Exception:  # noqa: BLE001  logged; the page renders without the agreements tab
        logger.warning("Settings: agreements check failed username=%s", username, exc_info=True)
        show_agreements_tab = False

    if show_agreements_tab:
        user_groups = fu.groups_list
        try:
            agreements = list_agreements_for_user(
                username,
                user_groups=user_groups,
                include_disabled=False,
                applicable_only=False,
            )
            if agreement_cn:
                agreement_key = agreement_cn.lower()
                agreement = next((item for item in agreements if item.cn.lower() == agreement_key), None)
                if agreement is None:
                    raise Http404("Agreement not found")
        except Http404:
            raise
        except Exception:  # noqa: BLE001  logged; the page renders without the agreements tab
            logger.warning("Settings: agreements lookup failed username=%s", username, exc_info=True)
            show_agreements_tab = False
            agreements = []
            agreement = None

    tabs = settings_context(requested_tab, show_agreements_tab=show_agreements_tab)
    profile_form = ProfileForm(initial=_profile_initial(data, country_attr=_country_attr()))
    active_deletion_request = _active_account_deletion_request(username)
    _privacy_blocker_codes, privacy_warnings = get_account_deletion_blockers(username)
    avatar_provider_path, avatar_url = _detect_avatar_provider(request.user, size=96)

    payload: dict[str, object] = {
        "active_tab": tabs["active_tab"],
        "tabs": [tab.tab_id for tab in tabs["settings_tabs"]],
        "profile": {
            "form": _serialize_settings_form(form=profile_form),
            "avatar_url": avatar_url,
            "avatar_provider": _avatar_provider_label(avatar_provider_path),
            "avatar_is_local": bool(avatar_provider_path and avatar_provider_path.endswith("LocalS3AvatarProvider")),
            # A private user's identicon is forced by username, so a photo uploaded at the provider never shows.
            "avatar_manage_url": ""
            if _is_private(data)
            else _normalize_str(_avatar_manage_url_for_provider(avatar_provider_path)),
            "highlight": highlight,
            "chat_defaults": {
                "mattermost_server": settings.CHAT_NETWORKS["mattermost"]["default_server"],
                "mattermost_team": settings.CHAT_NETWORKS["mattermost"]["default_team"],
                "irc_server": settings.CHAT_NETWORKS["irc"]["default_server"],
                "matrix_server": settings.CHAT_NETWORKS["matrix"]["default_server"],
            },
            "locale_options": [value for value, _label in profile_form.fields["fasLocale"].choices if value],
            "timezone_options": [value for value, _label in profile_form.fields["fasTimezone"].choices if value],
        },
        "emails": {
            "form": _serialize_settings_form(form=EmailsForm(initial=_emails_initial(data))),
            "email_is_blacklisted": email_is_blacklisted,
        },
        "keys": {"form": _serialize_settings_form(form=KeysForm(initial=_keys_initial(data)))},
        "security": {
            "using_otp": bool(otp_tokens),
            "password": {"form": _serialize_settings_form(form=PasswordChangeFreeIPAForm(password_user=User(username=username)))},
            "otp_add": {"form": _serialize_settings_form(form=OTPAddForm(prefix="add"))},
            "otp_confirm": {"form": _serialize_settings_form(form=OTPConfirmForm(prefix="confirm"))},
            "otp_token_action": {"form": _serialize_settings_form(form=OTPTokenActionForm())},
            "otp_tokens": otp_tokens,
        },
        "privacy": {
            "form": _serialize_settings_form(form=PrivacySettingsForm(initial={"fasIsPrivate": _is_private(data)})),
            "account_deletion_form": None
            if active_deletion_request is not None
            else _serialize_settings_form(form=AccountDeletionRequestForm()),
            "active_deletion_request": None
            if active_deletion_request is None
            else {"status": active_deletion_request.status},
            "privacy_warnings": [str(warning) for warning in privacy_warnings],
        },
        "membership": {
            "active_memberships": [
                {
                    "membership_type_code": membership.membership_type.code,
                    "membership_type_name": membership.membership_type.name,
                    "created_at": membership.created_at.isoformat(),
                    "expires_at": membership.expires_at.isoformat(),
                    "termination_form": _serialize_settings_form(
                        form=MembershipTerminationForm(auto_id=f"id_membership_{membership.membership_type.code}_%s")
                    ),
                }
                for membership in get_valid_memberships(username=username)
            ],
            "history": [
                {
                    "membership_type_name": entry.membership_type.name,
                    "created_at": entry.created_at.isoformat(),
                    "action": entry.action,
                }
                for entry in MembershipLog.objects.filter(target_username=username)
                .select_related("membership_type")
                .order_by("-created_at", "-pk")[:25]
            ],
        },
    }
    if show_agreements_tab:
        payload["agreements"] = {
            "agreement": None
            if agreement is None
            else {
                "cn": agreement.cn,
                "description_html": render_agreement_markdown(agreement.description),
                "groups": list(agreement.groups),
                "signed": bool(agreement.signed),
            },
            "agreements": [
                {"cn": item.cn, "groups": list(item.groups), "signed": bool(item.signed)} for item in agreements
            ],
        }
    return payload


def _build_settings_route_config(request: HttpRequest) -> dict[str, object]:
    return {
        "profile_url": settings_url(tab="profile"),
        "emails_url": settings_url(tab="emails"),
        "keys_url": settings_url(tab="keys"),
        "security_url": settings_url(tab="security"),
        "privacy_url": settings_url(tab="privacy"),
        "membership_url": settings_url(tab="membership"),
        "agreements_url": settings_url(tab="agreements"),
        "user_profile_url": reverse("user-profile", kwargs={"username": get_username(request)}),
        "agreement_detail_url_template": settings_url(tab="agreements", agreement="__agreement_cn__"),
        "profile_submit_url": reverse("api-settings-profile"),
        "emails_submit_url": reverse("api-settings-emails"),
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


# ---------------------------------------------------------------------------
# Page shells and detail APIs
# ---------------------------------------------------------------------------


@require_GET
def settings_root(request: HttpRequest) -> HttpResponse:
    """Unified settings page shell; the Vue loads the `?tab=` it was opened with from settings_detail_api."""
    return render(
        request,
        "core/settings_shell.html",
        {
            "settings_api_url": reverse("api-settings-detail"),
            "settings_route_config": _build_settings_route_config(request),
        },
    )


@cache_control(private=True, no_cache=True)
@json_get_only
def settings_detail_api(request: HttpRequest) -> HttpResponse:
    fu = _settings_user(request)
    if isinstance(fu, JsonResponse):
        return fu
    try:
        return JsonResponse(_build_settings_payload(request, fu=fu))
    except Http404:
        return json_error("Agreement not found.", status=404)


@require_GET
def settings_email_validate(request: HttpRequest) -> HttpResponse:
    """Email validation page shell; the Vue checks the link's `?token=` with settings_email_validate_detail_api."""
    return render(
        request,
        "core/settings_email_validation.html",
        {
            "settings_email_validation_detail_url": reverse("api-settings-email-validate-detail"),
            "settings_email_validation_submit_url": reverse("api-settings-email-validate"),
            "settings_email_validation_username": get_username(request),
            "settings_email_validation_route_config": _build_settings_route_config(request),
        },
    )


@cache_control(private=True, no_cache=True)
@json_get_only
def settings_email_validate_detail_api(request: HttpRequest) -> JsonResponse:
    state = _load_settings_email_validation_state(request, token_string=_normalize_str(request.GET.get("token")))
    if isinstance(state, JsonResponse):
        return state
    return JsonResponse(
        {
            "email": state["value"],
            "email_type": "primary" if state["attr"] == "mail" else "bugzilla",
            "tabs": [tab.tab_id for tab in settings_context("emails")["settings_tabs"]],
        }
    )


# ---------------------------------------------------------------------------
# Mutation APIs
# ---------------------------------------------------------------------------


@json_post_only
def settings_profile_api(request: HttpRequest) -> JsonResponse:
    fu = _settings_user(request)
    if isinstance(fu, JsonResponse):
        return fu

    username = get_username(request)
    data = fu._user_data
    country_attr = _country_attr()
    country_attr_lower = country_attr.lower()
    profile_initial = _profile_initial(data, country_attr=country_attr)
    profile_form = ProfileForm(request.POST, request.FILES, initial=profile_initial)

    if profile_form.is_valid():
        changes = _build_profile_changes(
            profile_form=profile_form,
            profile_initial=profile_initial,
            data=data,
            username=username,
            country_attr=country_attr,
            country_attr_lower=country_attr_lower,
        )
    else:
        _log_invalid_form(form_label="Profile", username=username, form=profile_form)
        # Still save a new country when only optional fields are invalid: it is required to use the rest of the site.
        changes = _build_country_only_profile_changes_from_invalid_form(
            profile_form=profile_form,
            profile_initial=profile_initial,
            country_attr=country_attr,
            country_attr_lower=country_attr_lower,
        )
        if changes is None:
            return form_errors_response(profile_form)
        logger.info(
            "Profile country-only fallback applied username=%s invalid_fields=%s",
            username,
            sorted(profile_form.errors.keys()),
        )

    direct_updates, addattrs, setattrs, delattrs, old_country, new_country = changes
    if not (direct_updates or addattrs or setattrs or delattrs):
        return JsonResponse({"ok": True, "changed": False, "skipped_fields": []})

    # The submitted country satisfies the country requirement for the rest of this same request.
    blocked = _country_code_missing({**data, country_attr: [new_country]} if new_country else data)
    if blocked is not None:
        return blocked

    try:
        skipped, applied = _update_user_attrs(
            username,
            direct_updates=direct_updates,
            addattrs=addattrs,
            setattrs=setattrs,
            delattrs=delattrs,
        )
    except Exception as error:  # noqa: BLE001  _update_failed_response logs it and answers with an error
        return _update_failed_response(error, label="profile", username=username)

    if applied and new_country and old_country != new_country and country_attr not in skipped:
        transaction.on_commit(
            lambda: astra_signals.user_country_changed.send(
                sender=IPAUser,
                username=username,
                old_country=old_country,
                new_country=new_country,
                actor=username,
            )
        )

    if profile_form.errors:
        profile_form.add_error(
            None,
            "Country was saved, but some profile fields are still invalid. Please fix the highlighted fields.",
        )
        return form_errors_response(profile_form)

    return JsonResponse(
        {
            "ok": True,
            "changed": applied,
            "skipped_fields": _skipped_field_names(profile_form, skipped, country_attr=country_attr),
        }
    )


@json_post_only
def settings_emails_api(request: HttpRequest) -> JsonResponse:
    fu = _settings_user(request)
    if isinstance(fu, JsonResponse):
        return fu

    username = get_username(request)
    emails_form = EmailsForm(request.POST, initial=_emails_initial(fu._user_data))
    if not emails_form.is_valid():
        _log_invalid_form(form_label="Emails", username=username, form=emails_form)
        return form_errors_response(emails_form)

    direct_updates, setattrs, delattrs, pending_validations = _build_emails_changes(
        emails_form=emails_form,
        emails_initial=emails_form.initial,
    )
    if not (direct_updates or setattrs or delattrs or pending_validations):
        return JsonResponse({"ok": True, "changed": False, "skipped_fields": [], "validation_sent": False})

    blocked = _country_code_missing(fu._user_data)
    if blocked is not None:
        return blocked

    # Checked before anything is applied so a refused request changes nothing. Each address
    # costs a mail, so each draws on the user's budget and on the address's own.
    for _attr, address in pending_validations:
        if not (
            allow_request(
                scope="settings.email_validation",
                key_parts=[username],
                limit=settings.AUTH_RATE_LIMIT_VALIDATION_MAIL_LIMIT,
                window_seconds=settings.AUTH_RATE_LIMIT_VALIDATION_MAIL_WINDOW_SECONDS,
            )
            and allow_validation_mail_to(address)
        ):
            logger.warning("Email validation mail throttled username=%s", username)
            return json_error("Too many validation emails requested. Please try again later.", status=429)

    skipped: list[str] = []
    applied = False
    try:
        if direct_updates or setattrs or delattrs:
            skipped, applied = _update_user_attrs(
                username, direct_updates=direct_updates, setattrs=setattrs, delattrs=delattrs,
            )
        # New addresses only reach FreeIPA once their owner follows the emailed validation link.
        for attr, address in pending_validations:
            _send_email_validation_email(
                username=username, name=fu.full_name, attr=attr, email_to_validate=address,
            )
    except Exception as error:  # noqa: BLE001  _update_failed_response logs it and answers with an error
        return _update_failed_response(error, label="email settings", username=username)

    # Only addresses applied right here (already verified ones); the others are announced once validated.
    if applied:
        old_mail = _normalize_str(emails_form.initial.get("mail")).lower()
        old_rhbz = _normalize_str(emails_form.initial.get("fasRHBZEmail")).lower()
        if "o_mail" in direct_updates:
            send_email_change_notice(username=username, attr="mail", old=old_mail, new=direct_updates["o_mail"])
        if setattrs or delattrs:
            send_email_change_notice(
                username=username,
                attr="fasRHBZEmail",
                old=old_rhbz,
                new=_normalize_str(emails_form.cleaned_data["fasRHBZEmail"]).lower(),
            )

    return JsonResponse(
        {
            "ok": True,
            "changed": applied,
            "skipped_fields": _skipped_field_names(emails_form, skipped),
            "validation_sent": bool(pending_validations),
        }
    )


@json_post_only
def settings_keys_api(request: HttpRequest) -> JsonResponse:
    fu = _settings_user(request)
    if isinstance(fu, JsonResponse):
        return fu

    username = get_username(request)
    data = fu._user_data
    keys_form = KeysForm(request.POST, initial=_keys_initial(data))
    if not keys_form.is_valid():
        _log_invalid_form(form_label="Keys", username=username, form=keys_form)
        return form_errors_response(keys_form)

    addattrs, setattrs, delattrs = _build_keys_changes(keys_form=keys_form, data=data)
    return _apply_attr_changes(
        username=username,
        form=keys_form,
        label="keys",
        gate_user_data=data,
        addattrs=addattrs,
        setattrs=setattrs,
        delattrs=delattrs,
        security_notice="The SSH or GPG keys on your account were changed.",
    )


@json_post_only
def settings_privacy_api(request: HttpRequest) -> JsonResponse:
    fu = _settings_user(request)
    if isinstance(fu, JsonResponse):
        return fu

    current_private = _is_private(fu._user_data)
    privacy_form = PrivacySettingsForm(request.POST, initial={"fasIsPrivate": current_private})
    if not privacy_form.is_valid():
        return form_errors_response(privacy_form)

    new_private = privacy_form.cleaned_data["fasIsPrivate"]
    # Hiding personal details must stay possible even before the user has set a country.
    return _apply_attr_changes(
        username=get_username(request),
        form=privacy_form,
        label="privacy settings",
        gate_user_data=None,
        addattrs=[],
        setattrs=[f"fasIsPrivate={bool_to_ipa(new_private)}"] if new_private != current_private else [],
        delattrs=[],
    )


@json_post_only
def settings_password_api(request: HttpRequest) -> JsonResponse:
    fu = _settings_user(request)
    if isinstance(fu, JsonResponse):
        return fu

    username = get_username(request)
    password_form = PasswordChangeFreeIPAForm(
        request.POST, password_user=User(username=username, email=request.user.email)
    )
    if not password_form.is_valid():
        return form_errors_response(password_form)

    blocked = _country_code_missing(fu._user_data)
    if blocked is not None:
        return blocked

    throttled = _password_recheck_throttle_error(request, username)
    if throttled is not None:
        return throttled
    try:
        _build_freeipa_client().change_password(
            username,
            password_form.cleaned_data["new_password"],
            password_form.cleaned_data["current_password"],
            otp=_normalize_str(password_form.cleaned_data.get("otp")) or None,
        )
    except exceptions.PWChangePolicyError as error:
        logger.info("Password change rejected by policy username=%s error=%s", username, error)
        return json_error("Password change rejected by policy. Please choose a stronger password.", status=400)
    except exceptions.PWChangeInvalidPassword as error:
        # Most commonly: wrong/missing OTP for OTP-enabled accounts.
        logger.info("Password change rejected (invalid current password/OTP) username=%s error=%s", username, error)
        record_password_failure(request, username)
        return json_error("Incorrect current password or OTP.", status=400)
    except exceptions.PasswordExpired:
        return json_error("Password is expired; please change it below.", status=400)
    except (exceptions.InvalidSessionPassword, exceptions.Unauthorized) as error:
        # Treat auth failures as a normal user error, not a crash.
        logger.info("Password change rejected (bad credentials) username=%s error=%s", username, error)
        record_password_failure(request, username)
        return json_error("Incorrect current password or OTP.", status=400)
    except exceptions.FreeIPAError as error:
        logger.warning("Password change failed (FreeIPA error) username=%s error=%s", username, error)
        return json_error("Unable to change password due to a FreeIPA error.", status=502)
    except Exception:
        logger.exception(
            "Failed to change password username=%s",
            username,
            extra=current_exception_log_fields(),
        )
        return json_error("Failed to change password due to an internal error.", status=500)

    # The new password date ends every other session; this one keeps working under the new fingerprint.
    stamp_freeipa_session(request.session, username)
    send_account_security_notice(username=username, change="Your password was changed.")
    return JsonResponse({"ok": True})


@json_post_only
def settings_agreement_sign_api(request: HttpRequest) -> JsonResponse:
    fu = _settings_user(request)
    if isinstance(fu, JsonResponse):
        return fu

    cn = _normalize_str(request.POST.get("cn"))
    if not cn:
        return json_error("Agreement not found.", status=400)
    if not has_enabled_agreements():
        return json_error("Agreement not found.", status=404)

    username = get_username(request)
    already_signed = JsonResponse({"ok": True, "already_signed": True})
    shared_agreement = get_agreement_for_user(
        username,
        cn,
        user_groups=fu.groups_list,
    )
    if shared_agreement is not None and shared_agreement.signed:
        return already_signed

    agreement_obj = FreeIPAFASAgreement.get(cn)
    if not agreement_obj or not agreement_obj.enabled:
        return json_error("Agreement not found.", status=404)
    if username in agreement_obj.users:
        return already_signed

    try:
        agreement_obj.add_user(username)
    except Exception as error:
        # A failed add (e.g. racing a double submit) is only "already signed" if FreeIPA now lists the user.
        try:
            refreshed_agreement = FreeIPAFASAgreement.get(cn)
        except Exception:  # noqa: BLE001  the original failure is logged below
            refreshed_agreement = None
        if refreshed_agreement is not None and username in refreshed_agreement.users:
            return already_signed

        logger.exception(
            "Failed to sign agreement username=%s agreement=%s",
            username,
            cn,
            extra=exception_log_fields(error),
        )
        if settings.DEBUG:
            return json_error(f"Failed to sign agreement (debug): {error}", status=500)
        return json_error("Failed to sign agreement due to an internal error.", status=500)

    return JsonResponse({"ok": True, "already_signed": False})


@json_post_only
def settings_otp_add_api(request: HttpRequest) -> JsonResponse:
    """Reauthenticate and generate a new token secret; the token is only created once settings_otp_confirm_api verifies a code."""
    otp_add_form = OTPAddForm(request.POST, prefix="add")
    if not otp_add_form.is_valid():
        return form_errors_response(otp_add_form)

    if (reauth_error := _reauthenticate(request, otp_add_form)) is not None:
        return reauth_error

    description = _normalize_str(otp_add_form.cleaned_data.get("description"))
    secret = b32encode(os.urandom(OTP_KEY_LENGTH)).decode("ascii")
    # Held server-side so the confirm step can only enrol a secret issued after a successful re-authentication.
    request.session[_OTP_PENDING_SESSION_KEY] = {"secret": secret, "description": description, "issued_at": time.time()}
    otp_uri, otp_qr_png_b64 = _otp_provisioning(username=get_username(request), secret=secret, description=description)
    return JsonResponse({"ok": True, "otp_uri": otp_uri, "otp_qr_png_b64": otp_qr_png_b64})


def _otp_country_code_missing(request: HttpRequest) -> JsonResponse | None:
    fu = _get_full_user(get_username(request))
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

    # Single use: the secret is spent whether or not FreeIPA accepts the token.
    del request.session[_OTP_PENDING_SESSION_KEY]
    try:
        _with_freeipa_service_client_retry(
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
    owned_token_ids = {str(_first_attr_ci(token, "ipatokenuniqueid", "") or "").strip() for token in tokens}
    if form.cleaned_data["token"] not in owned_token_ids:
        return json_error("Token not found.", status=404)
    if isinstance(form, ReauthForm) and (reauth_error := _reauthenticate(request, form)) is not None:
        return reauth_error

    # FreeIPA's own last-token guard never fires for the service account, so enforce it here.
    if protects_last_token_verb:
        enabled_token_ids = {
            str(_first_attr_ci(token, "ipatokenuniqueid", "") or "").strip()
            for token in tokens
            if not bool_from_ipa(token.get("ipatokendisabled"))
        }
        if enabled_token_ids == {form.cleaned_data["token"]}:
            return json_error(f"Sorry, you cannot {protects_last_token_verb} your last active token.", status=400)
    return form


def _otp_toggle(request: HttpRequest, *, disable: bool) -> JsonResponse:
    form = _otp_token_action_form(request, OTPTokenActionForm, protects_last_token_verb="disable" if disable else None)
    if isinstance(form, JsonResponse):
        return form

    try:
        _with_freeipa_service_client_retry(
            FreeIPAUser.get_client,
            lambda client: client.otptoken_mod(a_ipatokenuniqueid=form.cleaned_data["token"], o_ipatokendisabled=disable),
        )
    except exceptions.FreeIPAError as error:
        return json_error(f"Cannot {'disable' if disable else 'enable'} the token. {error}", status=502)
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
    form = _otp_token_action_form(request, OTPTokenActionForm, protects_last_token_verb="delete")
    if isinstance(form, JsonResponse):
        return form

    try:
        _with_freeipa_service_client_retry(
            FreeIPAUser.get_client, lambda client: client.otptoken_del(a_ipatokenuniqueid=form.cleaned_data["token"])
        )
    except exceptions.FreeIPAError:
        return json_error("Cannot delete the token.", status=502)
    send_account_security_notice(username=get_username(request), change="An OTP token on your account was deleted.")
    return JsonResponse({"ok": True})


@json_post_only
def settings_otp_rename_api(request: HttpRequest) -> JsonResponse:
    form = _otp_token_action_form(request, OTPTokenRenameForm)
    if isinstance(form, JsonResponse):
        return form

    try:
        _with_freeipa_service_client_retry(
            FreeIPAUser.get_client,
            lambda client: client.otptoken_mod(
                a_ipatokenuniqueid=form.cleaned_data["token"],
                o_description=_normalize_str(form.cleaned_data.get("description")),
            ),
        )
    except exceptions.BadRequest as error:
        # Renaming to the current name is a no-op, not a failure.
        if "no modifications" not in str(error).lower():
            return json_error("Cannot rename the token.", status=502)
    except exceptions.FreeIPAError:
        return json_error("Cannot rename the token.", status=502)
    return JsonResponse({"ok": True})


@json_post_only
def settings_avatar_upload_api(request: HttpRequest) -> JsonResponse:
    upload = request.FILES.get("avatar")
    if not upload:
        return json_error("No avatar file provided.", status=400)

    # Decoding is the expensive part, so throttle every attempt, not only the successful ones.
    if not allow_request(
        scope="settings.avatar_upload",
        key_parts=[get_username(request)],
        limit=settings.AVATAR_UPLOAD_RATE_LIMIT_LIMIT,
        window_seconds=settings.AVATAR_UPLOAD_RATE_LIMIT_WINDOW_SECONDS,
    ):
        return json_error("Too many avatar uploads. Please try again later.", status=429)

    try:
        png_bytes = normalized_png(upload, max_edge=AVATAR_MAX_SIZE)
    except InvalidImageError as error:
        return json_error(str(error), status=400)

    key = avatar_path_handler(instance=SimpleNamespace(user=request.user), ext="png")

    # Ensure deterministic overwrite even with storages that would otherwise
    # auto-rename on collisions (e.g. FileSystemStorage).
    try:
        default_storage.delete(key)
    except Exception:  # noqa: BLE001  logged; the save below overwrites or reports the real storage problem
        logger.warning("Removing the previous avatar failed key=%s", key, exc_info=True)

    default_storage.save(key, ContentFile(png_bytes, name="avatar.png"))
    _invalidate_avatar_cache(request.user)
    return JsonResponse({"ok": True})


@json_post_only
def settings_avatar_delete_api(request: HttpRequest) -> JsonResponse:
    key = avatar_path_handler(instance=SimpleNamespace(user=request.user), ext="png")
    try:
        default_storage.delete(key)
    except Exception:
        logger.exception("Failed to delete avatar key=%s", key, extra=current_exception_log_fields())
        return json_error("Failed to delete avatar.", status=500)

    _invalidate_avatar_cache(request.user)
    return JsonResponse({"ok": True})


@json_post_only
def settings_membership_terminate_api(request: HttpRequest, membership_type_code: str) -> JsonResponse:
    username = get_username(request)
    if not _allow_destructive_action(
        request,
        scope="settings_membership_terminate",
        username=username,
        limit=5,
        window_seconds=3600,
    ):
        return json_error("Too many membership termination attempts. Please try again later.", status=429)

    membership_type = MembershipType.objects.filter(code=membership_type_code, enabled=True).first()
    active_membership = None
    if membership_type is not None:
        active_membership = next(
            (
                membership
                for membership in get_valid_memberships(username=username)
                if membership.membership_type.code == membership_type.code
            ),
            None,
        )
    if membership_type is None or active_membership is None:
        return json_error("That membership is no longer active.", status=404)

    form = MembershipTerminationForm(request.POST)
    if not form.is_valid():
        return form_errors_response(form)

    if (reauth_error := _reauthenticate(request, form, password_field="current_password")) is not None:
        return reauth_error

    try:
        with transaction.atomic():
            # Revoking never raises, so the except below only sees local persistence failures.
            log = terminate_membership(
                membership=active_membership,
                actor_username=username,
                reason_category=form.cleaned_data["reason_category"],
            )
            if log is None:
                return json_error("Failed to remove your membership from FreeIPA.", status=502)
            feedback = MembershipTerminationFeedback.objects.create(
                membership_log=log,
                reason_category=form.cleaned_data["reason_category"],
                reason_text=form.cleaned_data["reason_text"],
            )
            transaction.on_commit(
                lambda: membership_self_terminated.send(
                    sender=MembershipLog,
                    actor=username,
                    username=username,
                    membership_type=membership_type,
                    termination_feedback=feedback,
                )
            )
    except Exception:
        logger.critical(
            "Membership self-termination partial failure username=%s group_cn=%s: "
            "FreeIPA removal succeeded but local persistence failed; manual reconciliation required",
            username,
            membership_type.group_cn,
            exc_info=True,
        )
        return json_error(
            "We removed your membership in FreeIPA, but failed to finish recording the change locally. "
            "Please contact support so we can reconcile it.",
            status=500,
        )

    return JsonResponse({"ok": True})


@json_post_only
def settings_account_deletion_request_api(request: HttpRequest) -> JsonResponse:
    username = get_username(request)
    already_requested = JsonResponse({"ok": True, "created": False})
    if _active_account_deletion_request(username) is not None:
        return already_requested

    if not _allow_destructive_action(
        request,
        scope="settings_account_deletion_request",
        username=username,
        limit=3,
        window_seconds=3600,
    ):
        return json_error("Too many account deletion requests. Please try again later.", status=429)

    form = AccountDeletionRequestForm(request.POST)
    if not form.is_valid():
        return form_errors_response(form)

    if (reauth_error := _reauthenticate(request, form, password_field="current_password")) is not None:
        return reauth_error

    blocker_codes, _warnings = get_account_deletion_blockers(username)
    try:
        with transaction.atomic():
            # Lock out a concurrent submission that slipped past the check above.
            if (
                AccountDeletionRequest.objects.select_for_update()
                .filter(username=username, status__in=AccountDeletionRequest.ACTIVE_STATUSES)
                .exists()
            ):
                return already_requested
            created_request = AccountDeletionRequest.objects.create(
                username=username,
                status=AccountDeletionRequest.Status.pending_review,
                reason_category=form.cleaned_data["reason_category"],
                reason_text=form.cleaned_data["reason_text"],
                manual_review_required=bool(blocker_codes),
                blocker_codes=blocker_codes,
                fresh_auth_at=timezone.now(),
            )
            send_on_commit(
                astra_signals.account_deletion_requested,
                sender=AccountDeletionRequest,
                instance_kwarg="account_deletion_request",
                pk=created_request.pk,
                actor=username,
            )
    except IntegrityError:
        return already_requested

    return JsonResponse({"ok": True, "created": True})


@json_post_only
def settings_account_deletion_cancel_api(request: HttpRequest) -> JsonResponse:
    username = get_username(request)
    try:
        with transaction.atomic():
            active_request = (
                AccountDeletionRequest.objects.select_for_update()
                .filter(
                    username=username,
                    status__in=(
                        AccountDeletionRequest.Status.pending_review,
                        AccountDeletionRequest.Status.pending_privilege_check,
                    ),
                )
                .order_by("-created_at", "-pk")
                .first()
            )
            if active_request is None:
                return json_error("There is no pending account deletion request to cancel.", status=404)

            active_request.status = AccountDeletionRequest.Status.cancelled
            active_request.save(update_fields=["status", "reason_cleanup_due_at", "updated_at"])
            send_on_commit(
                astra_signals.account_deletion_cancelled,
                sender=AccountDeletionRequest,
                instance_kwarg="account_deletion_request",
                pk=active_request.pk,
                actor=username,
            )
    except IntegrityError:
        return json_error("Unable to cancel your account deletion request right now.", status=409)

    return JsonResponse({"ok": True})


@json_post_only
def settings_email_validate_api(request: HttpRequest) -> JsonResponse:
    state = _load_settings_email_validation_state(request, token_string=_normalize_str(request.POST.get("token")))
    if isinstance(state, JsonResponse):
        return state

    username = state["username"]
    attr = state["attr"]
    value = state["value"]

    token_digest = hashlib.sha256(state["token_string"].encode("utf-8")).hexdigest()
    token_claim_key = f"astra:settings:email-validation-token-used:{token_digest}"
    if not claim_once(token_claim_key, ttl_seconds=settings.EMAIL_VALIDATION_TOKEN_TTL_SECONDS):
        logger.warning(
            "Email validation rejected: token already used username=%s attr=%s",
            username,
            attr,
        )
        return json_error("This validation link is no longer valid. Please request a new validation email.", status=400)

    try:
        if attr == "mail":
            _update_user_attrs(username, direct_updates={"o_mail": value})
        else:
            _update_user_attrs(username, setattrs=[f"fasRHBZEmail={value}"])
    except requests.exceptions.ConnectionError:
        return json_error(MSG_SERVICE_UNAVAILABLE, status=503)
    except Exception as error:
        logger.exception(
            "Email validation apply failed username=%s attr=%s",
            username,
            attr,
            extra=exception_log_fields(error),
        )
        if settings.DEBUG:
            return json_error(f"Failed to validate email (debug): {error}", status=500)
        return json_error("Failed to validate email due to an internal error.", status=500)

    send_email_change_notice(username=username, attr=attr, old=state["old_email"], new=value)
    return JsonResponse({"ok": True})
