import datetime
import logging
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, override

from django import forms
from django.utils import timezone
from import_export import fields, resources
from tablib import Dataset

from core.csv_import_utils import (
    TERM_COLUMN_ALIASES,
    CSVColumnConfirmImportForm,
    CSVColumnImportForm,
    MembershipCSVImportMixin,
    OrganizationPreviewRowMixin,
    RowDecision,
    attach_unmatched_csv_to_result,
    format_term,
    parse_csv_term,
)
from core.membership_request_workflow import grant_direct_membership
from core.models import Membership, MembershipLog, MembershipType, Organization

logger = logging.getLogger(__name__)

UNMATCHED_CACHE_KEY_PREFIX = "organization-membership-import-unmatched"


@dataclass(frozen=True)
class _OrganizationRowDecision(RowDecision):
    responses: list[dict[str, str]]
    organization: Organization | None = None
    row_note: str = ""
    start_at: datetime.datetime | None = None
    end_at: datetime.datetime | None = None
    date_error: str = ""


@dataclass(frozen=True)
class _ColumnSpec:
    field_name: str
    logical_name: str
    help_text: str
    required: bool
    display_name: str


_COLUMN_SPECS: tuple[_ColumnSpec, ...] = (
    # Either identifier can match an organization row. Keep a shared display
    # label and dedupe in required_organization_membership_csv_columns().
    _ColumnSpec(
        field_name="organization_id_column",
        logical_name="organization_id",
        help_text="Optional: CSV column containing organization ID.",
        required=True,
        display_name="organization_id OR organization_name",
    ),
    _ColumnSpec(
        field_name="organization_name_column",
        logical_name="organization_name",
        help_text="Optional: CSV column containing organization name.",
        required=True,
        display_name="organization_id OR organization_name",
    ),
    _ColumnSpec(
        field_name="membership_start_date_column",
        logical_name="membership_start_date",
        help_text="Optional: CSV start date column used for audit backfill only.",
        required=False,
        display_name="membership_start_date",
    ),
    _ColumnSpec(
        field_name="membership_end_date_column",
        logical_name="membership_end_date",
        help_text="Optional: CSV end date column used as explicit expiry.",
        required=False,
        display_name="membership_end_date",
    ),
    _ColumnSpec(
        field_name="committee_notes_column",
        logical_name="committee_notes",
        help_text="Optional: CSV committee notes column.",
        required=False,
        display_name="committee_notes",
    ),
)


def _display_names_for_specs(*, required: bool) -> tuple[str, ...]:
    names = [
        spec.display_name
        for spec in _COLUMN_SPECS
        if spec.required is required and spec.display_name
    ]
    # Preserve declaration order and collapse duplicate group labels.
    return tuple(dict.fromkeys(names))


def required_organization_membership_csv_columns() -> tuple[str, ...]:
    return _display_names_for_specs(required=True)


def optional_organization_membership_csv_columns() -> tuple[str, ...]:
    return _display_names_for_specs(required=False)


class OrganizationMembershipCSVImportForm(CSVColumnImportForm):
    column_fields = {spec.field_name: spec.help_text for spec in _COLUMN_SPECS}
    with_question_columns = True

    membership_type = forms.ModelChoiceField(
        queryset=MembershipType.objects.enabled().filter(category__is_organization=True).ordered_for_display(),
        required=True,
        help_text="Membership type to grant for all imported rows.",
    )
    skip_existing_active_membership = forms.BooleanField(
        required=False,
        initial=True,
        help_text=(
            "Optional: skip rows when the matched organization already has an active membership of the selected type."
        ),
    )


class OrganizationMembershipCSVConfirmImportForm(CSVColumnConfirmImportForm):
    import_form_class = OrganizationMembershipCSVImportForm


class OrganizationMembershipCSVImportResource(
    OrganizationPreviewRowMixin, MembershipCSVImportMixin, resources.ModelResource
):
    log_label = "Organization membership CSV import"

    organization_id = fields.Field(attribute="csv_organization_id", column_name="Organization ID", readonly=True)
    organization_name = fields.Field(attribute="csv_organization_name", column_name="Organization Name", readonly=True)
    membership_start_date = fields.Field(
        attribute="csv_membership_start_date",
        column_name="Membership Start Date",
        readonly=True,
    )
    membership_end_date = fields.Field(
        attribute="csv_membership_end_date",
        column_name="Membership End Date",
        readonly=True,
    )
    committee_notes = fields.Field(attribute="csv_committee_notes", column_name="Committee Notes", readonly=True)
    matched_organization = fields.Field(attribute="matched_organization", column_name="Matched Organization", readonly=True)
    decision = fields.Field(attribute="decision", column_name="Decision", readonly=True)
    decision_reason = fields.Field(attribute="decision_reason", column_name="Decision Reason", readonly=True)

    class Meta:
        model = Organization
        import_id_fields = ()
        fields = (
            "organization_id",
            "organization_name",
            "membership_start_date",
            "membership_end_date",
            "committee_notes",
            "matched_organization",
            "decision",
            "decision_reason",
        )
        use_transactions = True
        use_bulk = False

    def __init__(
        self,
        *,
        membership_type: MembershipType,
        actor_username: str = "",
        column_overrides: Mapping[str, str] | None = None,
        skip_existing_active_membership: bool = True,
    ) -> None:
        super().__init__()
        self._membership_type = membership_type
        self._actor_username = actor_username
        self._column_overrides = column_overrides or {}
        self._skip_existing_active_membership = skip_existing_active_membership

        self._resolved_headers = {}
        self._question_header_by_name = {}
        self._organizations_by_id: dict[int, Organization] = {}
        self._organizations_by_name: dict[str, list[Organization]] = {}
        self._unmatched = []
        self._import_batch_id: uuid.UUID | None = None

    @override
    def _row_error_identity(self, row: Any) -> str:
        return (
            f"organization_id={self._row_value(row, 'organization_id')!r} "
            f"organization_name={self._row_value(row, 'organization_name')!r}"
        )

    @override
    def before_import(self, dataset: Dataset, **kwargs: Any) -> None:
        self._resolve_headers(
            dataset,
            {
                "organization_id": ("organizationid", "orgid", "id"),
                "organization_name": ("organizationname", "orgname", "name"),
                **TERM_COLUMN_ALIASES,
                "committee_notes": ("committeenotes", "committeenote", "note", "notes"),
            },
        )
        if self._resolved_headers["organization_id"] is None and self._resolved_headers["organization_name"] is None:
            raise ValueError("CSV must include organization_id and/or organization_name columns")
        self._resolve_question_headers()

        self._organizations_by_id = {}
        self._organizations_by_name = {}
        for organization in Organization.objects.all().only("id", "name"):
            self._organizations_by_id[organization.pk] = organization
            key = organization.name.strip().casefold()
            if key:
                self._organizations_by_name.setdefault(key, []).append(organization)

        self._unmatched = []

    def _match_organization(self, row: Any) -> tuple[Organization | None, str]:
        raw_id = self._row_value(row, "organization_id")
        raw_name = self._row_value(row, "organization_name")

        if not raw_id and not raw_name:
            return None, "Missing organization identifier"

        parsed_id: int | None = None
        if raw_id:
            try:
                parsed_id = int(raw_id)
            except ValueError:
                if not raw_name:
                    return None, "Invalid organization ID"

        if parsed_id is not None:
            organization = self._organizations_by_id.get(parsed_id)
            if organization is not None:
                return organization, "Matched by organization ID"
            if not raw_name:
                return None, "Organization not found"

        matches = self._organizations_by_name.get(raw_name.strip().casefold(), [])
        if len(matches) == 1:
            return matches[0], "Matched by organization name"
        if len(matches) > 1:
            return None, f"Ambiguous organization name ({len(matches)} matches)"

        return None, "Organization not found"

    def _decision_for_row(self, row: Any) -> _OrganizationRowDecision:
        membership_type = self._membership_type
        responses = self._row_responses(row)

        def skip(reason: str) -> _OrganizationRowDecision:
            return _OrganizationRowDecision("SKIP", reason, responses)

        if not membership_type.category.is_organization:
            return skip("Membership type is not valid for organizations")

        organization, match_reason = self._match_organization(row)
        if organization is None:
            return skip(match_reason)

        start_at, end_at, date_error = parse_csv_term(
            self._row_value(row, "membership_start_date"), self._row_value(row, "membership_end_date")
        )
        if date_error:
            return _OrganizationRowDecision("SKIP", date_error, responses, date_error=date_error)

        if start_at is not None and end_at is not None and end_at <= start_at:
            return skip("Membership end date must be after start date")

        if self._skip_existing_active_membership:
            existing_membership = (
                Membership.objects.active()
                .filter(target_organization=organization, membership_type=membership_type)
                .only("id")
                .first()
            )
            if existing_membership is not None:
                return _OrganizationRowDecision(
                    "SKIP", "Skipped due to active membership", responses, organization, "", start_at, end_at
                )

        return _OrganizationRowDecision(
            "IMPORT",
            "Ready to import",
            responses,
            organization,
            self._row_value(row, "committee_notes"),
            start_at,
            end_at,
        )

    def _populate_preview_fields(self, instance: Organization, row: Any) -> None:
        row_decision = self._decision_for_row(row)
        organization = row_decision.organization
        instance.csv_organization_id = self._row_value(row, "organization_id")
        instance.csv_organization_name = self._row_value(row, "organization_name")
        instance.csv_membership_start_date = self._row_value(row, "membership_start_date")
        instance.csv_membership_end_date = self._row_value(row, "membership_end_date")
        instance.csv_committee_notes = row_decision.row_note
        instance.matched_organization = organization.name if organization is not None else ""
        instance.matched_organization_id = organization.pk if organization is not None else None
        instance.decision = row_decision.decision
        instance.decision_reason = row_decision.reason
        instance.date_error = row_decision.date_error
        instance.membership_term = row_decision.date_error or self._term_preview(row_decision)

    def _previous_expires_at(self, organization: Organization, at: datetime.datetime) -> datetime.datetime | None:
        # Unlike a request approval, which extends the same tier only, an import extends the
        # organization's current term in the whole category, so a tier change keeps its paid-up time.
        return (
            Membership.objects.filter(
                target_organization=organization,
                membership_type__category=self._membership_type.category,
                expires_at__gt=at,
            )
            .values_list("expires_at", flat=True)
            .first()
        )

    def _term_preview(self, row_decision: _OrganizationRowDecision) -> str:
        organization = row_decision.organization
        if row_decision.decision != "IMPORT" or organization is None:
            return ""
        now = timezone.now()
        starts_at = row_decision.start_at
        if starts_at is None:
            # The grant keeps the start of the membership the organization has in the category.
            starts_at = (
                Membership.objects.filter(
                    target_organization=organization, membership_type__category=self._membership_type.category
                )
                .values_list("created_at", flat=True)
                .first()
            ) or now
        expires_at = row_decision.end_at or MembershipLog.expiry_for_approval_at(
            approved_at=now, previous_expires_at=self._previous_expires_at(organization, now)
        )
        return format_term(starts_at, expires_at)

    def _record_unmatched(self, *, row: Any, row_number: int, reason: str) -> None:
        self._unmatched.append(
            {
                "row_number": str(row_number),
                "organization_id": self._row_value(row, "organization_id"),
                "organization_name": self._row_value(row, "organization_name"),
                "skip_reason": reason,
            }
        )

    @override
    def before_import_row(self, row: Any, **kwargs: Any) -> None:
        row_decision = self._decision_for_row(row)
        if row_decision.decision != "IMPORT":
            row_number = kwargs.get("row_number")
            if isinstance(row_number, int):
                self._record_unmatched(row=row, row_number=row_number, reason=row_decision.reason)

    @override
    def skip_row(self, instance: Any, original: Any, row: Any, import_validation_errors: Any = None) -> bool:
        self._populate_preview_fields(instance, row)
        row_decision = self._decision_for_row(row)
        self._tally_decision(row_decision)
        return row_decision.decision != "IMPORT"

    @override
    def save_instance(self, instance: Any, is_create: bool, row: Any, **kwargs: Any) -> None:
        if bool(kwargs.get("dry_run")):
            return

        row_decision = self._decision_for_row(row)
        organization = row_decision.organization
        if row_decision.decision != "IMPORT" or organization is None:
            return

        approved_at = timezone.now()
        grant_direct_membership(
            actor_username=self._actor_username,
            membership_type=self._membership_type,
            # The CSV start date only backdates the term: its default expiry runs from the import.
            starts_at=row_decision.start_at,
            expires_at=row_decision.end_at,
            target_organization=organization,
            approved_at=approved_at,
            previous_expires_at=self._previous_expires_at(organization, approved_at),
            responses=row_decision.responses,
            note=f"[Import] {row_decision.row_note}" if row_decision.row_note else "",
            import_batch_id=self._import_batch_id,
            # Imports record memberships agreed elsewhere, so they don't wait on the representative's
            # agreements or FreeIPA account.
            verify_representative=False,
        )

        # This importer must not persist preview `Organization` instances.
        # Preserve import-export lifecycle hooks for compatibility while
        # skipping model saves; all intended writes happen in grant_direct_membership().
        self.before_save_instance(instance, row, **kwargs)
        self.after_save_instance(instance, row, **kwargs)

    @override
    def after_import(self, dataset: Dataset, result: Any, **kwargs: Any) -> None:
        super().after_import(dataset, result, **kwargs)

        self._log_import_result(result, dry_run=bool(kwargs.get("dry_run")))
        if not self._unmatched:
            return

        unmatched_dataset = Dataset(headers=["row_number", "organization_id", "organization_name", "skip_reason"])
        for item in self._unmatched:
            unmatched_dataset.append(
                [item["row_number"], item["organization_id"], item["organization_name"], item["skip_reason"]]
            )

        attach_unmatched_csv_to_result(
            result,
            unmatched_dataset,
            "admin:core_organizationmembershipcsvimportlink_download_unmatched",
        )
