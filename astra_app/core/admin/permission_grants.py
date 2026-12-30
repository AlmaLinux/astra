from typing import override

from django import forms
from django.contrib import admin
from django.http import HttpRequest, JsonResponse
from django.urls import path
from django.utils.html import format_html

from core.admin._helpers import _freeipa_group_names, _freeipa_user_data
from core.permissions import PERMISSION_DESCRIPTIONS
from core.text import normalize_str
from core.user_labels import user_choice, user_choice_with_fallback

from ..models import FreeIPAPermissionGrant

_UNKNOWN = "Unknown, grants nothing"


@admin.register(FreeIPAPermissionGrant)
class FreeIPAPermissionGrantAdmin(admin.ModelAdmin):
    class FreeIPAPermissionGrantAdminForm(forms.ModelForm):
        permission = forms.ChoiceField(widget=forms.RadioSelect)

        principal_type = forms.ChoiceField(
            label="Principal Type",
            choices=FreeIPAPermissionGrant.PrincipalType.choices,
            help_text="Grant to either a FreeIPA User or FreeIPA Group.",
        )

        principal_name = forms.ChoiceField(
            label="Principal Name",
            help_text="Select the FreeIPA principal (user or group) to grant this permission to.",
        )

        class Meta:
            model = FreeIPAPermissionGrant
            fields = "__all__"

        @override
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)

            choices = [
                (name, format_html("<code>{}</code> {}", name, description))
                for name, description in PERMISSION_DESCRIPTIONS.items()
            ]
            # An old grant of an unknown value stays selected, so the page shows what was stored.
            stored = self.instance.permission
            if stored and stored not in PERMISSION_DESCRIPTIONS:
                choices.append((stored, format_html('<code>{}</code> <strong class="text-danger">{}</strong>', stored, _UNKNOWN)))
            self.fields["permission"].choices = choices

            raw_selected_type = self.data.get("principal_type")
            selected_type = (
                str(raw_selected_type).strip()
                if raw_selected_type is not None
                else self.initial.get("principal_type") or self.instance.principal_type
            )
            if not selected_type:
                selected_type = FreeIPAPermissionGrant.PrincipalType.user

            current = self.initial.get("principal_name") or self.instance.principal_name

            if selected_type == FreeIPAPermissionGrant.PrincipalType.group:
                principal_names = _freeipa_group_names()
                if current and current not in principal_names:
                    principal_names = sorted(set([*principal_names, current]), key=str.lower)
                self.fields["principal_name"].choices = [("", "---------"), *[(n, n) for n in principal_names]]
                return

            usernames, users_by_username = _freeipa_user_data()
            if current and current not in users_by_username:
                usernames = sorted(set([*usernames, current]), key=str.lower)
            self.fields["principal_name"].choices = [
                ("", "---------"),
                *[
                    user_choice_with_fallback(u, users_by_username)
                    for u in usernames
                ],
            ]

    class Media:
        js = (
            "core/js/admin_permission_grants_principal_dropdown.js",
        )

    form = FreeIPAPermissionGrantAdminForm

    list_display = ("permission_display", "principal_type", "principal_name", "created_at")
    list_filter = ("principal_type",)
    search_fields = ("permission", "principal_name")
    ordering = ("permission", "principal_type", "principal_name")

    @admin.display(description="Permission", ordering="permission")
    def permission_display(self, obj: FreeIPAPermissionGrant) -> str:
        if obj.permission in PERMISSION_DESCRIPTIONS:
            return obj.permission
        return format_html('{} <span class="badge text-bg-danger">{}</span>', obj.permission, _UNKNOWN)

    @override
    def get_urls(self):
        urls = super().get_urls()

        custom = [
            path(
                "principals/",
                self.admin_site.admin_view(self.principals_view),
                name="core_freeipapermissiongrant_principals",
            ),
        ]

        return custom + urls

    def principals_view(self, request: HttpRequest) -> JsonResponse:
        raw = request.GET.get("principal_type")
        principal_type = normalize_str(raw)

        valid_types = {
            FreeIPAPermissionGrant.PrincipalType.user,
            FreeIPAPermissionGrant.PrincipalType.group,
        }
        if principal_type not in valid_types:
            principal_type = FreeIPAPermissionGrant.PrincipalType.user

        if principal_type == FreeIPAPermissionGrant.PrincipalType.group:
            names = _freeipa_group_names()
            principals = [{"id": n, "text": n} for n in names]
            return JsonResponse({"principal_type": principal_type, "principals": principals})

        usernames, users_by_username = _freeipa_user_data()
        principals = [
            {"id": u, "text": user_choice(u, user=users_by_username.get(u))[1]}
            for u in usernames
        ]
        return JsonResponse({"principal_type": principal_type, "principals": principals})
