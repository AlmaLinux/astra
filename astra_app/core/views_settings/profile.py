import logging
from functools import partial
from typing import Any

from django import forms
from django.conf import settings
from django.db import transaction
from django.http import HttpRequest, JsonResponse
from python_freeipa import exceptions

from config.logging_context import Count
from core import signals as astra_signals
from core.account_security import send_email_change_notice
from core.country_codes import is_valid_country_alpha2, normalize_country_alpha2
from core.form_payloads import form_errors_response
from core.forms_selfservice import (
    EmailsForm,
    KeysForm,
    PrivacySettingsForm,
    ProfileForm,
    SocialsForm,
    normalize_locale_tag,
)
from core.freeipa.utils import first_attr_ci, get_attr_ci
from core.ipa_user_attrs import (
    _add_change,
    _add_change_list_setattr,
    _split_lines,
    _update_user_attrs,
    _value_to_csv,
    _value_to_text,
    split_list_field,
)
from core.ipa_utils import bool_from_ipa, bool_to_ipa
from core.logging_extras import charged_counts, log_security_event
from core.models import IPAUser
from core.rate_limit import allow_validation_mail_to, charge_counter
from core.text import normalize_str
from core.views_settings._helpers import (
    _apply_attr_changes,
    _country_code_missing,
    _freeipa_write_budget_error,
    _settings_user,
    _skipped_field_names,
    _update_failed_response,
)
from core.views_settings.email_validation import (
    _send_email_validation_email,
    forget_pending_email,
    remember_pending_email,
)
from core.views_utils import get_username, json_error, json_post_only

logger = logging.getLogger(__name__)


# (direct_updates, addattrs, setattrs, delattrs, old_country, new_country)
type ProfileChanges = tuple[dict[str, object], list[str], list[str], list[str], str, str]


def _country_attr() -> str:
    return str(settings.SELF_SERVICE_ADDRESS_COUNTRY_ATTR).strip()


def _profile_initial(data: dict[str, Any], *, country_attr: str) -> dict[str, object]:
    return {
        "givenname": first_attr_ci(data, "givenname", "") or "",
        "sn": first_attr_ci(data, "sn", "") or "",
        "country_code": first_attr_ci(data, country_attr, "") or "",
        "fasPronoun": _value_to_csv(get_attr_ci(data, "fasPronoun", "")),
        "fasLocale": normalize_locale_tag(first_attr_ci(data, "fasLocale", "") or ""),
        "fasTimezone": first_attr_ci(data, "fasTimezone", "") or "",
    }


def _socials_initial(data: dict[str, Any]) -> dict[str, object]:
    return {
        "fasWebsiteUrl": _value_to_text(get_attr_ci(data, "fasWebsiteUrl", "")),
        "fasRssUrl": _value_to_text(get_attr_ci(data, "fasRssUrl", "")),
        "fasIRCNick": _value_to_text(get_attr_ci(data, "fasIRCNick", "")),
        "fasGitHubUsername": first_attr_ci(data, "fasGitHubUsername", "") or "",
        "fasGitLabUsername": first_attr_ci(data, "fasGitLabUsername", "") or "",
    }


def _emails_initial(data: dict[str, Any]) -> dict[str, object]:
    return {
        "mail": first_attr_ci(data, "mail", "") or "",
        "fasRHBZEmail": first_attr_ci(data, "fasRHBZEmail", "") or "",
    }


def _keys_initial(data: dict[str, Any]) -> dict[str, object]:
    gpg = get_attr_ci(data, "fasGPGKeyId", [])
    ssh = get_attr_ci(data, "ipasshpubkey", [])
    if isinstance(gpg, str):
        gpg = [gpg]
    if isinstance(ssh, str):
        ssh = [ssh]
    return {
        "fasGPGKeyId": "\n".join(gpg or []),
        "ipasshpubkey": "\n".join(ssh or []),
    }


def _is_private(data: dict[str, Any]) -> bool:
    return bool_from_ipa(get_attr_ci(data, "fasIsPrivate", "FALSE"), default=False)


def _form_invalid_values(form: forms.Form, *, max_value_length: int = 200) -> dict[str, str]:
    values: dict[str, str] = {}
    data = form.data
    for field_name in form.errors.keys():
        name = str(field_name)
        # Key fields take pastes: no key text in the log, least of all a private one.
        if name == "__all__" or name in {"ipasshpubkey", "fasGPGKeyId"}:
            continue

        if hasattr(data, "getlist"):
            # QueryDict-backed forms can have repeated values for a key.
            raw_list = [str(v) for v in data.getlist(name)]
            raw_value = "\n".join(raw_list)
        else:
            raw_value = str(data.get(name, "") or "")

        normalized = normalize_str(raw_value)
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

    old_country = normalize_str(profile_initial.get("country_code")).upper()
    new_country = normalize_country_alpha2(profile_form.data.get("country_code"))
    if not new_country or not is_valid_country_alpha2(new_country):
        return None
    if new_country == old_country:
        return None

    if normalize_str(profile_form.data.get("givenname")) != normalize_str(profile_initial.get("givenname")):
        return None
    if normalize_str(profile_form.data.get("sn")) != normalize_str(profile_initial.get("sn")):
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

    old_country = normalize_str(profile_initial.get("country_code")).upper()
    new_country = normalize_str(profile_form.cleaned_data.get("country_code")).upper()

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
    current_cn = first_attr_ci(data, "cn", "")
    _add_change(
        updates=direct_updates, delattrs=delattrs,
        attr="cn", current_value=current_cn, new_value=new_cn,
    )

    _add_change_list_setattr(
        addattrs=addattrs, setattrs=setattrs, delattrs=delattrs,
        attr="fasPronoun",
        current_values=get_attr_ci(data, "fasPronoun", []),
        new_values=split_list_field(profile_form.cleaned_data["fasPronoun"]),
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


def _build_socials_changes(
    *,
    socials_form: SocialsForm,
    data: dict[str, object],
) -> tuple[list[str], list[str], list[str]]:
    """Build FreeIPA update lists for the socials tab.

    Returns (addattrs, setattrs, delattrs).
    """
    addattrs: list[str] = []
    setattrs: list[str] = []
    delattrs: list[str] = []

    for attr in ("fasWebsiteUrl", "fasRssUrl", "fasIRCNick"):
        _add_change_list_setattr(
            addattrs=addattrs, setattrs=setattrs, delattrs=delattrs,
            attr=attr,
            current_values=get_attr_ci(data, attr, []),
            new_values=split_list_field(socials_form.cleaned_data[attr]),
        )
    for attr in ("fasGitHubUsername", "fasGitLabUsername"):
        _add_change(
            setattrs=setattrs, delattrs=delattrs,
            attr=attr,
            current_value=socials_form.initial.get(attr),
            new_value=socials_form.cleaned_data[attr],
        )

    return addattrs, setattrs, delattrs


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

    current_mail = normalize_str(emails_initial.get("mail")).lower()
    new_mail = emails_form.cleaned_data["mail"].lower()
    current_rhbz = normalize_str(emails_initial.get("fasRHBZEmail")).lower()
    new_rhbz = emails_form.cleaned_data["fasRHBZEmail"].lower()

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
        current_values=get_attr_ci(data, "fasGPGKeyId", []),
        new_values=_split_lines(keys_form.cleaned_data["fasGPGKeyId"]),
    )
    _add_change_list_setattr(
        addattrs=addattrs, setattrs=setattrs, delattrs=delattrs,
        attr="ipasshpubkey",
        current_values=get_attr_ci(data, "ipasshpubkey", []),
        new_values=_split_lines(keys_form.cleaned_data["ipasshpubkey"]),
    )

    return addattrs, setattrs, delattrs


def _refused_keys_response(keys_form: KeysForm, error: exceptions.ValidationError) -> JsonResponse | None:
    """Say which key FreeIPA refused. It names only the attribute, so the keys being added are the suspects."""
    message = str(error)
    for field_name, ipa_name in (("ipasshpubkey", "sshpubkey"), ("fasGPGKeyId", "gpgkeyid")):
        if ipa_name not in message:
            continue
        stored = set(_split_lines(str(keys_form.initial[field_name])))
        suspects = [
            str(number)
            for number, key in enumerate(_split_lines(keys_form.cleaned_data[field_name]), start=1)
            if key not in stored
        ]
        if not suspects:
            return None
        which = f"key {suspects[0]}" if len(suspects) == 1 else f"one of keys {', '.join(suspects)}"
        keys_form.add_error(field_name, f"FreeIPA refused {which}.")
        refused_lines = {field_name: [int(number) - 1 for number in suspects]}
        return form_errors_response(keys_form, refused_lines=refused_lines)
    return None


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
    if (throttled := _freeipa_write_budget_error(username)) is not None:
        return throttled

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
    charged_for: dict[str, dict[str, Count]] = {}
    for attr, address in pending_validations:
        if not (
            charge_counter(
                group="auth",
                scope="settings.email_validation",
                key_parts=[username],
                limit=settings.AUTH_RATE_LIMIT_VALIDATION_MAIL_LIMIT,
                window_seconds=settings.AUTH_RATE_LIMIT_VALIDATION_MAIL_WINDOW_SECONDS,
                username=username,
            )
            and allow_validation_mail_to(address, group="auth", username=username)
        ):
            return json_error("Too many validation emails requested. Please try again later.", status=429)
        # The next address is charged to the same counters.
        charged_for[attr] = charged_counts()

    skipped: list[str] = []
    applied = False
    if (direct_updates or setattrs or delattrs) and (
        throttled := _freeipa_write_budget_error(username)
    ) is not None:
        return throttled
    try:
        if direct_updates or setattrs or delattrs:
            skipped, applied = _update_user_attrs(
                username, direct_updates=direct_updates, setattrs=setattrs, delattrs=delattrs,
            )
            if "o_mail" in direct_updates:
                forget_pending_email(request.session, "mail")
            if setattrs or delattrs:
                forget_pending_email(request.session, "fasRHBZEmail")
        # New addresses only reach FreeIPA once their owner follows the emailed validation link.
        for attr, address in pending_validations:
            _send_email_validation_email(
                username=username, name=fu.full_name, attr=attr, email_to_validate=address,
            )
            log_security_event(
                logger,
                logging.INFO,
                "Email validation requested",
                event="astra.security.auth.email_validation.requested",
                attr=attr,
                new=address,
                **charged_for[attr],
                username=username,
            )
            remember_pending_email(request.session, username=username, attr=attr, address=address)
    except Exception as error:  # noqa: BLE001  _update_failed_response logs it and answers with an error
        return _update_failed_response(error, label="email settings", username=username)

    # Only addresses applied right here (already verified ones); the others are announced once validated.
    if applied:
        old_mail = normalize_str(emails_form.initial.get("mail")).lower()
        old_rhbz = normalize_str(emails_form.initial.get("fasRHBZEmail")).lower()
        if "o_mail" in direct_updates:
            send_email_change_notice(username=username, attr="mail", old=old_mail, new=direct_updates["o_mail"])
        if setattrs or delattrs:
            send_email_change_notice(
                username=username,
                attr="fasRHBZEmail",
                old=old_rhbz,
                new=emails_form.cleaned_data["fasRHBZEmail"].lower(),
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
        return form_errors_response(keys_form, refused_lines=keys_form.refused_lines)

    addattrs, setattrs, delattrs = _build_keys_changes(keys_form=keys_form, data=data)
    return _apply_attr_changes(
        refused=partial(_refused_keys_response, keys_form),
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
def settings_socials_api(request: HttpRequest) -> JsonResponse:
    fu = _settings_user(request)
    if isinstance(fu, JsonResponse):
        return fu

    username = get_username(request)
    data = fu._user_data
    socials_form = SocialsForm(request.POST, initial=_socials_initial(data))
    if not socials_form.is_valid():
        _log_invalid_form(form_label="Socials", username=username, form=socials_form)
        return form_errors_response(socials_form)

    addattrs, setattrs, delattrs = _build_socials_changes(socials_form=socials_form, data=data)
    return _apply_attr_changes(
        username=username,
        form=socials_form,
        label="socials",
        gate_user_data=data,
        addattrs=addattrs,
        setattrs=setattrs,
        delattrs=delattrs,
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
