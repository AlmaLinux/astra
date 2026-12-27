from typing import override

from django import forms
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import UploadedFile

from core.country_codes import get_country_choices, normalize_country_alpha2
from core.forms_base import StyledModelForm
from core.freeipa.user import FreeIPAUser
from core.freeipa.utils import normalize_freeipa_name
from core.images import InvalidImageError, normalized_png
from core.models import Organization


def clean_representative_username(value: object, *, organization: Organization) -> str:
    """An existing FreeIPA user who represents no other organization; empty leaves it unclaimed.

    Stored in FreeIPA's lowercase form, so it compares equal to the representative's session username.
    """
    username = normalize_freeipa_name(value)
    if not username:
        return ""

    if FreeIPAUser.get(username) is None:
        raise forms.ValidationError(f"Unknown user: {username}", code="unknown_representative")

    # Avoid leaking which org they represent; just state the rule.
    if Organization.objects.filter(representative=username).exclude(pk=organization.pk).exists():
        raise forms.ValidationError(
            "That user is already the representative of another organization.",
            code="representative_not_unique",
        )
    return username


def clean_logo_upload(value: object) -> object:
    """Re-encode a newly uploaded logo as a validated PNG; an unchanged or cleared logo passes through.

    The name is irrelevant: `organization_logo_upload_to` always stores organizations/logos/{pk}.png.
    """
    if not isinstance(value, UploadedFile):
        return value
    try:
        return ContentFile(normalized_png(value), name="logo.png")
    except InvalidImageError as error:
        raise forms.ValidationError(str(error), code="invalid_image") from error


class _CountryField(forms.ChoiceField):
    @override
    def to_python(self, value: object) -> str:
        # Normalized before the choice check, so "ca" is accepted as CA.
        return normalize_country_alpha2(super().to_python(value))


class OrganizationEditForm(StyledModelForm):
    country_code = _CountryField(
        label="Country",
        widget=forms.Select(attrs={"autocomplete": "country"}),
        error_messages={"invalid_choice": "Enter a valid 2-letter ISO country code."},
    )
    # Picked through the representative search; clean_representative() checks the user exists.
    representative = forms.CharField(required=False)

    class Meta:
        model = Organization
        fields = (
            "business_contact_name",
            "business_contact_email",
            "business_contact_phone",
            "pr_marketing_contact_name",
            "pr_marketing_contact_email",
            "pr_marketing_contact_phone",
            "technical_contact_name",
            "technical_contact_email",
            "technical_contact_phone",
            "name",
            "website_logo",
            "website",
            "street",
            "city",
            "state",
            "postal_code",
            "country_code",
            "billing_notes",
            "logo",
        )

        widgets = {
            "billing_notes": forms.Textarea(attrs={"rows": 3}),
        }

    @override
    def __init__(self, *args, **kwargs) -> None:
        self.can_select_representatives: bool = bool(kwargs.pop("can_select_representatives", False))
        super().__init__(*args, **kwargs)

        self.fields["business_contact_name"].required = True
        self.fields["business_contact_email"].required = True
        self.fields["pr_marketing_contact_name"].required = False
        self.fields["pr_marketing_contact_email"].required = False
        self.fields["technical_contact_name"].required = False
        self.fields["technical_contact_email"].required = False
        self.fields["name"].required = True
        self.fields["website_logo"].required = False
        self.fields["website"].required = True
        self.fields["street"].required = False
        self.fields["city"].required = False
        self.fields["state"].required = False
        self.fields["postal_code"].required = False
        choices = get_country_choices()
        stored = normalize_country_alpha2(self.instance.country_code)
        if stored:
            self.initial["country_code"] = stored
            if stored not in dict(choices):
                # Imports and the admin can hold codes the list lacks; editing another field must keep them.
                choices.append((stored, stored))
        self.fields["country_code"].choices = choices

        self.fields["website"].widget = forms.URLInput(attrs={"class": "form-control", "placeholder": "https://…"})
        self.fields["website_logo"].widget = forms.URLInput(attrs={"class": "form-control", "placeholder": "https://…"})
        self.fields["business_contact_email"].widget = forms.EmailInput(attrs={"class": "form-control"})
        self.fields["pr_marketing_contact_email"].widget = forms.EmailInput(attrs={"class": "form-control"})
        self.fields["technical_contact_email"].widget = forms.EmailInput(attrs={"class": "form-control"})
        self.fields["street"].widget = forms.TextInput(attrs={"class": "form-control", "autocomplete": "address-line1"})
        self.fields["city"].widget = forms.TextInput(attrs={"class": "form-control", "autocomplete": "address-level2"})
        self.fields["state"].widget = forms.TextInput(attrs={"class": "form-control", "autocomplete": "address-level1"})
        self.fields["postal_code"].widget = forms.TextInput(attrs={"class": "form-control", "autocomplete": "postal-code"})
        if not self.can_select_representatives or (self.instance.pk and self.is_bound and "representative" not in self.data):
            # Representative is defaulted to the creator; only membership admins can change. An edit
            # that doesn't post the key (a partial post) keeps it rather than clearing it.
            del self.fields["representative"]
        else:
            # Not a model field, so ModelForm doesn't take its initial value from the instance.
            self.initial.setdefault("representative", self.instance.representative)

    def clean_logo(self) -> object:
        return clean_logo_upload(self.cleaned_data["logo"])

    def clean_representative(self) -> str:
        if "representative" not in self.fields:
            return ""
        return clean_representative_username(self.cleaned_data.get("representative"), organization=self.instance)

