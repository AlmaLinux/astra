import csv
import datetime
import io
import re
import uuid
from operator import attrgetter
from typing import cast, override
from unittest.mock import patch

from django.contrib.admin.sites import AdminSite
from django.contrib.messages import get_messages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.forms import ModelChoiceField
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from import_export.formats import base_formats
from post_office.models import Email
from tablib import Dataset

from core.admin.csv_import import OrganizationMembershipCSVImportLinkAdmin
from core.csv_import_utils import SniffedCSV
from core.freeipa.user import FreeIPAUser
from core.models import (
    Membership,
    MembershipLog,
    MembershipRequest,
    MembershipType,
    Note,
    Organization,
    OrganizationMembershipCSVImportLink,
)
from core.organization_membership_csv_import import (
    OrganizationMembershipCSVImportForm,
    OrganizationMembershipCSVImportResource,
)
from core.tests.utils_test_data import (
    ensure_core_categories,
    ensure_email_templates,
    login_as_freeipa,
    make_freeipa_user,
    patch_freeipa_users,
)


class OrganizationMembershipCSVImportResourceTests(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        super().setUpTestData()
        ensure_core_categories()
        ensure_email_templates()

    @override
    def setUp(self) -> None:
        super().setUp()
        self.enterContext(patch_freeipa_users(make_freeipa_user("bob", email="bob@example.org")))

    def _membership_type(self, *, code: str, category_id: str, is_organization: bool = True) -> MembershipType:
        from core.models import MembershipTypeCategory

        MembershipTypeCategory.objects.filter(pk=category_id).update(is_organization=is_organization)
        membership_type, _ = MembershipType.objects.update_or_create(
            code=code,
            defaults={
                "name": code.title(),
                "group_cn": f"almalinux-{code}",
                "category_id": category_id,
                "enabled": True,
                "sort_order": 0,
            },
        )
        return membership_type

    def test_import_form_membership_type_queryset_only_includes_org_categories(self) -> None:
        individual = self._membership_type(code="individual", category_id="individual", is_organization=False)
        sponsorship = self._membership_type(code="gold", category_id="sponsorship", is_organization=True)

        form = OrganizationMembershipCSVImportForm(
            formats=[base_formats.CSV],
            resources=[OrganizationMembershipCSVImportResource],
        )

        membership_type_field = cast(ModelChoiceField, form.fields["membership_type"])
        codes = list(membership_type_field.queryset.values_list("code", flat=True))
        self.assertIn(sponsorship.code, codes)
        self.assertNotIn(individual.code, codes)

    def test_import_form_header_extract_error_does_not_crash(self) -> None:
        uploaded = SimpleUploadedFile(
            "organization-memberships.csv",
            b"organization_id,organization_name\n1,Known Org\n",
            content_type="text/csv",
        )

        with patch(
            "core.csv_import_utils.extract_csv_headers_from_uploaded_file",
            side_effect=RuntimeError("boom"),
        ):
            form = OrganizationMembershipCSVImportForm(
                data={},
                files={"import_file": uploaded},
                formats=[base_formats.CSV],
                resources=[OrganizationMembershipCSVImportResource],
            )

        self.assertEqual(
            form.fields["organization_id_column"].choices,
            [("", "Auto-detect")],
        )
        self.assertEqual(
            form.fields["organization_name_column"].choices,
            [("", "Auto-detect")],
        )

    def test_import_form_includes_question_column_fields_with_preferred_norms(self) -> None:
        form = OrganizationMembershipCSVImportForm(
            formats=[base_formats.CSV],
            resources=[OrganizationMembershipCSVImportResource],
        )

        self.assertIn("q_sponsorship_details_column", form.fields)

        preferred_norms = str(
            form.fields["q_sponsorship_details_column"].widget.attrs.get("data-preferred-norms", "")
        )
        self.assertIn("sponsorshipdetails", preferred_norms)
        self.assertIn("qsponsorshipdetails", preferred_norms)

    def test_name_match_is_exact_case_insensitive_without_alnum_normalization(self) -> None:
        membership_type = self._membership_type(code="silver", category_id="sponsorship")
        Organization.objects.create(
            name="ACME, Inc.",
            country_code="US",
            business_contact_name="Biz",
            business_contact_email="biz@example.com",
            pr_marketing_contact_name="PR",
            pr_marketing_contact_email="pr@example.com",
            technical_contact_name="Tech",
            technical_contact_email="tech@example.com",
            website="https://example.com",
            website_logo="https://example.com/logo.png",
        )

        dataset = Dataset(headers=["organization_name"])
        dataset.append(["acme inc"])

        resource = OrganizationMembershipCSVImportResource(
            membership_type=membership_type,
            actor_username="alex",
        )
        resource.before_import(dataset)

        decision, reason = attrgetter("decision", "reason")(resource._decision_for_row(dataset.dict[0]))
        self.assertEqual(decision, "SKIP")
        self.assertEqual(reason, "Organization not found")

    def test_skips_ambiguous_name_matches(self) -> None:
        membership_type = self._membership_type(code="bronze", category_id="sponsorship")
        for idx in range(2):
            Organization.objects.create(
                name="Twin Org",
                country_code="US",
                business_contact_name=f"Biz {idx}",
                business_contact_email=f"biz{idx}@example.com",
                pr_marketing_contact_name=f"PR {idx}",
                pr_marketing_contact_email=f"pr{idx}@example.com",
                technical_contact_name=f"Tech {idx}",
                technical_contact_email=f"tech{idx}@example.com",
                website=f"https://example{idx}.com",
                website_logo=f"https://example{idx}.com/logo.png",
            )

        dataset = Dataset(headers=["organization_name"])
        dataset.append(["twin org"])

        resource = OrganizationMembershipCSVImportResource(
            membership_type=membership_type,
            actor_username="alex",
        )
        resource.before_import(dataset)

        decision, reason = attrgetter("decision", "reason")(resource._decision_for_row(dataset.dict[0]))
        self.assertEqual(decision, "SKIP")
        self.assertIn("Ambiguous organization name", reason)

    def test_skipped_rows_are_listed_for_download_with_the_reason(self) -> None:
        membership_type = self._membership_type(code="silver", category_id="sponsorship")
        acme = Organization.objects.create(name="Acme", business_contact_email="biz@example.com")
        unknown = str(acme.pk + 1000)
        rows = [
            # id, name, start, end, skip reason ("" when imported)
            ("", "", "", "", "Missing organization identifier"),
            ("acme", "", "", "", "Invalid organization ID"),
            (unknown, "", "", "", "Organization not found"),
            ("", "Globex", "", "", "Organization not found"),
            (str(acme.pk), "", "soon", "", "This isn't a date."),
            (str(acme.pk), "", "", "01/11/2026", "Jan 11 or Nov 1? Write the date as 2026-11-01."),
            (str(acme.pk), "", "2024-01-02", "2024-01-02", "Membership end date must be after start date"),
            # An ID that does not help falls back to the name.
            ("acme", "ACME", "", "", ""),
            (unknown, "Acme", "", "", ""),
        ]
        dataset = Dataset(headers=["organization_id", "organization_name", "Start date", "End date"])
        for row in rows:
            dataset.append(list(row[:4]))

        result = OrganizationMembershipCSVImportResource(
            membership_type=membership_type, actor_username="alex"
        ).import_data(dataset, dry_run=True)

        skipped = {
            int(item["row_number"]): item["skip_reason"]
            for item in csv.DictReader(io.StringIO(result.unmatched_csv_content))
        }
        self.assertEqual(skipped, {number: row[4] for number, row in enumerate(rows, start=1) if row[4]})
        self.assertEqual(result.totals["new"], 2)

    def test_a_file_that_names_no_organization_column_is_refused(self) -> None:
        dataset = Dataset(headers=["Company", "Start date"])
        dataset.append(["Acme", "2024-01-02"])

        result = OrganizationMembershipCSVImportResource(
            membership_type=self._membership_type(code="silver", category_id="sponsorship"), actor_username="alex"
        ).import_data(dataset, dry_run=True)

        [error] = result.base_errors
        self.assertEqual(str(error.error), "CSV must include organization_id and/or organization_name columns")

    def test_decision_skips_active_same_type_membership_when_option_enabled(self) -> None:
        membership_type = self._membership_type(code="active-skip", category_id="sponsorship")

        org = Organization.objects.create(
            name="Active Membership Org",
            country_code="US",
            business_contact_name="Biz",
            business_contact_email="biz@example.com",
            pr_marketing_contact_name="PR",
            pr_marketing_contact_email="pr@example.com",
            technical_contact_name="Tech",
            technical_contact_email="tech@example.com",
            website="https://example.com",
            website_logo="https://example.com/logo.png",
        )
        Membership.objects.create(
            target_organization=org,
            membership_type=membership_type,
            expires_at=timezone.now().astimezone(datetime.UTC) + datetime.timedelta(days=30),
        )

        dataset = Dataset(headers=["organization_id", "committee_notes"])
        dataset.append([str(org.pk), "Imported by committee"])

        resource = OrganizationMembershipCSVImportResource(
            membership_type=membership_type,
            actor_username="alex",
            skip_existing_active_membership=True,
        )
        resource.before_import(dataset)

        decision, reason = attrgetter("decision", "reason")(resource._decision_for_row(dataset.dict[0]))

        self.assertEqual(decision, "SKIP")
        self.assertEqual(reason, "Skipped due to active membership")

    def test_confirm_replaces_within_category_and_default_expiry_uses_import_time_not_start_date(self) -> None:
        silver = self._membership_type(code="silver", category_id="sponsorship")
        gold = self._membership_type(code="gold", category_id="sponsorship")

        org = Organization.objects.create(
            name="Acme",
            country_code="US",
            business_contact_name="Biz",
            business_contact_email="biz@example.com",
            pr_marketing_contact_name="PR",
            pr_marketing_contact_email="pr@example.com",
            technical_contact_name="Tech",
            technical_contact_email="tech@example.com",
            website="https://example.com",
            website_logo="https://example.com/logo.png",
        )

        Membership.objects.create(
            target_organization=org,
            membership_type=silver,
            expires_at=timezone.now().astimezone(datetime.UTC) - datetime.timedelta(days=1),
        )

        dataset = Dataset(headers=["organization_id", "membership_start_date"])
        dataset.append([str(org.pk), "2020-01-02"])

        resource = OrganizationMembershipCSVImportResource(
            membership_type=gold,
            actor_username="alex",
        )

        lower_approved_at = timezone.now().astimezone(datetime.UTC)
        resource.import_data(dataset, dry_run=False, raise_errors=True)
        upper_approved_at = timezone.now().astimezone(datetime.UTC)

        memberships = Membership.objects.filter(target_organization=org)
        self.assertEqual(memberships.count(), 1)
        imported = memberships.get()
        self.assertEqual(imported.membership_type, gold)
        self.assertEqual(imported.created_at, datetime.datetime(2020, 1, 2, 0, 0, 0, tzinfo=datetime.UTC))
        self.assertIsNotNone(imported.expires_at)
        imported_expires_at = imported.expires_at
        assert imported_expires_at is not None

        expected_lower = MembershipLog.expiry_for_approval_at(approved_at=lower_approved_at)
        expected_upper = MembershipLog.expiry_for_approval_at(approved_at=upper_approved_at)
        self.assertTrue(imported_expires_at >= expected_lower)
        self.assertTrue(imported_expires_at <= expected_upper)

        self.assertTrue(
            MembershipLog.objects.filter(
                action=MembershipLog.Action.approved,
                membership_type=gold,
                target_organization=org,
                actor_username="alex",
            ).exists()
        )

    def test_confirm_tier_change_extends_from_active_term_in_category(self) -> None:
        silver = self._membership_type(code="silver", category_id="sponsorship")
        gold = self._membership_type(code="gold", category_id="sponsorship")
        org = Organization.objects.create(
            name="Tier Change Org",
            country_code="US",
            business_contact_name="Biz",
            business_contact_email="biz@example.com",
            pr_marketing_contact_name="PR",
            pr_marketing_contact_email="pr@example.com",
            technical_contact_name="Tech",
            technical_contact_email="tech@example.com",
            website="https://example.com",
            website_logo="https://example.com/logo.png",
        )
        silver_expires_at = timezone.now().astimezone(datetime.UTC) + datetime.timedelta(days=30)
        Membership.objects.create(target_organization=org, membership_type=silver, expires_at=silver_expires_at)

        dataset = Dataset(headers=["organization_id"])
        dataset.append([str(org.pk)])
        OrganizationMembershipCSVImportResource(membership_type=gold, actor_username="alex").import_data(
            dataset, dry_run=False, raise_errors=True
        )

        # Imports keep the paid-up time of another tier in the category; UI approvals only extend the same tier.
        imported = Membership.objects.get(target_organization=org)
        self.assertEqual(imported.membership_type, gold)
        self.assertEqual(
            imported.expires_at,
            MembershipLog.expiry_for_approval_at(approved_at=timezone.now(), previous_expires_at=silver_expires_at),
        )

    def test_confirm_does_not_require_representative_agreements_or_directory_lookup(self) -> None:
        membership_type = self._membership_type(code="gold", category_id="sponsorship")
        org = Organization.objects.create(
            name="Unsigned Rep Org",
            representative="bob",
            country_code="US",
            business_contact_name="Biz",
            business_contact_email="biz@example.com",
            pr_marketing_contact_name="PR",
            pr_marketing_contact_email="pr@example.com",
            technical_contact_name="Tech",
            technical_contact_email="tech@example.com",
            website="https://example.com",
            website_logo="https://example.com/logo.png",
        )
        dataset = Dataset(headers=["organization_id"])
        dataset.append([str(org.pk)])

        with (
            patch("core.membership_request_workflow.missing_required_agreements_for_user_in_group", return_value=["coc"]),
            patch("core.freeipa.user.FreeIPAUser.get", return_value=None),
        ):
            result = OrganizationMembershipCSVImportResource(
                membership_type=membership_type, actor_username="alex"
            ).import_data(dataset, dry_run=False, raise_errors=True)

        self.assertEqual(result.totals["new"], 1)
        self.assertTrue(Membership.objects.filter(target_organization=org, membership_type=membership_type).exists())

    def test_confirm_creates_committee_note_on_created_membership_request_and_sends_no_email(self) -> None:
        membership_type = self._membership_type(code="platinum", category_id="sponsorship")

        org = Organization.objects.create(
            name="Org Notes",
            country_code="US",
            business_contact_name="Biz",
            business_contact_email="biz@example.com",
            pr_marketing_contact_name="PR",
            pr_marketing_contact_email="pr@example.com",
            technical_contact_name="Tech",
            technical_contact_email="tech@example.com",
            website="https://example.com",
            website_logo="https://example.com/logo.png",
        )

        dataset = Dataset(headers=["organization_id", "committee_notes"])
        dataset.append([str(org.pk), "Imported by committee"])

        resource = OrganizationMembershipCSVImportResource(
            membership_type=membership_type,
            actor_username="alex",
        )
        resource.import_data(dataset, dry_run=False, raise_errors=True)

        membership_request = MembershipRequest.objects.filter(
            requested_organization=org,
            membership_type=membership_type,
            status=MembershipRequest.Status.approved,
            decided_by_username="alex",
        ).first()
        self.assertIsNotNone(membership_request)
        assert membership_request is not None

        self.assertTrue(
            Note.objects.filter(
                membership_request=membership_request,
                username="alex",
                content="[Import] Imported by committee",
            ).exists()
        )
        self.assertEqual(Email.objects.count(), 0)

    def test_confirm_import_schedules_representative_sync_on_commit(self) -> None:
        old_membership_type = self._membership_type(code="silver", category_id="sponsorship")
        membership_type = self._membership_type(code="gold", category_id="sponsorship")

        org = Organization.objects.create(
            name="Org Sync",
            representative="bob",
            country_code="US",
            business_contact_name="Biz",
            business_contact_email="biz@example.com",
            pr_marketing_contact_name="PR",
            pr_marketing_contact_email="pr@example.com",
            technical_contact_name="Tech",
            technical_contact_email="tech@example.com",
            website="https://example.com",
            website_logo="https://example.com/logo.png",
        )
        Membership.objects.create(
            target_organization=org,
            membership_type=old_membership_type,
            expires_at=timezone.now().astimezone(datetime.UTC) + datetime.timedelta(days=30),
        )

        dataset = Dataset(headers=["organization_id"])
        dataset.append([str(org.pk)])

        resource = OrganizationMembershipCSVImportResource(
            membership_type=membership_type,
            actor_username="alex",
        )

        with patch(
            "core.membership_request_workflow.sync_organization_representative_membership_groups"
        ) as sync_helper:
            with self.captureOnCommitCallbacks(execute=False) as callbacks:
                resource.import_data(dataset, dry_run=False, raise_errors=True)

            self.assertGreaterEqual(len(callbacks), 1)
            sync_helper.assert_not_called()
            for callback in callbacks:
                callback()

        membership_request = MembershipRequest.objects.get(
            requested_organization=org,
            membership_type=membership_type,
            status=MembershipRequest.Status.approved,
        )
        sync_helper.assert_called_once_with(
            representative_username="bob",
            group_cns=("almalinux-gold",),
            old_group_cn_to_remove="almalinux-silver",
            membership_request_id=membership_request.pk,
            log_prefix="grant_direct_membership",
        )
        self.assertEqual(Email.objects.count(), 0)

    def test_confirm_import_same_group_replacement_skips_old_group_cleanup(self) -> None:
        old_membership_type = self._membership_type(code="legacy-shared", category_id="sponsorship")
        membership_type = self._membership_type(code="modern-shared", category_id="sponsorship")
        old_membership_type.group_cn = "almalinux-shared-sponsor"
        old_membership_type.save(update_fields=["group_cn"])
        membership_type.group_cn = "almalinux-shared-sponsor"
        membership_type.save(update_fields=["group_cn"])

        org = Organization.objects.create(
            name="Org Shared Group",
            representative="bob",
            country_code="US",
            business_contact_name="Biz",
            business_contact_email="biz@example.com",
            pr_marketing_contact_name="PR",
            pr_marketing_contact_email="pr@example.com",
            technical_contact_name="Tech",
            technical_contact_email="tech@example.com",
            website="https://example.com",
            website_logo="https://example.com/logo.png",
        )
        Membership.objects.create(
            target_organization=org,
            membership_type=old_membership_type,
            expires_at=timezone.now().astimezone(datetime.UTC) + datetime.timedelta(days=30),
        )

        dataset = Dataset(headers=["organization_id"])
        dataset.append([str(org.pk)])

        resource = OrganizationMembershipCSVImportResource(
            membership_type=membership_type,
            actor_username="alex",
        )

        with patch(
            "core.membership_request_workflow.sync_organization_representative_membership_groups"
        ) as sync_helper:
            with self.captureOnCommitCallbacks(execute=False) as callbacks:
                resource.import_data(dataset, dry_run=False, raise_errors=True)

            self.assertGreaterEqual(len(callbacks), 1)
            for callback in callbacks:
                callback()

        membership_request = MembershipRequest.objects.get(
            requested_organization=org,
            membership_type=membership_type,
            status=MembershipRequest.Status.approved,
        )
        sync_helper.assert_called_once_with(
            representative_username="bob",
            group_cns=("almalinux-shared-sponsor",),
            old_group_cn_to_remove=None,
            membership_request_id=membership_request.pk,
            log_prefix="grant_direct_membership",
        )

    def test_preview_import_does_not_schedule_representative_sync(self) -> None:
        membership_type = self._membership_type(code="previewsync", category_id="sponsorship")
        org = Organization.objects.create(
            name="Preview Sync Org",
            representative="bob",
            country_code="US",
            business_contact_name="Biz",
            business_contact_email="biz@example.com",
            pr_marketing_contact_name="PR",
            pr_marketing_contact_email="pr@example.com",
            technical_contact_name="Tech",
            technical_contact_email="tech@example.com",
            website="https://example.com",
            website_logo="https://example.com/logo.png",
        )

        dataset = Dataset(headers=["organization_id"])
        dataset.append([str(org.pk)])

        resource = OrganizationMembershipCSVImportResource(
            membership_type=membership_type,
            actor_username="alex",
        )

        with patch(
            "core.membership_request_workflow.sync_organization_representative_membership_groups"
        ) as sync_helper:
            with self.captureOnCommitCallbacks(execute=False) as callbacks:
                result = resource.import_data(dataset, dry_run=True, raise_errors=True)

        self.assertEqual(result.totals["new"], 1)
        self.assertEqual(callbacks, [])
        sync_helper.assert_not_called()
        self.assertFalse(
            MembershipRequest.objects.filter(
                requested_organization=org,
                membership_type=membership_type,
            ).exists()
        )
        self.assertFalse(
            Membership.objects.filter(
                target_organization=org,
                membership_type=membership_type,
            ).exists()
        )

    def test_import_data_generates_per_run_batch_id_and_emits_ops07_batch_event(self) -> None:
        membership_type = self._membership_type(code="batchaudit", category_id="sponsorship")

        first_org = Organization.objects.create(
            name="Batch Org One",
            country_code="US",
            business_contact_name="Biz One",
            business_contact_email="biz1@example.com",
            pr_marketing_contact_name="PR One",
            pr_marketing_contact_email="pr1@example.com",
            technical_contact_name="Tech One",
            technical_contact_email="tech1@example.com",
            website="https://batch-one.example.com",
            website_logo="https://batch-one.example.com/logo.png",
        )
        second_org = Organization.objects.create(
            name="Batch Org Two",
            country_code="US",
            business_contact_name="Biz Two",
            business_contact_email="biz2@example.com",
            pr_marketing_contact_name="PR Two",
            pr_marketing_contact_email="pr2@example.com",
            technical_contact_name="Tech Two",
            technical_contact_email="tech2@example.com",
            website="https://batch-two.example.com",
            website_logo="https://batch-two.example.com/logo.png",
        )

        first_dataset = Dataset(headers=["organization_id", "organization_name"])
        first_dataset.append([str(first_org.pk), first_org.name])

        second_dataset = Dataset(headers=["organization_id", "organization_name"])
        second_dataset.append([str(second_org.pk), second_org.name])

        with patch("core.organization_membership_csv_import.logger.info") as logger_info:
            first_preview_resource = OrganizationMembershipCSVImportResource(
                membership_type=membership_type,
                actor_username="alex",
            )
            first_preview_result = first_preview_resource.import_data(first_dataset, dry_run=True, raise_errors=True)

            first_resource = OrganizationMembershipCSVImportResource(
                membership_type=membership_type,
                actor_username="alex",
            )
            first_result = first_resource.import_data(first_dataset, dry_run=False, raise_errors=True)

            second_preview_resource = OrganizationMembershipCSVImportResource(
                membership_type=membership_type,
                actor_username="alex",
            )
            second_preview_result = second_preview_resource.import_data(second_dataset, dry_run=True, raise_errors=True)

            second_resource = OrganizationMembershipCSVImportResource(
                membership_type=membership_type,
                actor_username="alex",
            )
            second_result = second_resource.import_data(second_dataset, dry_run=False, raise_errors=True)

        self.assertEqual(first_preview_result.totals["error"], 0)
        self.assertEqual(second_preview_result.totals["error"], 0)
        self.assertEqual(first_result.totals["error"], 0)
        self.assertEqual(second_result.totals["error"], 0)

        batch_calls = [
            call
            for call in logger_info.call_args_list
            if call.args and "event=astra.membership.csv_import.batch_applied" in str(call.args[0])
        ]

        self.assertEqual(len(batch_calls), 2)
        batch_messages = [str(call.args[0]) for call in batch_calls]
        first_batch = uuid.UUID(batch_messages[0].split("batch_id=", 1)[1].split(" ", 1)[0])
        second_batch = uuid.UUID(batch_messages[1].split("batch_id=", 1)[1].split(" ", 1)[0])
        self.assertNotEqual(first_batch, second_batch)

        for message in batch_messages:
            self.assertIn("component=membership", message)
            self.assertIn("outcome=applied", message)
            self.assertIn("correlation_id=", message)
            self.assertIn("rows_total=1", message)
            self.assertIn("rows_applied=1", message)
            self.assertIn("rows_failed=0", message)

        required_extra_keys = {
            "event",
            "component",
            "outcome",
            "batch_id",
            "rows_total",
            "rows_applied",
            "rows_failed",
            "correlation_id",
        }
        for batch_call in batch_calls:
            extra = batch_call.kwargs["extra"]
            self.assertEqual(set(extra.keys()), required_extra_keys)
            self.assertEqual(extra["event"], "astra.membership.csv_import.batch_applied")
            self.assertEqual(extra["component"], "membership")
            self.assertEqual(extra["outcome"], "applied")
            self.assertEqual(extra["rows_total"], 1)
            self.assertEqual(extra["rows_applied"], 1)
            self.assertEqual(extra["rows_failed"], 0)
            self.assertEqual(str(extra["batch_id"]), str(extra["correlation_id"]))

        first_logs = MembershipLog.objects.filter(target_organization=first_org)
        second_logs = MembershipLog.objects.filter(target_organization=second_org)
        self.assertTrue(first_logs.exists())
        self.assertTrue(second_logs.exists())
        self.assertEqual(set(first_logs.values_list("import_batch_id", flat=True)), {first_batch})
        self.assertEqual(set(second_logs.values_list("import_batch_id", flat=True)), {second_batch})

    def test_confirm_does_not_create_placeholder_organizations(self) -> None:
        membership_type = self._membership_type(code="nodummyorg", category_id="sponsorship")
        org = Organization.objects.create(
            name="No Placeholder Org",
            country_code="US",
            business_contact_name="Biz",
            business_contact_email="biz@example.com",
            pr_marketing_contact_name="PR",
            pr_marketing_contact_email="pr@example.com",
            technical_contact_name="Tech",
            technical_contact_email="tech@example.com",
            website="https://example.com",
            website_logo="https://example.com/logo.png",
        )

        before_count = Organization.objects.count()

        dataset = Dataset(headers=["organization_id"])
        dataset.append([str(org.pk)])

        resource = OrganizationMembershipCSVImportResource(
            membership_type=membership_type,
            actor_username="alex",
        )
        result = resource.import_data(dataset, dry_run=False, raise_errors=True)

        self.assertEqual(result.totals["new"], 1)
        self.assertEqual(Organization.objects.count(), before_count)
        self.assertFalse(Organization.objects.filter(name="").exists())


class OrganizationMembershipCSVImportAdminFlowTests(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        super().setUpTestData()
        ensure_core_categories()
        ensure_email_templates()

    def _membership_type(self, *, code: str = "gold") -> MembershipType:
        from core.models import MembershipTypeCategory

        MembershipTypeCategory.objects.filter(pk="sponsorship").update(is_organization=True)
        membership_type, _ = MembershipType.objects.update_or_create(
            code=code,
            defaults={
                "name": code.title(),
                "group_cn": f"almalinux-{code}",
                "category_id": "sponsorship",
                "enabled": True,
                "sort_order": 0,
            },
        )
        return membership_type

    def test_admin_import_formats_csv_only(self) -> None:
        site = AdminSite()
        admin_instance = OrganizationMembershipCSVImportLinkAdmin(OrganizationMembershipCSVImportLink, site)

        self.assertEqual(admin_instance.get_import_formats(), [SniffedCSV])

    def test_preview_confirm_and_unmatched_download(self) -> None:
        membership_type = self._membership_type(code="gold")
        org = Organization.objects.create(
            name="Known Org",
            country_code="US",
            business_contact_name="Biz",
            business_contact_email="biz@example.com",
            pr_marketing_contact_name="PR",
            pr_marketing_contact_email="pr@example.com",
            technical_contact_name="Tech",
            technical_contact_email="tech@example.com",
            website="https://example.com",
            website_logo="https://example.com/logo.png",
        )

        login_as_freeipa(self.client, "alex")
        admin_user = FreeIPAUser(
            "alex",
            {
                "uid": ["alex"],
                "mail": ["alex@example.org"],
                "memberof_group": ["admins"],
            },
        )

        csv_buffer = io.StringIO()
        csv_buffer.write("organization_id,organization_name,membership_start_date,committee_notes\n")
        csv_buffer.write(f"{org.pk},Known Org,2024-01-02,Known row\n")
        csv_buffer.write("999999,Missing Org,2024-01-02,Missing row\n")
        uploaded = SimpleUploadedFile(
            "organization-memberships.csv",
            csv_buffer.getvalue().encode("utf-8"),
            content_type="text/csv",
        )

        with patch_freeipa_users(admin_user):
            preview = self.client.post(
                reverse("admin:core_organizationmembershipcsvimportlink_import"),
                data={
                    "resource": "0",
                    "format": "0",
                    "membership_type": membership_type.code,
                    "import_file": uploaded,
                },
                follow=False,
            )

        self.assertEqual(preview.status_code, 200)
        self.assertContains(preview, "Matches")
        self.assertContains(preview, "Not imported")

        confirm_form = preview.context.get("confirm_form")
        self.assertIsNotNone(confirm_form)
        assert confirm_form is not None
        self.assertIn("unmatched_download_url", preview.context)
        self.assertIsNotNone(preview.context.get("matches"))
        self.assertIsNotNone(preview.context.get("skipped"))
        unmatched_download_url = preview.context.get("unmatched_download_url")
        self.assertTrue(unmatched_download_url)
        assert isinstance(unmatched_download_url, str)

        with patch_freeipa_users(admin_user):
            confirm = self.client.post(
                reverse("admin:core_organizationmembershipcsvimportlink_process_import"),
                data=dict(confirm_form.initial),
                follow=False,
            )
        self.assertEqual(confirm.status_code, 302)

        imported_membership = Membership.objects.get(target_organization=org)
        self.assertEqual(imported_membership.membership_type, membership_type)
        self.assertEqual(Email.objects.count(), 0)

        with patch_freeipa_users(admin_user):
            unmatched_download = self.client.get(unmatched_download_url)
        self.assertEqual(unmatched_download.status_code, 200)
        decoded = unmatched_download.content.decode("utf-8")
        self.assertIn("Missing Org", decoded)
        self.assertIn("Organization not found", decoded)

    def test_preview_shows_the_term_as_saved_and_refuses_unclear_dates(self) -> None:
        silver = self._membership_type(code="silver")
        gold = self._membership_type(code="gold")
        names = ("New", "Backdated", "Changing", "Ambiguous")
        organizations = {
            name: Organization.objects.create(name=name, business_contact_email="biz@example.com") for name in names
        }
        # A tier change keeps the running term's start and adds to its expiry.
        Membership.objects.create(
            target_organization=organizations["Changing"],
            membership_type=silver,
            created_at=datetime.datetime(2024, 5, 6, tzinfo=datetime.UTC),
            expires_at=timezone.now() + datetime.timedelta(days=30),
        )
        login_as_freeipa(self.client, "alex")
        admin_user = make_freeipa_user("alex", groups=["admins"])
        content = (
            "organization_name,membership_start_date,membership_end_date\n"
            "New,,\n"
            "Backdated,2024-01-02,25/12/2099\n"
            "Changing,,\n"
            "Ambiguous,2024-01-02,01/11/2099\n"
        )

        with patch_freeipa_users(admin_user):
            preview = self.client.post(
                reverse("admin:core_organizationmembershipcsvimportlink_import"),
                data={
                    "resource": "0",
                    "format": "0",
                    "membership_type": gold.code,
                    "import_file": SimpleUploadedFile("orgs.csv", content.encode(), content_type="text/csv"),
                },
            )
            terms = {
                row.instance.csv_organization_name: row.instance.membership_term
                for row in preview.context["result"].rows
            }
            confirm_data = dict(preview.context["confirm_form"].initial)
            confirm_data["selected_row_numbers"] = "1,2,3,4"
            self.client.post(
                reverse("admin:core_organizationmembershipcsvimportlink_process_import"), data=confirm_data
            )

        refusal = "Jan 11 or Nov 1? Write the date as 2099-11-01."
        self.assertEqual(terms["Ambiguous"], refusal)
        self.assertContains(preview, f'<td class="text-danger">{refusal}</td>', count=1, html=True)
        # The file's text stands next to it, in the skipped rows too.
        self.assertContains(preview, "<td>01/11/2099</td>", html=True)
        saved = {
            membership.target_organization.name: " to ".join(
                f"{moment:%b} {moment.day}, {moment.year}"
                for moment in (membership.created_at, membership.expires_at)
            )
            for membership in Membership.objects.all()
        }
        self.assertEqual(saved, {name: terms[name] for name in ("New", "Backdated", "Changing")})
        self.assertTrue(terms["Changing"].startswith("May 6, 2024 to "))

    def test_preview_leads_with_the_result_and_the_outcome_counts_the_refused_rows(self) -> None:
        gold = self._membership_type(code="gold")
        for name in ("Good", "Bad"):
            Organization.objects.create(name=name, business_contact_email="biz@example.com")
        login_as_freeipa(self.client, "alex")

        with patch_freeipa_users(make_freeipa_user("alex", groups=["admins"])):
            preview = self.client.post(
                reverse("admin:core_organizationmembershipcsvimportlink_import"),
                data={
                    "resource": "0",
                    "format": "0",
                    "membership_type": gold.code,
                    "import_file": SimpleUploadedFile(
                        "orgs.csv",
                        b"organization_name,membership_start_date\nGood,\nBad,31/31/2026\n",
                        content_type="text/csv",
                    ),
                },
            )
            confirmed = self.client.post(
                reverse("admin:core_organizationmembershipcsvimportlink_process_import"),
                data=dict(preview.context["confirm_form"].initial),
            )

        headers = re.findall(r"<th>(.*?)</th>", preview.content.decode())
        self.assertEqual(headers[:4], ["Organization", "In the file", "Membership", "Result"])
        for result in ("Import", "Not imported"):
            self.assertContains(preview, f">{result}</span>", count=1)
        (message,) = [str(m) for m in get_messages(confirmed.wsgi_request) if str(m).startswith("Import finished")]
        self.assertIn("1 new, 0 updated, 0 deleted and 1 skipped", message)

    def test_live_import_persists_membership_request_question_responses(self) -> None:
        membership_type = self._membership_type(code="questionresponses")
        org = Organization.objects.create(
            name="Question Org",
            country_code="US",
            business_contact_name="Biz",
            business_contact_email="biz@example.com",
            pr_marketing_contact_name="PR",
            pr_marketing_contact_email="pr@example.com",
            technical_contact_name="Tech",
            technical_contact_email="tech@example.com",
            website="https://example.com",
            website_logo="https://example.com/logo.png",
        )

        login_as_freeipa(self.client, "alex")
        admin_user = FreeIPAUser(
            "alex",
            {
                "uid": ["alex"],
                "mail": ["alex@example.org"],
                "memberof_group": ["admins"],
            },
        )

        uploaded = SimpleUploadedFile(
            "organization-memberships.csv",
            (
                "organization_id,organization_name,Sponsorship answer\n"
                f"{org.pk},{org.name},We sponsor events and docs\n"
            ).encode(),
            content_type="text/csv",
        )

        with patch_freeipa_users(admin_user):
            preview = self.client.post(
                reverse("admin:core_organizationmembershipcsvimportlink_import"),
                data={
                    "resource": "0",
                    "format": "0",
                    "membership_type": membership_type.code,
                    "import_file": uploaded,
                    "q_sponsorship_details_column": "Sponsorship answer",
                },
                follow=False,
            )

        self.assertEqual(preview.status_code, 200)
        confirm_form = preview.context.get("confirm_form")
        self.assertIsNotNone(confirm_form)
        assert confirm_form is not None

        with patch_freeipa_users(admin_user):
            confirm = self.client.post(
                reverse("admin:core_organizationmembershipcsvimportlink_process_import"),
                data=dict(confirm_form.initial),
                follow=False,
            )

        self.assertEqual(confirm.status_code, 302)

        membership_request = MembershipRequest.objects.get(
            requested_organization=org,
            membership_type=membership_type,
            status=MembershipRequest.Status.approved,
        )
        self.assertEqual(
            membership_request.responses,
            [{"Sponsorship details": "We sponsor events and docs"}],
        )

    def test_live_import_silver_auto_detects_sponsorship_details_from_question_title_header(self) -> None:
        membership_type = self._membership_type(code="silver")
        org = Organization.objects.create(
            name="Silver Question Org",
            country_code="US",
            business_contact_name="Biz",
            business_contact_email="biz@example.com",
            pr_marketing_contact_name="PR",
            pr_marketing_contact_email="pr@example.com",
            technical_contact_name="Tech",
            technical_contact_email="tech@example.com",
            website="https://example.com",
            website_logo="https://example.com/logo.png",
        )

        login_as_freeipa(self.client, "alex")
        admin_user = FreeIPAUser(
            "alex",
            {
                "uid": ["alex"],
                "mail": ["alex@example.org"],
                "memberof_group": ["admins"],
            },
        )

        uploaded = SimpleUploadedFile(
            "organization-memberships.csv",
            (
                "organization_id,organization_name,Please describe your organization's sponsorship goals and planned community participation.\n"
                f"{org.pk},{org.name},We fund infra and documentation work\n"
            ).encode(),
            content_type="text/csv",
        )

        with patch_freeipa_users(admin_user):
            preview = self.client.post(
                reverse("admin:core_organizationmembershipcsvimportlink_import"),
                data={
                    "resource": "0",
                    "format": "0",
                    "membership_type": membership_type.code,
                    "import_file": uploaded,
                },
                follow=False,
            )

        self.assertEqual(preview.status_code, 200)
        confirm_form = preview.context.get("confirm_form")
        self.assertIsNotNone(confirm_form)
        assert confirm_form is not None

        with patch_freeipa_users(admin_user):
            confirm = self.client.post(
                reverse("admin:core_organizationmembershipcsvimportlink_process_import"),
                data=dict(confirm_form.initial),
                follow=False,
            )

        self.assertEqual(confirm.status_code, 302)

        membership_request = MembershipRequest.objects.get(
            requested_organization=org,
            membership_type=membership_type,
            status=MembershipRequest.Status.approved,
        )
        self.assertEqual(
            membership_request.responses,
            [{"Sponsorship details": "We fund infra and documentation work"}],
        )

    def test_confirm_can_select_subset_of_matches(self) -> None:
        membership_type = self._membership_type(code="subset")
        org_one = Organization.objects.create(
            name="Subset One",
            country_code="US",
            business_contact_name="Biz One",
            business_contact_email="biz1@example.com",
            pr_marketing_contact_name="PR One",
            pr_marketing_contact_email="pr1@example.com",
            technical_contact_name="Tech One",
            technical_contact_email="tech1@example.com",
            website="https://subset-one.example.com",
            website_logo="https://subset-one.example.com/logo.png",
        )
        org_two = Organization.objects.create(
            name="Subset Two",
            country_code="US",
            business_contact_name="Biz Two",
            business_contact_email="biz2@example.com",
            pr_marketing_contact_name="PR Two",
            pr_marketing_contact_email="pr2@example.com",
            technical_contact_name="Tech Two",
            technical_contact_email="tech2@example.com",
            website="https://subset-two.example.com",
            website_logo="https://subset-two.example.com/logo.png",
        )

        login_as_freeipa(self.client, "alex")
        admin_user = FreeIPAUser(
            "alex",
            {
                "uid": ["alex"],
                "mail": ["alex@example.org"],
                "memberof_group": ["admins"],
            },
        )

        uploaded = SimpleUploadedFile(
            "organization-memberships.csv",
            (
                "organization_id,organization_name\n"
                f"{org_one.pk},{org_one.name}\n"
                f"{org_two.pk},{org_two.name}\n"
            ).encode(),
            content_type="text/csv",
        )

        with patch_freeipa_users(admin_user):
            preview = self.client.post(
                reverse("admin:core_organizationmembershipcsvimportlink_import"),
                data={
                    "resource": "0",
                    "format": "0",
                    "membership_type": membership_type.code,
                    "import_file": uploaded,
                },
                follow=False,
            )

        self.assertEqual(preview.status_code, 200)
        confirm_form = preview.context.get("confirm_form")
        self.assertIsNotNone(confirm_form)
        assert confirm_form is not None

        selected_all = str(confirm_form.initial.get("selected_row_numbers") or "").strip()
        self.assertTrue(selected_all)
        selected_parts = [item.strip() for item in selected_all.split(",") if item.strip()]
        self.assertGreaterEqual(len(selected_parts), 2)

        confirm_data = dict(confirm_form.initial)
        confirm_data["selected_row_numbers"] = selected_parts[0]

        with patch_freeipa_users(admin_user):
            confirm = self.client.post(
                reverse("admin:core_organizationmembershipcsvimportlink_process_import"),
                data=confirm_data,
                follow=False,
            )

        self.assertEqual(confirm.status_code, 302)
        self.assertTrue(Membership.objects.filter(target_organization=org_one, membership_type=membership_type).exists())
        self.assertFalse(Membership.objects.filter(target_organization=org_two, membership_type=membership_type).exists())
