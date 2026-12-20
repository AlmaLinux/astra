from typing import override

from django import forms
from django.contrib import admin
from django.http import HttpRequest, JsonResponse
from django.urls import path

from core.admin._helpers import _freeipa_group_names, _freeipa_user_data
from core.text import normalize_str
from core.user_labels import user_choice, user_choice_with_fallback

from ..models import FreeIPAPermissionGrant


@admin.register(FreeIPAPermissionGrant)
class FreeIPAPermissionGrantAdmin(admin.ModelAdmin):
    class FreeIPAPermissionGrantAdminForm(forms.ModelForm):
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

    list_display = ("permission", "principal_type", "principal_name", "created_at")
    list_filter = ("principal_type",)
    search_fields = ("permission", "principal_name")
    ordering = ("permission", "principal_type", "principal_name")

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
