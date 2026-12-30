
from django import forms
from django.utils.safestring import mark_safe

from core.disposable_email import validate_permanent_email
from core.forms_base import StyledForm, validate_person_name
from core.forms_security import (
    PasswordConfirmationMixin,
    make_password_confirmation_field,
    make_password_field,
)
from core.models import (
    AccountDeletionRequest,
    FreeIPAPermissionGrant,
    MembershipLog,
    MembershipRequest,
    Organization,
)
from core.text import normalize_str

USERNAME_RE = r"^[a-z0-9](?:[a-z0-9-]{3,30})[a-z0-9]$"  # length 5..32, no leading/trailing '-'

# The naming convention of FreeIPA service accounts (e.g. bind-keycloak).
_SERVICE_ACCOUNT_PREFIX = "bind-"

# Names that read as official project or service accounts; self-registering them invites impersonation.
_RESERVED_USERNAMES = frozenset({
    "abuse",
    "admin",
    "administrator",
    "almalinux",
    "hostmaster",
    "infra",
    "infrastructure",
    "no-reply",
    "noreply",
    "postmaster",
    "security",
    "staff",
    "support",
    "sysadmin",
    "webmaster",
})


class _PermanentEmailMixin:
    """The rule an address must pass to hold a registration, at sign-up and when corrected."""

    cleaned_data: dict[str, object]

    def clean_email(self) -> str:
        email = normalize_str(self.cleaned_data.get("email")).lower()
        validate_permanent_email(email)
        return email


class RegistrationForm(_PermanentEmailMixin, StyledForm):
    username = forms.RegexField(
        regex=USERNAME_RE,
        label="Username",
        min_length=5,
        max_length=32,
        required=True,
        help_text=mark_safe(
            'Lowercase letters (a-z), digits (0-9), and hyphens only. 5-32 characters. Example: <code>alice-smith42</code>'
        ),
    )
    first_name = forms.CharField(label="First name", required=True, max_length=64)
    last_name = forms.CharField(label="Last name", required=True, max_length=64)
    email = forms.EmailField(label="Email address", required=True)

    over_16 = forms.BooleanField(
        label="I am over 16 years old",
        required=True,
        error_messages={"required": "You must be over 16 years old to create an account"},
    )

    invitation_token = forms.CharField(required=False, widget=forms.HiddenInput())

    def clean_username(self) -> str:
        username = normalize_str(self.cleaned_data.get("username"))
        if username != username.lower():
            raise forms.ValidationError("Mixed case is not allowed; use lowercase.")
        if username in _RESERVED_USERNAMES or username.startswith(_SERVICE_ACCOUNT_PREFIX):
            raise forms.ValidationError("This username is reserved.")
        # Memberships, grants and request history are keyed by username, so a name that
        # ever held any must not be re-registered. Deliberately generic: it must not reveal
        # that an account used to exist.
        if (
            AccountDeletionRequest.objects.filter(username=username, status=AccountDeletionRequest.Status.completed).exists()
            or MembershipLog.objects.filter(target_username=username).exists()
            or MembershipRequest.objects.filter(requested_username=username).exists()
            # An account removed in FreeIPA directly never went through `delete_account`, so what it
            # held (an organization, a user grant) must not pass to the next holder of the name.
            or Organization.objects.filter(representative=username).exists()
            or FreeIPAPermissionGrant.objects.filter(
                principal_type=FreeIPAPermissionGrant.PrincipalType.user, principal_name=username
            ).exists()
        ):
            raise forms.ValidationError("This username is not available.")
        return username

    def clean_first_name(self) -> str:
        return validate_person_name(self.cleaned_data.get("first_name"), field_label="First name")

    def clean_last_name(self) -> str:
        return validate_person_name(self.cleaned_data.get("last_name"), field_label="Last name")


class ResendRegistrationEmailForm(StyledForm):
    username = forms.CharField(widget=forms.HiddenInput, required=True)


class RegistrationAddressForm(_PermanentEmailMixin, StyledForm):
    email = forms.EmailField(label="Email address", required=True)


class PasswordSetForm(PasswordConfirmationMixin, StyledForm):
    password_field_name = "password"
    confirm_password_field_name = "password_confirm"
    password_policy_is_per_user = False

    password = make_password_field(
        label="Password",
        max_length=122,
        help_text="Choose a strong password.",
    )
    password_confirm = make_password_confirmation_field(
        label="Confirm password",
        max_length=122,
    )

