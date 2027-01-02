import logging
from typing import override

from django import forms
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.models import User

from core.auth_throttle import (
    RATE_LIMITED_ERROR_CODE,
    charge_login_attempt,
    client_budget_error,
    freeipa_cost_budget_error,
    record_password_failure,
)
from core.forms_base import StyledForm, _StyledFormMixin
from core.forms_security import (
    PasswordConfirmationMixin,
    make_otp_field,
    make_password_confirmation_field,
    make_password_field,
)
from core.freeipa.auth_backend import INVALID_CREDENTIALS_MESSAGE
from core.freeipa.user import FreeIPAUser
from core.logging_extras import log_security_event
from core.text import normalize_str

logger = logging.getLogger(__name__)

_RATE_LIMITED_MESSAGE = "Too many login attempts. Please wait a few minutes and try again, or reset your password."


class FreeIPAAuthenticationForm(_StyledFormMixin, AuthenticationForm):
    """AuthenticationForm with a separate OTP field.

    Noggin-style behavior: if OTP is provided, append it to the password before
    calling Django's authenticate().
    """

    otp = make_otp_field()

    # Django's default text would tell an unknown identifier apart from a wrong password.
    error_messages = {**AuthenticationForm.error_messages, "invalid_login": INVALID_CREDENTIALS_MESSAGE}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._apply_css_classes()

    def clean(self):
        typed_username = self.cleaned_data.get("username")
        password = (self.cleaned_data.get("password") or "")
        if not typed_username or not password:
            return super().clean()

        # Before canonicalising: an email identifier costs a FreeIPA lookup.
        rate_limit_error = client_budget_error(
            self.request, endpoint="login", message=_RATE_LIMITED_MESSAGE, typed_name=typed_username
        )
        if rate_limit_error is not None:
            raise forms.ValidationError(rate_limit_error[1], code=RATE_LIMITED_ERROR_CODE)

        # Also before canonicalising, and whatever the username: a fresh one is a fresh login bucket.
        rate_limit_error = freeipa_cost_budget_error(
            self.request, endpoint="login", message=_RATE_LIMITED_MESSAGE, typed_name=typed_username
        )
        if rate_limit_error is not None:
            raise forms.ValidationError(rate_limit_error[1], code=RATE_LIMITED_ERROR_CODE)

        uid, rate_limit_error = charge_login_attempt(
            self.request, typed_username, endpoint="login", message=_RATE_LIMITED_MESSAGE
        )
        if rate_limit_error is not None:
            raise forms.ValidationError(rate_limit_error[1], code=RATE_LIMITED_ERROR_CODE)
        if uid is None:
            raise self.get_invalid_login_error()
        self.cleaned_data["username"] = uid

        otp = normalize_str(self.cleaned_data.get("otp"))
        if otp:
            # One request must cost exactly one FreeIPA password check, so decide up front whether
            # the OTP belongs on the password. A failed lookup is treated as "has tokens" (fail closed).
            try:
                has_tokens = bool(FreeIPAUser.otp_tokens(uid))
            except Exception as error:  # noqa: BLE001  logged; fails closed by assuming the account has tokens
                log_security_event(
                    logger,
                    logging.WARNING,
                    "Login: OTP token lookup failed",
                    event="astra.security.auth.otp_lookup_failed",
                    username=uid,
                    error=error,
                    traceback=True,
                )
                has_tokens = True
            if has_tokens:
                self.cleaned_data["password"] = f"{password}{otp}"

        try:
            return super().clean()
        except forms.ValidationError:
            # Set by the backend when FreeIPA refused the attempt as a failed guess (a wrong
            # password, or a locked, disabled or expired account, which it reports before it looks
            # at the password, so those cannot be told apart). An expired password or an outage
            # do not eat into the guess budgets.
            if getattr(self.request, "_freeipa_guess_failed", False):
                record_password_failure(self.request, uid)
            raise


class ExpiredPasswordChangeForm(PasswordConfirmationMixin, StyledForm):
    username = forms.CharField(label="Username", required=True)
    current_password = make_password_field(label="Current password")
    otp = make_otp_field()
    new_password = make_password_field(label="New password")
    confirm_new_password = make_password_confirmation_field(label="Confirm new password")

    @override
    def clean(self) -> dict[str, object]:
        # The account is only known once the user has typed its username.
        self.password_user = User(username=self.cleaned_data.get("username", ""))
        return super().clean()


class SyncTokenForm(StyledForm):
    """Noggin-style OTP token sync form.

    Used when a user's token has drifted and they can no longer log in.
    This posts to FreeIPA's /ipa/session/sync_token endpoint.
    """

    username = forms.CharField(label="Username", required=True)
    password = make_password_field(label="Password")
    first_code = forms.CharField(label="First OTP", required=True)
    second_code = forms.CharField(label="Second OTP", required=True)
    token = forms.CharField(label="Token ID", required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["first_code"].widget.attrs.setdefault("autocomplete", "off")
        self.fields["second_code"].widget.attrs.setdefault("autocomplete", "off")
        self.fields["token"].help_text = "Optional. Leave empty to sync the default token."


class PasswordResetRequestForm(StyledForm):
    username_or_email = forms.CharField(
        label="Username or email",
        required=True,
        max_length=255,
    )

    def clean_username_or_email(self) -> str:
        return normalize_str(self.cleaned_data.get("username_or_email"))


class PasswordResetSetForm(PasswordConfirmationMixin, StyledForm):
    password_field_name = "password"
    confirm_password_field_name = "password_confirm"

    password = make_password_field(
        label="New password",
        max_length=122,
    )
    password_confirm = make_password_confirmation_field(
        label="Confirm new password",
        max_length=122,
    )
    otp = make_otp_field(
        autocomplete="off",
    )

    def __init__(self, *args, require_otp: bool = False, **kwargs):
        super().__init__(*args, **kwargs)
        if require_otp:
            self.fields["otp"].required = True
            self.fields["otp"].help_text = "Required for accounts with two-factor authentication enabled."
        else:
            self.fields["otp"].help_text = "Only required if your account has two-factor authentication enabled."

