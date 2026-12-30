import hashlib
from collections.abc import Iterable, Mapping
from typing import Any, override

from django import forms
from django.core.exceptions import ValidationError
from django.urls import reverse
from import_export import fields, resources
from tablib import Dataset

from core.address_geocoding import decompose_full_address_with_photon
from core.country_codes import is_valid_country_alpha2, normalize_country_alpha2
from core.csv_import_utils import (
    CSVColumnConfirmImportForm,
    CSVColumnImportForm,
    CSVImportResourceMixin,
    OrganizationPreviewRowMixin,
    RowDecision,
    attach_unmatched_csv_to_result,
)
from core.freeipa.user import FreeIPAEmailIndex, FreeIPAUser
from core.models import Organization
from core.organization_representative_transition import notify_representative_change
from core.public_urls import build_public_absolute_url
from core.text import normalize_str

ENRICHED_CACHE_KEY_PREFIX = "organization-import-enriched"

# Each row field's CSV column is auto-detected from these normalized headers.
COLUMN_FALLBACK_NORMS: dict[str, tuple[str, ...]] = {
    "name": ("name", "organizationname"),
    "business_contact_name": ("businesscontactname",),
    "business_contact_email": ("businesscontactemail",),
    "business_contact_phone": ("businesscontactphone",),
    "pr_marketing_contact_name": ("prmarketingcontactname",),
    "pr_marketing_contact_email": ("prmarketingcontactemail",),
    "pr_marketing_contact_phone": ("prmarketingcontactphone",),
    "technical_contact_name": ("technicalcontactname",),
    "technical_contact_email": ("technicalcontactemail",),
    "technical_contact_phone": ("technicalcontactphone",),
    "website": ("website", "url"),
    "website_logo": ("websitelogo", "logo", "logourl"),
    "country_code": ("countrycode", "country"),
    "full_address": ("fulladdress", "address"),
    "street": ("street",),
    "city": ("city",),
    "state": ("state", "province"),
    "postal_code": ("postalcode", "zip", "zipcode"),
    "representative_username": ("representativeusername", "representative"),
    "representative_email": ("representativeemail",),
}

REQUIRED_CSV_COLUMNS = (
    "name",
    "business_contact_name",
    "business_contact_email",
    "website",
    "country_code",
)
OPTIONAL_CSV_COLUMNS = tuple(name for name in COLUMN_FALLBACK_NORMS if name not in REQUIRED_CSV_COLUMNS)

_CONTACT_EMAIL_FIELDS = ("business_contact_email", "technical_contact_email", "pr_marketing_contact_email")

_EMAIL_FIELD = forms.EmailField(required=True)
_URL_FIELD = forms.URLField(required=True)


def _is_phone_value_valid(value: str) -> bool:
    raw = normalize_str(value)
    if len(raw) > 64:
        return False
    allowed = set("0123456789+()-. xX")
    return all(ch in allowed for ch in raw)


class OrganizationCSVImportForm(CSVColumnImportForm):
    column_fields = {f"{name}_column": "" for name in COLUMN_FALLBACK_NORMS} | {
        "representative_username_column": (
            "Organizations are unclaimed by default. Provide representative_username or representative_email "
            "to suggest matches; you can select a representative during preview."
        ),
    }


class OrganizationCSVConfirmImportForm(CSVColumnConfirmImportForm):
    import_form_class = OrganizationCSVImportForm


class OrganizationCSVImportResource(OrganizationPreviewRowMixin, CSVImportResourceMixin, resources.ModelResource):
    name = fields.Field(attribute="csv_name", column_name="Name", readonly=True)
    country_code = fields.Field(attribute="csv_country_code", column_name="Country", readonly=True)
    business_contact_email = fields.Field(
        attribute="csv_business_contact_email",
        column_name="Business Contact Email",
        readonly=True,
    )
    technical_contact_email = fields.Field(
        attribute="csv_technical_contact_email",
        column_name="Technical Contact Email",
        readonly=True,
    )
    representative_hint = fields.Field(
        attribute="csv_representative_hint",
        column_name="Representative Hint",
        readonly=True,
    )
    representative = fields.Field(
        attribute="selected_representative",
        column_name="Representative",
        readonly=True,
    )
    decision = fields.Field(attribute="decision", column_name="Decision", readonly=True)
    decision_reason = fields.Field(attribute="decision_reason", column_name="Decision Reason", readonly=True)

    class Meta:
        model = Organization
        import_id_fields = ()
        fields = (
            "name",
            "country_code",
            "business_contact_email",
            "technical_contact_email",
            "representative_hint",
            "representative",
            "decision",
            "decision_reason",
        )
        use_transactions = True
        use_bulk = False

    def __init__(
        self,
        *,
        actor_username: str = "",
        representative_selections: dict[str, str] | None = None,
        column_overrides: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__()
        self._actor_username = actor_username
        self._column_overrides = column_overrides or {}
        self._representative_selections = representative_selections or {}

        self._headers = []
        self._resolved_headers = {}

        self._username_cache: dict[str, FreeIPAUser] = {}
        self._username_lookup_cache: dict[str, FreeIPAUser | None] = {}
        self._full_address_parts_cache: dict[str, dict[str, str]] = {}
        self._address_parts_cache: dict[str, dict[str, str]] = {}
        self._row_country_cache: dict[str, str] = {}
        self._row_unique_key_cache: dict[str, tuple[str, str]] = {}
        self._row_selection_key_cache: dict[str, str] = {}
        self._suggested_usernames_cache: dict[str, list[str]] = {}
        self._selected_representative_cache: dict[str, str] = {}
        self._decision_cache: dict[str, RowDecision] = {}
        self._imported_organization_ids: dict[str, int] = {}

        self._duplicate_csv_keys: set[tuple[str, str]] = set()
        self._existing_org_keys: set[tuple[str, str]] = set()
        self._existing_representatives: set[str] = set()

    @override
    def before_import(self, dataset: Dataset, **kwargs: Any) -> None:
        self._resolve_headers(dataset, COLUMN_FALLBACK_NORMS)

        self._email_index = FreeIPAEmailIndex()
        for user in self._email_index.users:
            username = normalize_str(user.username).lower()
            if not username:
                continue
            self._username_cache[username] = user
            self._username_lookup_cache[username] = user

        counts: dict[tuple[str, str], int] = {}
        for row in dataset.dict:
            key = self._row_unique_key(row)
            counts[key] = counts.get(key, 0) + 1
        self._duplicate_csv_keys = {key for key, count in counts.items() if count > 1}

        self._existing_org_keys = {
            (name.strip().casefold(), normalize_country_alpha2(country_code or ""))
            for name, country_code in Organization.objects.values_list("name", "country_code")
        }
        self._existing_representatives = {
            username.lower()
            for username in Organization.objects.exclude(representative="").values_list("representative", flat=True)
        }

    def _row_cache_key(self, row: Any) -> str:
        parts = [self._row_value(row, field_name) for field_name in COLUMN_FALLBACK_NORMS]
        payload = "\x1f".join(parts)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def _row_country(self, row: Any) -> str:
        cache_key = self._row_cache_key(row)
        cached = self._row_country_cache.get(cache_key)
        if cached is not None:
            return cached

        country = normalize_country_alpha2(self._address_parts_for_row(row).get("country_code", ""))
        self._row_country_cache[cache_key] = country
        return country

    def _full_address_parts_for_row(self, row: Any) -> dict[str, str]:
        full_address = self._row_value(row, "full_address")
        if not full_address:
            return {}

        cached = self._full_address_parts_cache.get(full_address)
        if cached is not None:
            return cached

        parts = decompose_full_address_with_photon(full_address)
        self._full_address_parts_cache[full_address] = parts
        return parts

    def _address_parts_for_row(self, row: Any) -> dict[str, str]:
        cache_key = self._row_cache_key(row)
        cached = self._address_parts_cache.get(cache_key)
        if cached is not None:
            return cached

        split_country = normalize_country_alpha2(self._row_value(row, "country_code"))
        split_parts = {
            "street": self._row_value(row, "street"),
            "city": self._row_value(row, "city"),
            "state": self._row_value(row, "state"),
            "postal_code": self._row_value(row, "postal_code"),
            "country_code": split_country,
        }

        geocoded_parts = self._full_address_parts_for_row(row)
        geocoded_country = normalize_country_alpha2(geocoded_parts.get("country_code", ""))

        parts = {
            "street": split_parts["street"] or geocoded_parts.get("street", ""),
            "city": split_parts["city"] or geocoded_parts.get("city", ""),
            "state": split_parts["state"] or geocoded_parts.get("state", ""),
            "postal_code": split_parts["postal_code"] or geocoded_parts.get("postal_code", ""),
            "country_code": split_parts["country_code"] or geocoded_country,
        }
        self._address_parts_cache[cache_key] = parts
        return parts

    def _row_unique_key(self, row: Any) -> tuple[str, str]:
        cache_key = self._row_cache_key(row)
        cached = self._row_unique_key_cache.get(cache_key)
        if cached is not None:
            return cached

        name = self._row_value(row, "name").casefold()
        country_code = self._row_country(row)
        key = (name, country_code)
        self._row_unique_key_cache[cache_key] = key
        return key

    def _row_key_for_selection(self, row: Any) -> str:
        cache_key = self._row_cache_key(row)
        cached = self._row_selection_key_cache.get(cache_key)
        if cached is not None:
            return cached

        parts = [
            self._row_value(row, "name"),
            self._row_country(row),
            self._row_value(row, "business_contact_email"),
            self._row_value(row, "technical_contact_email"),
        ]
        payload = "|".join(parts)
        key = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
        self._row_selection_key_cache[cache_key] = key
        return key

    def _is_duplicate_in_database(self, row: Any) -> bool:
        return self._row_unique_key(row) in self._existing_org_keys

    def _suggested_usernames_for_row(self, row: Any) -> list[str]:
        cache_key = self._row_cache_key(row)
        cached = self._suggested_usernames_cache.get(cache_key)
        if cached is not None:
            return cached

        username_hint = normalize_str(self._row_value(row, "representative_username")).lower()
        if username_hint:
            # Username hints have explicit precedence over email hints.
            if username_hint in self._username_cache:
                suggestions = [username_hint]
                self._suggested_usernames_cache[cache_key] = suggestions
                return suggestions

            user = FreeIPAUser.get(username_hint, respect_privacy=False)
            if user is not None and normalize_str(user.username):
                normalized_username = normalize_str(user.username).lower()
                self._username_lookup_cache[username_hint] = user
                suggestions = [normalized_username]
                self._suggested_usernames_cache[cache_key] = suggestions
                return suggestions

            self._suggested_usernames_cache[cache_key] = []
            return []

        email_hint = self._row_value(row, "representative_email")
        if email_hint:
            suggestions = self._email_index.usernames_for(email_hint)
            self._suggested_usernames_cache[cache_key] = suggestions
            return suggestions

        # No explicit representative hints provided; fall back to organization
        # contact emails to propose possible representatives.
        candidates: set[str] = set()
        for field_name in _CONTACT_EMAIL_FIELDS:
            value = self._row_value(row, field_name)
            candidates.update(self._email_index.usernames_for(value))

        suggestions = sorted(candidates)
        self._suggested_usernames_cache[cache_key] = suggestions
        return suggestions

    def _selected_representative_for_row(self, row: Any) -> str:
        cache_key = self._row_cache_key(row)
        cached = self._selected_representative_cache.get(cache_key)
        if cached is not None:
            return cached

        # A blank choice is the admin's explicit "Unclaimed" and wins over any suggestion.
        row_key = self._row_key_for_selection(row)
        if row_key in self._representative_selections:
            explicit = normalize_str(self._representative_selections[row_key]).lower()
            self._selected_representative_cache[cache_key] = explicit
            return explicit

        suggestions = self._suggested_usernames_for_row(row)
        if suggestions:
            selected = suggestions[0]
            self._selected_representative_cache[cache_key] = selected
            return selected

        self._selected_representative_cache[cache_key] = ""
        return ""

    def _representative_source(self, row: Any, selected: str) -> str:
        """Why the preview proposes `selected`, so the admin can judge a contact-email guess."""
        if not selected:
            return ""
        if selected not in self._suggested_usernames_for_row(row):
            return "admin's choice"
        if self._row_value(row, "representative_username"):
            return "representative username hint"
        if self._row_value(row, "representative_email"):
            return "representative email hint"
        matching_fields = [
            field_name.replace("_", " ")
            for field_name in _CONTACT_EMAIL_FIELDS
            if selected in self._email_index.usernames_for(self._row_value(row, field_name))
        ]
        return ", ".join(matching_fields)

    def _validate_selected_representative(self, row: Any) -> tuple[bool, str]:
        selected = self._selected_representative_for_row(row)
        if not selected:
            return (True, "")

        if selected in self._username_lookup_cache:
            candidate = self._username_lookup_cache[selected]
        else:
            candidate = FreeIPAUser.get(selected, respect_privacy=False)
            self._username_lookup_cache[selected] = candidate

        if candidate is None:
            return (False, "Representative not found (organization will be unclaimed)")

        if selected in self._existing_representatives:
            return (False, "Representative already represents another organization")

        return (True, "")

    def _validate_required_fields(self, row: Any) -> tuple[bool, str]:
        for field_name in REQUIRED_CSV_COLUMNS:
            value = self._row_country(row) if field_name == "country_code" else self._row_value(row, field_name)
            if not value:
                return (False, f"Missing required field: {field_name}")
        return (True, "")

    def _validate_contact_fields(self, row: Any) -> tuple[bool, str]:
        for field_name in ("business_contact_email", "pr_marketing_contact_email", "technical_contact_email"):
            value = self._row_value(row, field_name)
            if not value:
                continue
            try:
                _EMAIL_FIELD.clean(value)
            except ValidationError:
                return (False, f"Invalid email address: {field_name}")

        for field_name in ("website", "website_logo"):
            value = self._row_value(row, field_name)
            if not value:
                continue
            try:
                _URL_FIELD.clean(value)
            except ValidationError:
                return (False, f"Invalid URL: {field_name}")

        for field_name in ("business_contact_phone", "pr_marketing_contact_phone", "technical_contact_phone"):
            value = self._row_value(row, field_name)
            if not value:
                continue
            if not _is_phone_value_valid(value):
                return (False, f"Invalid phone number: {field_name}")

        country_code = self._row_country(row)
        if not is_valid_country_alpha2(country_code):
            return (False, "Invalid country code")

        return (True, "")

    def _decision_for_row(self, row: Any) -> RowDecision:
        cache_key = self._row_cache_key(row)
        cached = self._decision_cache.get(cache_key)
        if cached is not None:
            return cached

        ok_required, required_reason = self._validate_required_fields(row)
        if not ok_required:
            decision = RowDecision("SKIP", required_reason)
            self._decision_cache[cache_key] = decision
            return decision

        ok_contacts, contacts_reason = self._validate_contact_fields(row)
        if not ok_contacts:
            decision = RowDecision("SKIP", contacts_reason)
            self._decision_cache[cache_key] = decision
            return decision

        row_key = self._row_unique_key(row)
        if row_key in self._duplicate_csv_keys:
            decision = RowDecision("SKIP", "Duplicate organization in CSV")
            self._decision_cache[cache_key] = decision
            return decision

        if self._is_duplicate_in_database(row):
            decision = RowDecision("SKIP", "Organization already exists")
            self._decision_cache[cache_key] = decision
            return decision

        valid_rep, rep_reason = self._validate_selected_representative(row)
        if not valid_rep:
            decision = RowDecision("SKIP", rep_reason)
            self._decision_cache[cache_key] = decision
            return decision

        # Claimed here rather than on save, so the preview already skips a later row that would
        # reuse this representative, exactly as the confirm will.
        if selected := self._selected_representative_for_row(row):
            self._existing_representatives.add(selected)
        decision = RowDecision("IMPORT", "Ready to import")
        self._decision_cache[cache_key] = decision
        return decision

    def _organization_kwargs_for_row(self, row: Any) -> dict[str, str]:
        address_parts = self._address_parts_for_row(row)
        return {
            "name": self._row_value(row, "name"),
            "business_contact_name": self._row_value(row, "business_contact_name"),
            "business_contact_email": self._row_value(row, "business_contact_email"),
            "business_contact_phone": self._row_value(row, "business_contact_phone"),
            "pr_marketing_contact_name": self._row_value(row, "pr_marketing_contact_name"),
            "pr_marketing_contact_email": self._row_value(row, "pr_marketing_contact_email"),
            "pr_marketing_contact_phone": self._row_value(row, "pr_marketing_contact_phone"),
            "technical_contact_name": self._row_value(row, "technical_contact_name"),
            "technical_contact_email": self._row_value(row, "technical_contact_email"),
            "technical_contact_phone": self._row_value(row, "technical_contact_phone"),
            "website": self._row_value(row, "website"),
            "website_logo": self._row_value(row, "website_logo"),
            "country_code": address_parts["country_code"],
            "street": address_parts["street"],
            "city": address_parts["city"],
            "state": address_parts["state"],
            "postal_code": address_parts["postal_code"],
            "representative": self._selected_representative_for_row(row),
        }

    def _populate_preview_fields(self, instance: Organization, row: Any) -> None:
        representative_hints = [
            normalize_str(self._row_value(row, "representative_username")),
            normalize_str(self._row_value(row, "representative_email")),
        ]
        representative_hints = [hint for hint in representative_hints if hint]
        suggestions = self._suggested_usernames_for_row(row)

        instance.csv_name = self._row_value(row, "name")
        instance.csv_country_code = self._row_country(row)
        instance.csv_business_contact_email = self._row_value(row, "business_contact_email")
        instance.csv_technical_contact_email = self._row_value(row, "technical_contact_email")
        instance.csv_representative_hint = ", ".join(representative_hints)
        instance.representative_options = suggestions
        instance.selected_representative = self._selected_representative_for_row(row)
        instance.representative_source = self._representative_source(row, instance.selected_representative)
        instance.row_key = self._row_key_for_selection(row)

        row_decision = self._decision_for_row(row)
        instance.decision = row_decision.decision
        instance.decision_reason = row_decision.reason

    @override
    def before_import_row(self, row: Any, **kwargs: Any) -> None:
        # Warm row-level caches once. This mirrors the membership importer
        # strategy of doing heavier matching work ahead of repeated callbacks.
        self._decision_for_row(row)
        self._row_key_for_selection(row)
        self._suggested_usernames_for_row(row)
        self._selected_representative_for_row(row)

    @override
    def skip_row(self, instance: Any, original: Any, row: Any, import_validation_errors: Any = None) -> bool:
        self._populate_preview_fields(instance, row)
        return self._decision_for_row(row).decision != "IMPORT"

    @override
    def validate_instance(
        self, instance: Organization, import_validation_errors: dict[str, Any] | None = None, validate_unique: bool = True
    ) -> None:
        # The dry run never reaches the database, so an over-long value would only fail at the confirm,
        # which rolls back every row. Field checks only: full_clean() would also reject the unclaimed
        # organization's missing claim secret, which Organization.save() generates.
        errors = dict(import_validation_errors or {})
        try:
            instance.clean_fields(exclude=errors.keys())
        except ValidationError as exc:
            errors = exc.update_error_dict(errors)
        if errors:
            raise ValidationError(errors)

    @override
    def import_instance(self, instance: Organization, row: Any, **kwargs: Any) -> None:
        super().import_instance(instance, row, **kwargs)
        self._populate_preview_fields(instance, row)

        if self._decision_for_row(row).decision != "IMPORT":
            return

        kwargs_by_field = self._organization_kwargs_for_row(row)
        for field_name, value in kwargs_by_field.items():
            setattr(instance, field_name, value)

    @override
    def save_instance(self, instance: Any, is_create: bool, row: Any, **kwargs: Any) -> None:
        if bool(kwargs.get("dry_run")):
            return

        if self._decision_for_row(row).decision != "IMPORT":
            return

        # Keep persistence resilient even if import-export changes callback
        # ordering; this importer is create-only and field assignment is
        # entirely row-driven.
        kwargs_by_field = self._organization_kwargs_for_row(row)
        for field_name, value in kwargs_by_field.items():
            setattr(instance, field_name, value)

        super().save_instance(instance, is_create, row, **kwargs)

        if instance.pk is not None:
            self._imported_organization_ids[self._row_cache_key(row)] = instance.pk
            if instance.representative != self._actor_username:
                notify_representative_change(
                    organization=instance, old_representative="", new_representative=instance.representative
                )

    @override
    def after_import(self, dataset: Dataset, result: Any, **kwargs: Any) -> None:
        super().after_import(dataset, result, **kwargs)

        if bool(kwargs.get("dry_run")):
            return

        headers = [header for header in list(dataset.headers or []) if header]
        if not headers:
            return

        enriched_dataset = Dataset()
        enriched_headers = [*headers, "selected_org_representative", "astra_organization_profile_url"]
        enriched_dataset.headers = enriched_headers

        for row in dataset.dict:
            row_cache_key = self._row_cache_key(row)
            organization_id = self._imported_organization_ids.get(row_cache_key)
            representative = ""
            profile_url = ""
            if organization_id is not None:
                representative = self._selected_representative_for_row(row)
                profile_url = build_public_absolute_url(
                    reverse("organization-detail", kwargs={"organization_id": organization_id}),
                    on_missing="relative",
                )

            enriched_dataset.append(
                [
                    *[str(row.get(header, "")) for header in headers],
                    representative,
                    profile_url,
                ]
            )

        attach_unmatched_csv_to_result(
            result,
            enriched_dataset,
            "admin:core_organizationcsvimportlink_download_enriched",
            content_attr_name="enriched_csv_content",
            url_attr_name="enriched_download_url",
        )


def iter_representative_selection_items(post_items: Iterable[tuple[str, str]]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for key, value in post_items:
        if not key.startswith("representative_for_"):
            continue
        row_key = key.removeprefix("representative_for_").strip()
        if row_key:
            # Blank is kept: it is the admin's explicit "Unclaimed".
            mapping[row_key] = normalize_str(value).lower()
    return mapping
