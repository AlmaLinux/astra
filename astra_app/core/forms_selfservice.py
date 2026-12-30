
import locale
import re
import zoneinfo
from collections.abc import Callable
from functools import lru_cache
from typing import Any, override
from urllib.parse import urlparse

import pyotp
from django import forms

from core.chatnicknames import normalize_chat_nicknames_text
from core.country_codes import get_country_choices, is_valid_country_alpha2, normalize_country_alpha2
from core.disposable_email import validate_permanent_email
from core.form_validators import validate_http_urls
from core.forms_base import StyledForm, validate_person_name
from core.forms_security import (
    PasswordConfirmationMixin,
    make_otp_field,
    make_password_confirmation_field,
    make_password_field,
)
from core.ipa_user_attrs import _split_lines, split_list_field
from core.models import PRIVACY_REASON_RETENTION_DAYS, AccountDeletionRequest, MembershipTerminationFeedback
from core.ssh_keys import is_ssh_public_key
from core.text import normalize_str

# GitHub username rules (close enough for validation UX)
_GITHUB_USERNAME_RE = re.compile(r"^(?!-)(?!.*--)[A-Za-z0-9-]{1,39}(?<!-)$")

# GitLab username rules are more permissive; keep basic constraints.
_GITLAB_USERNAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9_.-]{0,253}[A-Za-z0-9])?$")

_HEX_RE = re.compile(r"[0-9A-Fa-f]+")
_GPG_KEY_ID_LENGTHS = range(16, 41)


def _normalize_profile_handle(value: object, *, expected_host: str) -> str:
    """Normalize a profile input to a handle when a full URL is provided."""

    raw = normalize_str(value)
    if not raw:
        return ""

    candidate = raw.lstrip("@").strip()
    if _GITHUB_USERNAME_RE.match(candidate):
        return candidate

    parsed = urlparse(candidate if "://" in candidate else f"https://{candidate}")
    host = parsed.netloc.strip().lower()
    if host.startswith("www."):
        host = host[4:]
    if host != expected_host:
        return candidate

    path = parsed.path.strip("/")
    if not path:
        return candidate

    # Extract the first path segment from URLs like <host>/<handle>/...
    handle = path.split("/", 1)[0].lstrip("@").strip()
    return handle or candidate


def normalize_locale_tag(value: object) -> str:
    """Normalize locale values to a BCP47-style tag (e.g. en-US).

    FreeIPA deployments may store either POSIX-style values (en_US) or BCP47-ish
    tags (en-US). For UI consistency we present the BCP47-ish form, while still
    accepting underscore inputs.
    """

    v = normalize_str(value)
    if not v:
        return ""

    # Strip encoding/modifiers for concise tags.
    base = v.split(".", 1)[0].split("@", 1)[0].strip()
    if not base:
        return ""

    parts = [p for p in base.replace("_", "-").split("-") if p]
    if not parts:
        return ""

    # Basic BCP47-ish casing: language lower, region upper, script Title.
    normalized: list[str] = []
    for i, p in enumerate(parts):
        if i == 0:
            normalized.append(p.lower())
            continue
        if len(p) == 2 and p.isalpha():
            normalized.append(p.upper())
            continue
        if len(p) == 4 and p.isalpha():
            normalized.append(p.title())
            continue
        normalized.append(p)

    return "-".join(normalized)


class _LocaleChoiceField(forms.ChoiceField):
    """ChoiceField that accepts en_US and normalizes it to en-US."""

    @override
    def clean(self, value: object) -> str:
        normalized = normalize_locale_tag(value)
        if normalized:
            return super().clean(normalized)
        return super().clean(value)


def _get_timezones() -> set[str]:
    return zoneinfo.available_timezones()


@lru_cache(maxsize=1)
def get_timezone_options() -> list[str]:
    # Stable ordering for template rendering.
    return sorted(_get_timezones())


@lru_cache(maxsize=1)
def get_locale_options() -> list[str]:
    # Build a suggestion list from Python's locale alias registry.
    # Keep it permissive: this is for dropdown hints only; validation remains in clean_fasLocale.
    aliases = locale.locale_alias
    candidates: set[str] = set()

    def _add(raw: str):
        v = normalize_str(raw)
        if not v:
            return
        # Normalize common forms; strip encoding and modifiers for concise suggestions.
        v = locale.normalize(v)
        v = v.split(".", 1)[0]
        v = v.split("@", 1)[0]
        v = v.strip()
        if v and len(v) <= 64:
            candidates.add(normalize_locale_tag(v))

    for k, v in aliases.items():
        _add(k)
        _add(v)

    return sorted(candidates)


def _is_valid_locale_code(value: str) -> bool:
    # Use Python's locale alias registry. This is not the same as "installed locales",
    # but it is an official reference source and avoids hardcoding.
    v = normalize_str(value)

    # Normalize common inputs like en_US.UTF-8 -> en_US.utf8.
    # Accept BCP47-ish inputs like en-US by treating '-' as '_'.
    canonical = v.replace("-", "_")
    normalized = locale.normalize(canonical)

    # locale.locale_alias keys are lower-case.
    candidates = {
        v.lower(),
        canonical.lower(),
        normalized.lower(),
        normalized.split(".", 1)[0].lower(),
    }
    aliases = locale.locale_alias
    return any(c in aliases for c in candidates)


class FasProfileCleanMixin:
    """Validation for the freeipa-fas profile attributes, shared by self-service and the admin.

    Django only calls clean_<field> for fields the form declares, so each form picks up
    just the rules for its own fields.
    """

    cleaned_data: dict[str, Any]

    @classmethod
    def _validate_multivalued_maxlen(cls, value: str, *, field_label: str, maxlen: int) -> str:
        items = split_list_field(value)
        if any(len(item) > maxlen for item in items):
            raise forms.ValidationError(f"Invalid {field_label}: each value must be at most {maxlen} characters")
        return "\n".join(items)

    @classmethod
    def _validate_gpg_key_ids(cls, value: str) -> str:
        # Matches baseruserfas: Str("fasgpgkeyid*", minlength=16, maxlength=40)
        items = split_list_field(value)
        if not all(_HEX_RE.fullmatch(item) for item in items):
            raise forms.ValidationError("Use only 0-9 and A-F.")
        if any(len(item) not in _GPG_KEY_ID_LENGTHS for item in items):
            raise forms.ValidationError("Invalid GPG key IDs: each value must be 16 to 40 characters")
        return "\n".join(items)

    def clean_fasWebsiteUrl(self) -> str:
        return validate_http_urls(self.cleaned_data.get("fasWebsiteUrl", ""), field_label="Website URL")

    def clean_fasRssUrl(self) -> str:
        return validate_http_urls(self.cleaned_data.get("fasRssUrl", ""), field_label="RSS URL")

    def clean_fasIRCNick(self) -> str:
        # baseruserfas: Str("fasircnick*", maxlength=64)
        # Noggin-style: store chat identities as URL-ish strings (irc/matrix/mattermost).
        try:
            return normalize_chat_nicknames_text(self.cleaned_data.get("fasIRCNick", ""), max_item_len=64)
        except ValueError as exc:
            raise forms.ValidationError(str(exc)) from exc

    def clean_fasPronoun(self) -> str:
        # Matches baseruserfas: Str("faspronoun*", maxlength=64)
        return self._validate_multivalued_maxlen(self.cleaned_data.get("fasPronoun", ""), field_label="Pronouns", maxlen=64)

    def clean_fasLocale(self) -> str:
        # Matches baseruserfas: Str("faslocale?", maxlength=64)
        value = normalize_locale_tag(self.cleaned_data.get("fasLocale"))
        if len(value) > 64:
            raise forms.ValidationError("Locale must be at most 64 characters")
        if value and not _is_valid_locale_code(value):
            raise forms.ValidationError("Locale must be a valid locale short-code")
        return value

    def clean_fasTimezone(self) -> str:
        # Matches baseruserfas: Str("fastimezone?", maxlength=64)
        value = normalize_str(self.cleaned_data.get("fasTimezone"))
        if len(value) > 64:
            raise forms.ValidationError("Timezone must be at most 64 characters")
        if value and value not in _get_timezones():
            raise forms.ValidationError("Choose a timezone from the list, such as Europe/Madrid.")
        return value

    def clean_fasGitHubUsername(self) -> str:
        # Matches baseruserfas normalizer=lambda value: value.strip(), maxlength=255
        value = _normalize_profile_handle(self.cleaned_data.get("fasGitHubUsername"), expected_host="github.com")
        if value and not _GITHUB_USERNAME_RE.match(value):
            raise forms.ValidationError("GitHub username is not valid")
        return value

    def clean_fasGitLabUsername(self) -> str:
        # Matches baseruserfas normalizer=lambda value: value.strip(), maxlength=255
        value = _normalize_profile_handle(self.cleaned_data.get("fasGitLabUsername"), expected_host="gitlab.com")
        if value and not _GITLAB_USERNAME_RE.match(value):
            raise forms.ValidationError("GitLab username is not valid")
        return value

    def clean_fasRHBZEmail(self) -> str:
        # Matches freeipa-fas userfas.check_fasuser_attr and baseruserfas normalizer strip
        return normalize_str(self.cleaned_data.get("fasRHBZEmail")).lower()

    def clean_fasGPGKeyId(self) -> str:
        return self._validate_gpg_key_ids(self.cleaned_data.get("fasGPGKeyId", ""))


class ProfileForm(FasProfileCleanMixin, StyledForm):
    # Core identity fields
    givenname = forms.CharField(
        label="First name",
        required=True,
        widget=forms.TextInput(attrs={"autocomplete": "given-name"}),
    )
    sn = forms.CharField(
        label="Last name",
        required=True,
        widget=forms.TextInput(attrs={"autocomplete": "family-name"}),
    )
    country_code = forms.ChoiceField(
        label="Country of residence",
        required=True,
        choices=get_country_choices(),
        widget=forms.Select(attrs={"autocomplete": "country"}),
    )

    # Fedora freeipa-fas schema (attribute names are case-insensitive in LDAP)
    fasPronoun = forms.CharField(
        label="Pronouns",
        required=False,
        widget=forms.TextInput(
            attrs={
                "placeholder": "she / her / hers, they / them / theirs",
                "autocomplete": "off",
                "list": "pronoun-options",
                "autocapitalize": "off",
            }
        ),
        help_text="Comma-separated.",
    )
    fasLocale = _LocaleChoiceField(label="Locale", required=False, choices=())
    fasTimezone = forms.ChoiceField(label="Timezone", required=False, choices=())

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # Ensure the stored FreeIPA locale (which may be en_US or en-US) renders
        # against the BCP47-ish choices.
        if not self.is_bound:
            self.initial["fasLocale"] = normalize_locale_tag(self.initial.get("fasLocale"))

        def _current_value(name: str) -> str:
            if self.is_bound:
                # In practice FreeIPA may return values that aren't in Python's
                # locale alias registry (e.g. "en-US"). If the form is bound,
                # include the submitted value so ChoiceField validation doesn't
                # fail with "Select a valid choice" before our clean_* methods
                # can run.
                if name == "fasLocale":
                    return normalize_locale_tag(self.data.get(name))
                return normalize_str(self.data.get(name))
            if name == "fasLocale":
                return normalize_locale_tag(self.initial.get(name))
            return normalize_str(self.initial.get(name))

        def _choices(options: list[str], *, current: str) -> list[tuple[str, str]]:
            out: list[tuple[str, str]] = [("", "—")]
            if current and current not in options:
                out.append((current, current))
            out.extend([(v, v) for v in options])
            return out

        locale_current = _current_value("fasLocale")
        timezone_current = _current_value("fasTimezone")

        self.fields["fasLocale"].choices = _choices(get_locale_options(), current=locale_current)
        self.fields["fasTimezone"].choices = _choices(get_timezone_options(), current=timezone_current)

    # The lists offer the stored locale and timezone even when they are not ones we know, and
    # sending them back unchanged must not block saving the other fields.
    @override
    def clean_fasLocale(self) -> str:
        value = normalize_locale_tag(self.cleaned_data.get("fasLocale"))
        if value == normalize_locale_tag(self.initial.get("fasLocale")):
            return value
        return super().clean_fasLocale()

    @override
    def clean_fasTimezone(self) -> str:
        value = normalize_str(self.cleaned_data.get("fasTimezone"))
        if value == normalize_str(self.initial.get("fasTimezone")):
            return value
        return super().clean_fasTimezone()

    def clean_givenname(self):
        return validate_person_name(self.cleaned_data.get("givenname"), field_label="First name")

    def clean_sn(self):
        return validate_person_name(self.cleaned_data.get("sn"), field_label="Last name")

    def clean_country_code(self) -> str:
        value = normalize_country_alpha2(self.cleaned_data.get("country_code"))
        if not value:
            raise forms.ValidationError("Tell us which country you live in.")
        if not is_valid_country_alpha2(value):
            raise forms.ValidationError("Choose a country from the list.")
        return value


class SocialsForm(FasProfileCleanMixin, StyledForm):
    fasWebsiteUrl = forms.CharField(
        label="Website or blog URL",
        required=False,
        widget=forms.Textarea(attrs={"rows": 2}),
    )
    fasRssUrl = forms.CharField(
        label="RSS URL",
        required=False,
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    fasIRCNick = forms.CharField(
        label="Chat nicknames",
        required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=(
            "One per line (or comma-separated). "
            "Use URL-style values to specify protocol: "
            "mattermost://nick or mattermost://server/team/nick; "
            "irc://nick or irc://server/nick; "
            "matrix://nick or matrix://server/nick. "
            "(Tip: Matrix handles like @nick:server are accepted too.)"
        ),
    )

    fasGitHubUsername = forms.CharField(
        label="GitHub username",
        required=False,
        max_length=255,
        widget=forms.TextInput(attrs={"autocomplete": "username"}),
    )
    fasGitLabUsername = forms.CharField(
        label="GitLab username",
        required=False,
        max_length=255,
        widget=forms.TextInput(attrs={"autocomplete": "username"}),
    )


class EmailsForm(FasProfileCleanMixin, StyledForm):
    mail = forms.EmailField(label="E-mail address", required=True)
    fasRHBZEmail = forms.EmailField(label="Red Hat Bugzilla email", required=False, max_length=255)

    def _refuse_new_disposable(self, field: str, address: str) -> str:
        # An address the account already has stays usable, or its owner couldn't save the other field.
        if address and address != normalize_str(self.initial.get(field)).lower():
            validate_permanent_email(address)
        return address

    def clean_mail(self) -> str:
        return self._refuse_new_disposable("mail", normalize_str(self.cleaned_data.get("mail")).lower())

    @override
    def clean_fasRHBZEmail(self) -> str:
        return self._refuse_new_disposable("fasRHBZEmail", super().clean_fasRHBZEmail())


class PrivacySettingsForm(StyledForm):
    fasIsPrivate = forms.BooleanField(
        label="Hide profile details",
        required=False,
        help_text=(
            "Other signed-in members will not see your name, email or memberships. "
            "Your profile and groups stay visible."
        ),
    )


# No reason is preselected, or the answers would lean towards whichever came first.
_NO_REASON: tuple[str, str] = ("", "Choose a reason")
_REASON_READERS = "Only Astra administrators can read this."


class MembershipTerminationForm(StyledForm):
    reason_category = forms.ChoiceField(
        label="Why are you leaving?",
        choices=[_NO_REASON, *MembershipTerminationFeedback.ReasonCategory.choices],
    )
    reason_text = forms.CharField(
        label="Anything to add? (optional)",
        required=False,
        widget=forms.Textarea(attrs={"rows": 4}),
        help_text=f"{_REASON_READERS} We delete it after {PRIVACY_REASON_RETENTION_DAYS} days.",
    )
    current_password = make_password_field(
        label="Current password",
        help_text="Enter your current password to leave this membership.",
    )

    def clean_reason_text(self) -> str:
        return normalize_str(self.cleaned_data.get("reason_text"))


class AccountDeletionRequestForm(StyledForm):
    reason_category = forms.ChoiceField(
        label="Why are you requesting account deletion?",
        choices=[_NO_REASON, *AccountDeletionRequest.ReasonCategory.choices],
    )
    reason_text = forms.CharField(
        label="Optional details",
        required=False,
        widget=forms.Textarea(attrs={"rows": 4}),
        help_text=f"{_REASON_READERS} We delete it {PRIVACY_REASON_RETENTION_DAYS} days after the request is closed.",
    )
    acknowledge_retained_data = forms.BooleanField(
        label="I understand that some records may be retained for legal, security, election or audit reasons.",
        required=True,
    )
    current_password = make_password_field(
        label="Current password",
        help_text="Enter your current password to submit this request.",
    )

    def clean_reason_text(self) -> str:
        return normalize_str(self.cleaned_data.get("reason_text"))


class KeysForm(FasProfileCleanMixin, StyledForm):
    fasGPGKeyId = forms.CharField(
        label="GPG key IDs",
        required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="One per line.",
    )
    ipasshpubkey = forms.CharField(
        label="SSH public keys",
        required=False,
        widget=forms.Textarea(attrs={"rows": 6}),
        help_text="One per block/line.",
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        # Which lines of a field were refused, counted from 0, for the page to mark their rows.
        self.refused_lines: dict[str, list[int]] = {}

    def _note_refused_lines(self, name: str, value: str, is_refused: Callable[[str], bool]) -> None:
        if refused := [number for number, line in enumerate(_split_lines(value)) if is_refused(line)]:
            self.refused_lines[name] = refused

    @override
    def clean_fasGPGKeyId(self) -> str:
        self._note_refused_lines(
            "fasGPGKeyId",
            self.cleaned_data.get("fasGPGKeyId", ""),
            lambda line: any(
                not _HEX_RE.fullmatch(item) or len(item) not in _GPG_KEY_ID_LENGTHS for item in split_list_field(line)
            ),
        )
        return super().clean_fasGPGKeyId()

    def clean_ipasshpubkey(self) -> str:
        value = self.cleaned_data.get("ipasshpubkey", "")
        self._note_refused_lines("ipasshpubkey", value, lambda line: not is_ssh_public_key(line))
        if "ipasshpubkey" in self.refused_lines:
            # Only the first: what follows a wrapped or private key is one bad line after another.
            raise forms.ValidationError(
                f"Key {self.refused_lines['ipasshpubkey'][0] + 1} isn't an SSH public key. "
                "It should start with ssh-ed25519, ssh-rsa or ecdsa-."
            )
        return value


class ReauthForm(StyledForm):
    """Fields of an action that asks for the current password (and OTP) again; see `_reauthenticate`."""

    password = make_password_field(
        label="Enter your current password",
        help_text="Please reauthenticate so we know it is you.",
    )
    otp = make_otp_field(
        help_text="If your account already has OTP enabled, enter your current OTP.",
    )


class OTPAddForm(ReauthForm):
    description = forms.CharField(
        label="Token name",
        required=False,
        # The setup link must fit a QR code (2331 bytes), and one character can take 12 there.
        max_length=100,
        help_text="Optional: helps you identify this token.",
    )
    field_order = ["description"]


OTP_WRONG_CODE_MESSAGE = "That code is wrong or has expired. Enter the current one."


class OTPConfirmForm(StyledForm):
    code = forms.CharField(
        label="Verification code",
        required=True,
        help_text="Generate a code in your authenticator app and enter it here.",
    )

    def __init__(self, *args: Any, secret: str | None = None, **kwargs: Any) -> None:
        # The secret is the server-held one from the add step, never a client value.
        super().__init__(*args, **kwargs)
        self._secret = secret

    def clean_code(self) -> str:
        code = normalize_str(self.cleaned_data.get("code"))
        if self._secret is None or not pyotp.TOTP(self._secret).verify(code, valid_window=1):
            raise forms.ValidationError(OTP_WRONG_CODE_MESSAGE)
        return code


class OTPTokenActionForm(ReauthForm):
    token = forms.CharField(widget=forms.HiddenInput, required=True)


class OTPTokenRenameForm(StyledForm):
    token = forms.CharField(widget=forms.HiddenInput, required=True)
    description = forms.CharField(required=False)


class PasswordChangeFreeIPAForm(PasswordConfirmationMixin, StyledForm):
    current_password = make_password_field(label="Current password")
    otp = make_otp_field(
        help_text="If your account has OTP enabled, enter your current OTP.",
    )
    new_password = make_password_field(label="New password")
    confirm_new_password = make_password_confirmation_field(label="Confirm new password")
