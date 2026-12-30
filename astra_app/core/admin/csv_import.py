import io
import json
from typing import Any, override

from django import forms
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import InMemoryUploadedFile
from django.db import models
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.urls import path
from django.utils.html import format_html
from import_export.admin import ImportMixin
from import_export.formats import base_formats
from import_export.results import RowResult
from tablib import Dataset

from core.admin_import_preview_utils import apply_selected_row_numbers_initial, build_result_preview_transport
from core.cache_tools import state_cache
from core.csv_import_utils import (
    CSVColumnImportForm,
    SniffedCSV,
    decode_csv_bytes,
    get_result_attr,
)
from core.membership_csv_import import UNMATCHED_CACHE_KEY_PREFIX as MEMBERSHIP_UNMATCHED_CACHE_KEY_PREFIX
from core.membership_csv_import import (
    MembershipCSVConfirmImportForm,
    MembershipCSVImportForm,
    MembershipCSVImportResource,
)
from core.organization_csv_import import (
    COLUMN_FALLBACK_NORMS,
    ENRICHED_CACHE_KEY_PREFIX,
    OPTIONAL_CSV_COLUMNS,
    REQUIRED_CSV_COLUMNS,
    OrganizationCSVConfirmImportForm,
    OrganizationCSVImportForm,
    OrganizationCSVImportResource,
    iter_representative_selection_items,
)
from core.organization_membership_csv_import import (
    UNMATCHED_CACHE_KEY_PREFIX as ORGANIZATION_MEMBERSHIP_UNMATCHED_CACHE_KEY_PREFIX,
)
from core.organization_membership_csv_import import (
    OrganizationMembershipCSVConfirmImportForm,
    OrganizationMembershipCSVImportForm,
    OrganizationMembershipCSVImportResource,
    optional_organization_membership_csv_columns,
    required_organization_membership_csv_columns,
)
from core.views_utils import get_username

from ..models import (
    MembershipCSVImportLink,
    OrganizationCSVImportLink,
    OrganizationMembershipCSVImportLink,
)


class BaseCsvImportAdmin(ImportMixin, admin.ModelAdmin):
    """Shared admin behavior for CSV import link models.

    The import form's options and `*_column` choices travel through the confirm form to the
    resource, as kwargs of the same names (the columns as column_overrides).
    """

    import_form_class: type[CSVColumnImportForm]
    # Template context that doesn't depend on the upload, such as the documented CSV columns.
    import_context: dict[str, Any] = {}
    unmatched_cache_key_prefix: str = ""
    unmatched_download_url_name: str = ""
    unmatched_download_filename: str = "unmatched.csv"
    unmatched_message_label: str = "Unmatched rows"

    @override
    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    @override
    def get_import_formats(self) -> list[type[base_formats.Format]]:
        return [SniffedCSV]

    @override
    def has_delete_permission(self, request: HttpRequest, obj: object | None = None) -> bool:
        return False

    @override
    def has_change_permission(self, request: HttpRequest, obj: object | None = None) -> bool:
        return False

    @override
    def has_view_permission(self, request: HttpRequest, obj: object | None = None) -> bool:
        return bool(request.user.is_active and request.user.is_staff)

    @override
    def has_import_permission(self, request: HttpRequest) -> bool:
        return bool(request.user.is_active and request.user.is_staff)

    @override
    def get_model_perms(self, request: HttpRequest) -> dict[str, bool]:
        if not self.has_view_permission(request):
            return {}
        return {"view": True}

    @override
    def process_dataset(self, dataset: Any, confirm_form: forms.Form, request: HttpRequest, **kwargs: Any) -> Any:
        # Row numbers are 1-based positions in the dataset the preview was built from.
        filtered = Dataset(headers=dataset.headers)
        for number in confirm_form.cleaned_data["selected_row_numbers"]:
            if number <= len(dataset):
                filtered.append(dataset[number - 1])

        result = super().process_dataset(filtered, confirm_form, request, **kwargs)
        # The rows left unticked or refused at the preview count as skipped in the outcome.
        result.totals[RowResult.IMPORT_TYPE_SKIP] += len(dataset) - len(filtered)
        return result

    @override
    def write_to_tmp_storage(self, import_file: Any, input_format: Any) -> Any:
        # Normalize non-binary CSV uploads to UTF-8 so that files with accented
        # characters encoded as latin-1 or windows-1252 don't fail when
        # write_to_tmp_storage later reads back with from_encoding='utf-8-sig'.
        if not input_format.is_binary():
            import_file.seek(0)
            normalized: bytes = decode_csv_bytes(import_file.read()).encode("utf-8")
            import_file = InMemoryUploadedFile(
                file=io.BytesIO(normalized),
                field_name=None,
                name=import_file.name,
                content_type="text/csv",
                size=len(normalized),
                charset="utf-8",
            )
        return super().write_to_tmp_storage(import_file, input_format)

    @override
    def process_result(self, result: Any, request: HttpRequest) -> HttpResponse:
        if result.has_errors() or result.has_validation_errors():
            failures = [f"Error: {error.error}" for error in result.base_errors]
            # Rows are numbered within the selected rows, which the confirm step imported.
            failures += [f"selected row {line}: {error.error}" for line, errors in result.row_errors() for error in errors]
            failures += [f"selected row {invalid.number}: {invalid.error}" for invalid in result.invalid_rows]
            shown = "; ".join(failures[:5]) + ("; ..." if len(failures) > 5 else "")
            # A transactional resource rolls everything back when a row errors (invalid rows are only skipped).
            rolled_back = result.has_errors() and self.resource_classes[0]._meta.use_transactions
            messages.error(
                request,
                f"Import errors: {shown}. "
                + (
                    "Nothing was imported."
                    if rolled_back
                    else f"{len(failures)} row{'' if len(failures) == 1 else 's'} failed; the other rows were imported."
                ),
            )
            if rolled_back:
                return redirect(f"admin:{self.opts.app_label}_{self.opts.model_name}_import")

        unmatched_url = get_result_attr(result, "unmatched_download_url", "")
        if unmatched_url:
            self._cache_download(
                unmatched_url, self.unmatched_cache_key_prefix, get_result_attr(result, "unmatched_csv_content", None)
            )
            messages.warning(
                request,
                format_html(
                    '{}: <a href="{}">download CSV</a>',
                    self.unmatched_message_label,
                    unmatched_url,
                ),
            )
        return super().process_result(result, request)

    @override
    def get_urls(self):
        urls = super().get_urls()
        # Importers that never report unmatched rows (organizations) leave the name empty.
        if not self.unmatched_download_url_name:
            return urls
        custom = [
            path(
                "download-unmatched/<str:token>/",
                self.admin_site.admin_view(self.download_unmatched_view),
                name=self.unmatched_download_url_name,
            ),
        ]
        return custom + urls

    def _download_cached_csv(
        self,
        request: HttpRequest,
        token: str,
        *,
        cache_key_prefix: str,
        filename: str,
    ) -> HttpResponse:
        if not self.has_view_permission(request):
            raise PermissionDenied

        cache_key = f"{cache_key_prefix}:{token}"
        content = state_cache.get(cache_key)
        if content is None:
            raise Http404("Export expired")

        resp = HttpResponse(content, content_type="text/csv; charset=utf-8")
        resp["Content-Disposition"] = f'attachment; filename="{filename}"'
        return resp

    def download_unmatched_view(self, request: HttpRequest, token: str) -> HttpResponse:
        return self._download_cached_csv(
            request,
            token,
            cache_key_prefix=self.unmatched_cache_key_prefix,
            filename=self.unmatched_download_filename,
        )

    @staticmethod
    def _cache_download(download_url: str, cache_key_prefix: str, content: str | None) -> None:
        # Cached here, not in the resource: the preview's dry run is rolled back, and a DB cache write
        # inside it would go with it.
        token = download_url.rstrip("/").rsplit("/", 1)[-1]
        if token and content is not None:
            state_cache.set(f"{cache_key_prefix}:{token}", content, timeout=60 * 60)

    @staticmethod
    def _column_overrides(cleaned_data: dict[str, Any]) -> dict[str, str]:
        return {name: value for name, value in cleaned_data.items() if name.endswith("_column") and value}

    @override
    def get_confirm_form_initial(self, request: HttpRequest, import_form: forms.Form) -> dict[str, Any]:
        initial = super().get_confirm_form_initial(request, import_form)
        # import_form is None when process_import() rebuilds the confirm form from its POST.
        if import_form is None:
            return initial

        cleaned_data = import_form.cleaned_data
        for name in self.import_form_class.option_field_names():
            if name in cleaned_data:
                value = cleaned_data[name]
                initial[name] = value.pk if isinstance(value, models.Model) else value
        initial.update(self._column_overrides(cleaned_data))
        return initial

    @override
    def get_import_resource_kwargs(self, request: HttpRequest, **kwargs: Any) -> dict[str, Any]:
        form = kwargs["form"]
        # The import page also builds resources from its unbound GET form, only to list their fields.
        cleaned_data = form.cleaned_data if hasattr(form, "cleaned_data") else {}
        resource_kwargs: dict[str, Any] = {
            "actor_username": get_username(request),
            "column_overrides": self._column_overrides(cleaned_data),
            **{
                name: cleaned_data[name]
                for name in self.import_form_class.option_field_names()
                if name in cleaned_data
            },
        }
        membership_type_field = self.import_form_class.base_fields.get("membership_type")
        if membership_type_field is not None and resource_kwargs.get("membership_type") is None:
            resource_kwargs["membership_type"] = membership_type_field.queryset.first()
        return resource_kwargs

    @override
    def import_action(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        response = super().import_action(request, *args, **kwargs)
        if not isinstance(response, TemplateResponse) or response.context_data is None:
            return response

        context = response.context_data
        context.update(self.import_context)
        result = context.get("result")
        if result is None:
            return response

        unmatched_url = get_result_attr(result, "unmatched_download_url", "")
        if unmatched_url:
            context["unmatched_download_url"] = unmatched_url
            self._cache_download(
                unmatched_url, self.unmatched_cache_key_prefix, get_result_attr(result, "unmatched_csv_content", None)
            )

        confirm_form = context.get("confirm_form")
        if confirm_form is None:
            return response

        preview_transport = build_result_preview_transport(result=result)
        context["preview_summary"] = preview_transport["preview_summary"]
        context["preview_rows"] = preview_transport["rows"]
        context["matches"] = preview_transport["matches"]
        context["skipped"] = preview_transport["skipped"]
        context["all_match_row_numbers_csv"] = preview_transport["all_match_row_numbers_csv"]
        apply_selected_row_numbers_initial(confirm_form, preview_transport["default_selected_row_numbers_csv"])
        return response

    @override
    def changelist_view(self, request: HttpRequest, extra_context: dict[str, Any] | None = None) -> HttpResponse:
        # Import link models have no rows: their admin entry is the importer.
        return redirect(f"admin:{self.opts.app_label}_{self.opts.model_name}_import")


@admin.register(MembershipCSVImportLink)
class MembershipCSVImportLinkAdmin(BaseCsvImportAdmin):
    """Admin entry for the membership CSV importer (django-import-export)."""

    import_form_class = MembershipCSVImportForm
    confirm_form_class = MembershipCSVConfirmImportForm
    import_template_name = "admin/core/membership_csv_import.html"
    resource_classes = [MembershipCSVImportResource]
    unmatched_cache_key_prefix = MEMBERSHIP_UNMATCHED_CACHE_KEY_PREFIX
    unmatched_download_url_name = "core_membershipcsvimportlink_download_unmatched"
    unmatched_download_filename = "unmatched_users.csv"
    unmatched_message_label = "Unmatched users export"

    @override
    def import_action(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        response = super().import_action(request, *args, **kwargs)
        if not isinstance(response, TemplateResponse) or response.context_data is None:
            return response
        result = response.context_data.get("result")
        if result is not None:
            response.context_data["csv_stats"] = {
                "total_records": get_result_attr(result, "csv_total_records", 0),
                "matched_by_email": get_result_attr(result, "matched_by_email", 0),
                "matched_by_name": get_result_attr(result, "matched_by_name", 0),
                "matched_total": get_result_attr(result, "matched_total", 0),
                "matched_total_percent": get_result_attr(result, "matched_total_percent", 0.0),
            }
        return response


@admin.register(OrganizationCSVImportLink)
class OrganizationCSVImportLinkAdmin(BaseCsvImportAdmin):
    """Admin entry for the organization CSV importer (django-import-export)."""

    import_form_class = OrganizationCSVImportForm
    confirm_form_class = OrganizationCSVConfirmImportForm
    import_template_name = "admin/core/organization_csv_import.html"
    resource_classes = [OrganizationCSVImportResource]
    enriched_cache_key_prefix = ENRICHED_CACHE_KEY_PREFIX
    enriched_download_url_name = "core_organizationcsvimportlink_download_enriched"
    enriched_download_filename = "enriched_organizations.csv"
    import_context = {
        "required_csv_columns": REQUIRED_CSV_COLUMNS,
        "optional_csv_columns": OPTIONAL_CSV_COLUMNS,
        "csv_column_fallback_norms_json": json.dumps(COLUMN_FALLBACK_NORMS),
    }

    @override
    def get_import_resource_kwargs(self, request: HttpRequest, **kwargs: Any) -> dict[str, Any]:
        return {
            **super().get_import_resource_kwargs(request, **kwargs),
            "representative_selections": iter_representative_selection_items(request.POST.items()),
        }

    @override
    def add_success_message(self, result: Any, request: HttpRequest) -> None:
        # import-export's Result object is duck-typed and only exposes this
        # dynamic attribute when the org importer attached an enriched download.
        enriched_url = get_result_attr(result, "enriched_download_url", "")
        if not enriched_url:
            super().add_success_message(result, request)
            return

        self._cache_download(
            enriched_url, self.enriched_cache_key_prefix, get_result_attr(result, "enriched_csv_content", None)
        )
        messages.success(
            request,
            format_html(
                '{} <a href="{}">{}</a>',
                "Import complete. Download the enriched CSV to review the selected representative and the new organization's Astra profile link.",
                enriched_url,
                "Download enriched CSV",
            ),
        )

    @override
    def get_urls(self):
        urls = super().get_urls()
        custom = [
            path(
                "download-enriched/<str:token>/",
                self.admin_site.admin_view(self.download_enriched_view),
                name=self.enriched_download_url_name,
            ),
        ]
        return custom + urls

    def download_enriched_view(self, request: HttpRequest, token: str) -> HttpResponse:
        return self._download_cached_csv(
            request,
            token,
            cache_key_prefix=self.enriched_cache_key_prefix,
            filename=self.enriched_download_filename,
        )


@admin.register(OrganizationMembershipCSVImportLink)
class OrganizationMembershipCSVImportLinkAdmin(BaseCsvImportAdmin):
    """Admin entry for importing memberships onto existing organizations via CSV."""

    import_form_class = OrganizationMembershipCSVImportForm
    confirm_form_class = OrganizationMembershipCSVConfirmImportForm
    import_template_name = "admin/core/organization_membership_csv_import.html"
    resource_classes = [OrganizationMembershipCSVImportResource]
    unmatched_cache_key_prefix = ORGANIZATION_MEMBERSHIP_UNMATCHED_CACHE_KEY_PREFIX
    unmatched_download_url_name = "core_organizationmembershipcsvimportlink_download_unmatched"
    unmatched_download_filename = "unmatched_organizations.csv"
    unmatched_message_label = "Unmatched organizations export"
    import_context = {
        "required_csv_columns": required_organization_membership_csv_columns(),
        "optional_csv_columns": optional_organization_membership_csv_columns(),
    }
