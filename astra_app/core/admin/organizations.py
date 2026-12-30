from typing import Any, override

from django import forms
from django.contrib import admin, messages
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.utils import timezone

from core.admin._helpers import _freeipa_user_data
from core.forms_organizations import clean_logo_upload, clean_representative_username
from core.membership import FreeIPARepresentativeSyncError, terminate_membership
from core.membership_request_workflow import grant_direct_membership, update_direct_membership_dates
from core.organization_claim import build_organization_claim_url
from core.organization_representative_transition import (
    apply_organization_representative_transition,
    notify_representative_change,
)
from core.text import normalize_str
from core.user_labels import user_choice_with_fallback
from core.views_utils import get_username

from ..models import (
    Membership,
    MembershipType,
    Organization,
)


class OrganizationMembershipInlineForm(forms.ModelForm):
    class Meta:
        model = Membership
        fields = ("membership_type", "expires_at")

    @override
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        # A tier change is an approval of another type (FreeIPA groups, dues), which a row edit can't do.
        if self.instance.pk is not None:
            self.fields["membership_type"].disabled = True

    def clean_membership_type(self) -> MembershipType:
        membership_type = self.cleaned_data["membership_type"]
        if not membership_type.category.is_organization:
            raise forms.ValidationError("This membership type cannot be assigned to organizations.")
        return membership_type


@admin.register(Organization)
class OrganizationAdmin(admin.ModelAdmin):
    class OrganizationAdminForm(forms.ModelForm):
        representative = forms.ChoiceField(
            required=False,
            widget=forms.Select(attrs={"class": "form-select", "size": 12}),
            help_text="Select the FreeIPA user who is the organization's representative.",
        )

        class Meta:
            model = Organization
            fields = "__all__"

        @override
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)

            # Set short labels for each contact group's Name/Email/Phone fields
            # and assign per-group email help text. The fieldset descriptions
            # already provide the full context, so this just keeps the form clean.
            _CONTACT_GROUPS = [
                ("business_contact", "All legal and financial notices from AlmaLinux OS Foundation to the member will be sent to this e-mail address unless the member directs otherwise"),
                ("pr_marketing_contact", "This person will be contacted for press release and marketing benefit reasons"),
                ("technical_contact", "All technical notices from AlmaLinux OS Foundation to the member will be sent to this e-mail address unless the member directs otherwise"),
            ]
            for prefix, email_help in _CONTACT_GROUPS:
                self.fields[f"{prefix}_name"].label = "Name"
                self.fields[f"{prefix}_email"].label = "Email"
                self.fields[f"{prefix}_phone"].label = "Phone"
                self.fields[f"{prefix}_email"].help_text = email_help

            self.fields["name"].label = "Legal/Official name of the sponsor to be listed"
            self.fields["website_logo"].label = "High-quality logo that you would like used on the website"
            self.fields["website_logo"].help_text = "Please provide a white logo, or a link to all of your logo options"
            self.fields["website"].label = "URL we should link to"
            self.fields["website"].help_text = (
                "Please provide the exact URL that you would like the logo to link to - this can be a dedicated page or just your primary URL"
            )
            self.fields["logo"].label = "Logo upload for AlmaLinux Accounts"

            usernames, users_by_username = _freeipa_user_data()

            taken_representatives = set(
                Organization.objects.exclude(representative="")
                .exclude(pk=self.instance.pk)
                .values_list("representative", flat=True)
            )
            usernames = [u for u in usernames if u not in taken_representatives]

            current = self.initial.get("representative") or self.instance.representative

            if current and current not in usernames:
                usernames.append(current)

            merged = sorted(set(usernames), key=str.lower)
            self.fields["representative"].choices = [
                ("", "—"),
                *[
                    user_choice_with_fallback(u, users_by_username)
                    for u in merged
                ],
            ]

        def clean_representative(self) -> str:
            return clean_representative_username(self.cleaned_data.get("representative"), organization=self.instance)

        def clean_logo(self) -> object:
            return clean_logo_upload(self.cleaned_data["logo"])

        @override
        def clean(self) -> dict[str, Any]:
            cleaned_data = super().clean()

            if self.instance.pk is None:
                return cleaned_data

            current_representative = self.instance.representative
            new_representative = cleaned_data.get("representative", "")
            if current_representative == new_representative:
                return cleaned_data
            try:
                total_forms = int(str(self.data.get("memberships-TOTAL_FORMS") or "0"))
            except ValueError:
                return cleaned_data

            current_memberships = {
                str(membership.pk): membership
                for membership in Membership.objects.filter(target_organization=self.instance).select_related(
                    "membership_type"
                )
            }
            # Matches the inline's AdminSplitDateTime widget, which posts expires_at_0/expires_at_1.
            expires_at_field = forms.SplitDateTimeField(required=False)

            # Admin form clean does not get parsed inline formsets, so inspect
            # the submitted inline payload directly and only flag rows that can
            # change sponsorship-group membership.
            for index in range(total_forms):
                prefix = f"memberships-{index}-"
                membership_id = normalize_str(self.data.get(f"{prefix}id"))
                membership_type_id = normalize_str(self.data.get(f"{prefix}membership_type"))
                delete_requested = bool(self.data.get(f"{prefix}DELETE"))
                raw_expires_at = [
                    normalize_str(self.data.get(f"{prefix}expires_at_{part}")) for part in (0, 1)
                ]

                if membership_id:
                    current_membership = current_memberships.get(membership_id)
                    if current_membership is None:
                        continue

                    new_membership_type = current_membership.membership_type
                    if membership_type_id:
                        looked_up_type = MembershipType.objects.filter(pk=membership_type_id).first()
                        if looked_up_type is not None:
                            new_membership_type = looked_up_type

                    old_group_cn = current_membership.membership_type.group_cn
                    new_group_cn = new_membership_type.group_cn
                    if not old_group_cn and not new_group_cn:
                        continue

                    # Existing rows' type is disabled, so browsers don't post it.
                    type_changed = bool(membership_type_id) and membership_type_id != current_membership.membership_type_id
                    if delete_requested or type_changed:
                        raise forms.ValidationError(
                            "Change the representative and sponsorship memberships in separate saves."
                        )

                    try:
                        cleaned_expires_at = expires_at_field.clean(raw_expires_at)
                    except forms.ValidationError:
                        raise forms.ValidationError(
                            "Change the representative and sponsorship memberships in separate saves."
                        ) from None
                    if cleaned_expires_at != current_membership.expires_at:
                        raise forms.ValidationError(
                            "Change the representative and sponsorship memberships in separate saves."
                        )
                    continue

                if not membership_type_id:
                    continue

                membership_type = MembershipType.objects.filter(pk=membership_type_id).first()
                if membership_type is None:
                    continue
                if membership_type.group_cn:
                    raise forms.ValidationError(
                        "Change the representative and sponsorship memberships in separate saves."
                    )

            return cleaned_data

    form = OrganizationAdminForm

    fieldsets = (
        (
            "Business Contact",
            {
                "description": (
                    "All legal and financial notices from AlmaLinux OS Foundation to the member will be sent to this e-mail address unless the member directs otherwise"
                ),
                "fields": ("business_contact_name", "business_contact_email", "business_contact_phone"),
            },
        ),
        (
            "PR and/or Marketing Contact",
            {
                "description": "This person will be contacted for press release and marketing benefit reasons",
                "fields": ("pr_marketing_contact_name", "pr_marketing_contact_email", "pr_marketing_contact_phone"),
            },
        ),
        (
            "Technical Contact",
            {
                "description": (
                    "All technical notices from AlmaLinux OS Foundation to the member will be sent to this e-mail address unless the member directs otherwise"
                ),
                "fields": ("technical_contact_name", "technical_contact_email", "technical_contact_phone"),
            },
        ),
        (
            "Branding",
            {
                "fields": ("name", "website_logo", "website", "logo"),
            },
        ),
        (
            "Access",
            {
                "fields": ("id", "status", "representative"),
            },
        ),
    )

    class MembershipInline(admin.TabularInline):
        model = Membership
        form = OrganizationMembershipInlineForm
        fk_name = "target_organization"
        fields = ("membership_type", "expires_at", "created_at")
        readonly_fields = ("created_at",)
        extra = 0

    inlines = [MembershipInline]

    actions = ("generate_claim_url",)

    list_display = ("id", "name", "business_contact_email", "website")
    readonly_fields = ("id", "status")
    search_fields = (
        "name",
        "business_contact_email",
        "technical_contact_email",
        "pr_marketing_contact_email",
        "website",
    )
    ordering = ("name", "id")

    @override
    def changeform_view(self, request, object_id=None, form_url="", extra_context=None) -> HttpResponse:
        try:
            return super().changeform_view(request, object_id=object_id, form_url=form_url, extra_context=extra_context)
        except FreeIPARepresentativeSyncError:
            self.message_user(
                request,
                "Failed to update FreeIPA group membership for the representative.",
                level=messages.ERROR,
            )
            return HttpResponseRedirect(request.path)
        except IntegrityError:
            self.message_user(
                request,
                "That user is already the representative of another organization.",
                level=messages.ERROR,
            )
            return HttpResponseRedirect(request.path)
        except ValidationError as exc:
            # Raised by the logged membership paths in save_formset; the whole save was rolled back.
            for message in exc.messages:
                self.message_user(request, message, level=messages.ERROR)
            return HttpResponseRedirect(request.path)

    @override
    def save_formset(self, request, form, formset, change) -> None:
        # Rows go through the same logged paths as the Membership admin and the committee,
        # so every change reaches the membership log, the notes and FreeIPA.
        actor_username = get_username(request)
        formset.save(commit=False)
        for membership in formset.deleted_objects:
            if not terminate_membership(membership=membership, actor_username=actor_username):
                raise ValidationError(
                    f"Failed to remove the FreeIPA group access, so {membership.membership_type.name} was not terminated."
                )
        for membership, changed_fields in formset.changed_objects:
            if "expires_at" in changed_fields:
                update_direct_membership_dates(
                    actor_username=actor_username,
                    membership=membership,
                    starts_at=membership.created_at,
                    expires_at=membership.expires_at,
                )
        for membership in formset.new_objects:
            grant_direct_membership(
                actor_username=actor_username,
                membership_type=membership.membership_type,
                starts_at=timezone.now(),
                expires_at=membership.expires_at,
                target_organization=form.instance,
            )

    @override
    def save_model(self, request, obj, form, change) -> None:
        if not change or obj.pk is None or "representative" not in form.changed_data:
            super().save_model(request, obj, form, change)
            if not change and obj.representative != get_username(request):
                notify_representative_change(
                    organization=obj, old_representative="", new_representative=obj.representative
                )
            return

        form._pending_representative_transition = {
            "organization_id": obj.pk,
            "new_representative": form.cleaned_data["representative"],
        }

        update_fields = [field_name for field_name in form.changed_data if field_name != "representative"]
        if update_fields:
            obj.save(update_fields=update_fields)

    @override
    def save_related(self, request, form, formsets: list[Any] | tuple[Any, ...], change) -> None:
        super().save_related(request, form, formsets, change)

        # save_model only sets this attribute for existing-organization representative edits.
        if not hasattr(form, "_pending_representative_transition"):
            return

        transition_payload = form._pending_representative_transition

        def persist_changes(locked_organization: Organization) -> None:
            locked_organization.save(update_fields=["representative"])

        apply_organization_representative_transition(
            organization_id=transition_payload["organization_id"],
            new_representative=transition_payload["new_representative"],
            caller_label="organization_admin",
            actor_username=get_username(request),
            persist_changes=persist_changes,
        )

    @admin.action(description="Generate claim URL")
    def generate_claim_url(self, request: HttpRequest, queryset) -> None:
        unclaimed_orgs = list(queryset.filter(representative="").order_by("name", "id"))
        claimed_count = queryset.count() - len(unclaimed_orgs)

        if claimed_count:
            self.message_user(
                request,
                f"Skipped {claimed_count} organization(s) because they are already claimed.",
                level=messages.WARNING,
            )

        if not unclaimed_orgs:
            self.message_user(request, "No unclaimed organizations selected.", level=messages.WARNING)
            return

        for organization in unclaimed_orgs:
            claim_url = build_organization_claim_url(organization=organization)
            self.message_user(request, f"{organization.name}: {claim_url}", level=messages.INFO)
