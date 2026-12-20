from typing import Any, override

from django import forms
from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.auth.password_validation import CommonPasswordValidator, validate_password
from django.core.validators import MinLengthValidator

from core.form_validators import clean_password_confirm
from core.freeipa.password_policy import password_min_length


class ProductionCommonPasswordValidator(CommonPasswordValidator):
    """Lets dev stacks use throwaway passwords like `password`.

    DEBUG is read per call rather than in settings.py so the test runner (which
    forces DEBUG=False) still exercises the production rule.
    """

    @override
    def validate(self, password: str, user: object = None) -> None:
        if settings.DEBUG:
            return
        super().validate(password, user)


def make_password_field(
    *,
    label: str,
    required: bool = True,
    min_length: int | None = None,
    max_length: int | None = None,
    help_text: str = "",
    autocomplete: str | None = None,
) -> forms.CharField:
    widget = forms.PasswordInput()
    if autocomplete:
        widget.attrs["autocomplete"] = autocomplete

    return forms.CharField(
        label=label,
        widget=widget,
        required=required,
        min_length=min_length,
        max_length=max_length,
        help_text=help_text,
    )


def make_password_confirmation_field(
    *,
    label: str,
    required: bool = True,
    min_length: int | None = None,
    max_length: int | None = None,
    help_text: str = "",
    autocomplete: str | None = None,
) -> forms.CharField:
    return make_password_field(
        label=label,
        required=required,
        min_length=min_length,
        max_length=max_length,
        help_text=help_text,
        autocomplete=autocomplete,
    )


def apply_freeipa_min_length(form: forms.Form, *field_names: str, username: str | None = None) -> None:
    """Make `field_names` enforce FreeIPA's minimum password length (also reflected in the widget).

    Rejecting a short password here means it never reaches FreeIPA, where a policy rejection
    comes too late for flows that have already changed the account's password.
    """
    min_length = password_min_length(username)
    if not min_length:
        return
    for name in field_names:
        field = form.fields[name]
        field.min_length = min_length
        field.validators.append(MinLengthValidator(min_length))
        field.widget.attrs["minlength"] = str(min_length)


def make_otp_field(
    *,
    label: str = "One-Time Password",
    required: bool = False,
    help_text: str = "",
    autocomplete: str | None = None,
) -> forms.CharField:
    widget = forms.TextInput()
    if autocomplete:
        widget.attrs["autocomplete"] = autocomplete

    return forms.CharField(
        label=label,
        required=required,
        help_text=help_text,
        widget=widget,
    )


class PasswordConfirmationMixin(forms.Form):
    password_field_name: str = "new_password"
    confirm_password_field_name: str = "confirm_new_password"
    password_mismatch_error_message: str = "Passwords must match"
    # False for accounts FreeIPA cannot look up yet (stage users): their per-user policy
    # lookup always fails, so the global policy is the one that will apply on activation.
    password_policy_is_per_user: bool = True

    def __init__(self, *args: Any, password_user: User | None = None, **kwargs: Any) -> None:
        """`password_user` is an unsaved `User` carrying the account's identity for the similarity validator.

        It has to be a model instance because that validator reads `_meta` to name the clashing field.
        Its username also selects the FreeIPA policy whose minimum length the fields enforce.
        """
        super().__init__(*args, **kwargs)
        self.password_user = password_user
        apply_freeipa_min_length(
            self,
            self.password_field_name,
            self.confirm_password_field_name,
            username=password_user.username if password_user and self.password_policy_is_per_user else None,
        )
    @override
    def clean(self) -> dict[str, object]:
        cleaned = super().clean()
        clean_password_confirm(
            cleaned,
            password_field=self.password_field_name,
            confirm_field=self.confirm_password_field_name,
            error_message=self.password_mismatch_error_message,
        )
        password = cleaned.get(self.password_field_name)
        if password:
            try:
                validate_password(password, user=self.password_user)
            except forms.ValidationError as error:
                self.add_error(self.password_field_name, error)
        return cleaned
