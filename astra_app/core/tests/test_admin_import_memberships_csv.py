
import csv
import datetime
import io
import re
import uuid
from types import SimpleNamespace
from typing import override
from unittest.mock import patch

from django.conf import settings
from django.contrib.admin.sites import AdminSite
from django.contrib.messages import get_messages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone
from import_export.formats import base_formats
from tablib import Dataset

from core.admin.csv_import import MembershipCSVImportLinkAdmin
from core.freeipa.user import FreeIPAUser
from core.membership import get_valid_memberships
from core.membership_csv_import import MembershipCSVImportForm, MembershipCSVImportResource
from core.models import Membership, MembershipCSVImportLink, MembershipLog, MembershipRequest, MembershipType, Note
from core.tests.utils_test_data import (
    capture_sent_emails,
    ensure_core_categories,
    ensure_email_templates,
    ensure_membership_type,
    login_as_freeipa,
    make_freeipa_user,
    patch_freeipa_users,
)


class AdminImportMembershipsCSVTests(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        super().setUpTestData()
        ensure_core_categories()
        ensure_email_templates()

    @override
    def setUp(self) -> None:
        super().setUp()
        # Absent a test's own users: no FAS agreements, an empty directory, and no one found by email.
        self.enterContext(patch("core.freeipa.agreement.FreeIPAFASAgreement.all", return_value=[]))
        self.enterContext(patch("core.freeipa.user.FreeIPAUser.all", return_value=[]))
        self.enterContext(patch("core.freeipa.user.FreeIPAUser.find_usernames_by_email", return_value=[]))

    def test_dry_run_does_not_apply_changes(self) -> None:
        ensure_membership_type("individual")

        login_as_freeipa(self.client, "alex")

        csv_content = (
            b"Name,Email,Active Member,Membership Start Date,Membership Type,Committee Notes,Why?\n"
            b"Alice,alice@example.org,Active Member,2024-01-02,individual,Imported note,Because\n"
        )
        uploaded = SimpleUploadedFile("members.csv", csv_content, content_type="text/csv")

        admin_user = FreeIPAUser(
            "alex",
            {
                "uid": ["alex"],
                "mail": ["alex@example.org"],
                "memberof_group": ["admins"],
            },
        )
        alice_user = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.org"],
                "memberof_group": [],
            },
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[admin_user, alice_user]),
            patch_freeipa_users(admin_user, alice_user),
        ):
            url = reverse("admin:core_membershipcsvimportlink_import")
            resp = self.client.post(
                url,
                data={
                    "resource": "0",
                    "format": "0",
                    "membership_type": "individual",
                    "import_file": uploaded,
                },
                follow=False,
            )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(MembershipLog.objects.count(), 0)
        self.assertEqual(Membership.objects.count(), 0)
        self.assertEqual(MembershipRequest.objects.count(), 0)
        self.assertEqual(Note.objects.count(), 0)

    def test_import_data_generates_per_run_batch_id_and_emits_ops07_batch_event(self) -> None:
        ensure_membership_type("individual")

        membership_type = MembershipType.objects.get(code="individual")

        admin_user = FreeIPAUser(
            "alex",
            {
                "uid": ["alex"],
                "mail": ["alex@example.org"],
                "memberof_group": ["admins"],
            },
        )
        alice_user = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.org"],
                "memberof_group": [],
            },
        )
        bob_user = FreeIPAUser(
            "bob",
            {
                "uid": ["bob"],
                "mail": ["bob@example.org"],
                "memberof_group": [],
            },
        )

        first_dataset = Dataset(headers=["Email", "Active Member", "Membership Start Date", "Membership Type"])
        first_dataset.append(["alice@example.org", "Active Member", "2024-01-02", "individual"])

        second_dataset = Dataset(headers=["Email", "Active Member", "Membership Start Date", "Membership Type"])
        second_dataset.append(["bob@example.org", "Active Member", "2024-01-03", "individual"])

        with (
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[admin_user, alice_user, bob_user]),
            patch_freeipa_users(admin_user, alice_user, bob_user),
            patch("core.membership_csv_import.missing_required_agreements_for_user_in_group", return_value=[]),
            patch.object(FreeIPAUser, "add_to_group", autospec=True),
            patch("core.membership_csv_import.logger.info") as logger_info,
        ):
            first_preview_resource = MembershipCSVImportResource(
                membership_type=membership_type,
                actor_username="alex",
            )
            first_preview_result = first_preview_resource.import_data(first_dataset, dry_run=True, raise_errors=True)

            first_resource = MembershipCSVImportResource(
                membership_type=membership_type,
                actor_username="alex",
            )
            first_result = first_resource.import_data(first_dataset, dry_run=False, raise_errors=True)

            second_preview_resource = MembershipCSVImportResource(
                membership_type=membership_type,
                actor_username="alex",
            )
            second_preview_result = second_preview_resource.import_data(second_dataset, dry_run=True, raise_errors=True)

            second_resource = MembershipCSVImportResource(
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

        alice_logs = MembershipLog.objects.filter(target_username="alice").exclude(action=MembershipLog.Action.terminated)
        bob_logs = MembershipLog.objects.filter(target_username="bob").exclude(action=MembershipLog.Action.terminated)
        self.assertTrue(alice_logs.exists())
        self.assertTrue(bob_logs.exists())
        self.assertEqual(set(alice_logs.values_list("import_batch_id", flat=True)), {first_batch})
        self.assertEqual(set(bob_logs.values_list("import_batch_id", flat=True)), {second_batch})

    def test_import_form_membership_type_orders_by_category_then_sort(self) -> None:
        from core.models import MembershipTypeCategory

        MembershipTypeCategory.objects.filter(pk="individual").update(is_individual=True, sort_order=0)
        MembershipTypeCategory.objects.filter(pk="mirror").update(is_individual=True, sort_order=1)
        MembershipTypeCategory.objects.filter(pk="sponsorship").update(is_individual=False, is_organization=True, sort_order=2)

        ensure_membership_type("individual")
        ensure_membership_type("mirror")
        MembershipType.objects.update_or_create(
            code="mirror_plus",
            defaults={
                "name": "Mirror Plus",
                "group_cn": "almalinux-mirror-plus",
                "category_id": "mirror",
                "sort_order": 1,
                "enabled": True,
            },
        )
        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver",
                "category_id": "sponsorship",
                "sort_order": 1,
                "enabled": True,
            },
        )
        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold",
                "category_id": "sponsorship",
                "sort_order": 2,
                "enabled": True,
            },
        )

        form = MembershipCSVImportForm(
            formats=[base_formats.CSV],
            resources=[MembershipCSVImportResource],
        )
        codes = list(form.fields["membership_type"].queryset.values_list("code", flat=True))
        self.assertLess(codes.index("individual"), codes.index("mirror"))
        self.assertLess(codes.index("mirror"), codes.index("mirror_plus"))
        self.assertNotIn("silver", codes)
        self.assertNotIn("gold", codes)

    def test_get_confirm_form_initial_preserves_skip_existing_active_membership(self) -> None:
        membership_type, _ = MembershipType.objects.update_or_create(
            code="transport",
            defaults={
                "name": "Transport",
                "group_cn": "almalinux-transport",
                "category_id": "individual",
                "enabled": True,
                "sort_order": 0,
            },
        )

        site = AdminSite()
        admin_instance = MembershipCSVImportLinkAdmin(MembershipCSVImportLink, site)
        request = RequestFactory().post("/admin/core/membershipcsvimportlink/import/")
        request.user = SimpleNamespace(get_username=lambda: "alex")

        initial = admin_instance.get_confirm_form_initial(
            request,
            SimpleNamespace(
                cleaned_data={
                    "import_file": SimpleNamespace(
                        tmp_storage_name="membership-import.tmp",
                        name="membership-import.csv",
                    ),
                    "format": 0,
                    "membership_type": membership_type,
                    "skip_existing_active_membership": True,
                }
            ),
        )

        self.assertEqual(initial["membership_type"], membership_type.pk)
        self.assertIs(initial["skip_existing_active_membership"], True)

    def test_import_page_includes_format_field(self) -> None:
        login_as_freeipa(self.client, "alex")

        admin_user = FreeIPAUser(
            "alex",
            {
                "uid": ["alex"],
                "mail": ["alex@example.org"],
                "memberof_group": ["admins"],
            },
        )

        with patch_freeipa_users(admin_user):
            url = reverse("admin:core_membershipcsvimportlink_import")
            resp = self.client.get(url)

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'name="format"')

    def test_live_import_creates_membership_and_unmatched_export(self) -> None:
        ensure_membership_type("individual")

        login_as_freeipa(self.client, "alex")

        csv_content = (
            b"Name,Email,Active Member,Membership Start Date,Membership Type,Committee Notes,Why?\n"
            b"Alice,alice@example.org,Active Member,2024-01-02,individual,Imported note,Because\n"
            b"Bob,bob@example.org,Active Member,2024-01-02,individual,,\n"
        )
        uploaded = SimpleUploadedFile("members.csv", csv_content, content_type="text/csv")

        admin_user = FreeIPAUser(
            "alex",
            {
                "uid": ["alex"],
                "mail": ["alex@example.org"],
                "memberof_group": ["admins"],
            },
        )
        alice_user = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.org"],
                "memberof_group": [],
            },
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[admin_user, alice_user]),
            patch_freeipa_users(admin_user, alice_user),
            patch("core.membership_csv_import.missing_required_agreements_for_user_in_group", return_value=[]),
            patch.object(FreeIPAUser, "add_to_group", autospec=True),
        ):
            import_url = reverse("admin:core_membershipcsvimportlink_import")
            preview_resp = self.client.post(
                import_url,
                data={
                    "resource": "0",
                    "format": "0",
                    "membership_type": "individual",
                    "import_file": uploaded,
                    # Map the membership question to a specific CSV column.
                    "q_contributions_column": "Why?",
                },
                follow=False,
            )

            self.assertEqual(preview_resp.status_code, 200)
            confirm_form = preview_resp.context.get("confirm_form")
            self.assertIsNotNone(confirm_form)
            self.assertIsNotNone(preview_resp.context.get("matches"))
            self.assertIsNotNone(preview_resp.context.get("skipped"))

            # Unmatched export should be available already during the preview step.
            download_url = preview_resp.context.get("unmatched_download_url")
            self.assertTrue(download_url)

            process_url = reverse("admin:core_membershipcsvimportlink_process_import")
            confirm_data = dict(confirm_form.initial)
            confirm_data["membership_type"] = "individual"
            with self.captureOnCommitCallbacks(execute=True):
                resp = self.client.post(process_url, data=confirm_data, follow=False)

        self.assertEqual(resp.status_code, 302)

        # Membership created via log re-save using the provided start date.
        membership = Membership.objects.get(target_username="alice", membership_type_id="individual")
        expected_start = datetime.datetime(2024, 1, 2, 0, 0, 0, tzinfo=datetime.UTC)
        self.assertEqual(membership.created_at, expected_start)

        # Request responses captured.
        req = MembershipRequest.objects.get(requested_username="alice", membership_type_id="individual")
        self.assertEqual(req.responses, [{"Contributions": "Because"}])

        # Committee note stored on the membership request.
        self.assertTrue(
            Note.objects.filter(
                membership_request=req,
                username="alex",
                content="[Import] Imported note",
            ).exists()
        )

        with patch_freeipa_users(admin_user, alice_user):
            download_resp = self.client.get(download_url)
        self.assertEqual(download_resp.status_code, 200)

        decoded = download_resp.content.decode("utf-8")
        self.assertIn("bob@example.org", decoded)

        reader = csv.DictReader(io.StringIO(decoded))
        self.assertEqual(
            reader.fieldnames,
            [
                "Name",
                "Email",
                "Active Member",
                "Membership Start Date",
                "Membership Type",
                "Committee Notes",
                "Why?",
                "reason",
            ],
        )

        rows = list(reader)
        self.assertEqual(len(rows), 1)

    def test_preview_includes_stats_and_grouped_rows(self) -> None:
        ensure_membership_type("individual")

        login_as_freeipa(self.client, "alex")

        csv_content = (
            b"Name,Email,Active Member,Membership Start Date,Membership Type\n"
            b"Alice,ALICE@EXAMPLE.ORG,Active Member,2024-01-02,individual\n"
            b"Bob,bob@example.org,Active Member,2024-01-02,individual\n"
        )
        uploaded = SimpleUploadedFile("members.csv", csv_content, content_type="text/csv")

        admin_user = FreeIPAUser(
            "alex",
            {
                "uid": ["alex"],
                "mail": ["alex@example.org"],
                "memberof_group": ["admins"],
            },
        )
        alice_user = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["Alice@Example.ORG"],
                "memberof_group": [],
            },
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[admin_user, alice_user]),
            patch_freeipa_users(admin_user, alice_user),
        ):
            url = reverse("admin:core_membershipcsvimportlink_import")
            resp = self.client.post(
                url,
                data={
                    "resource": "0",
                    "format": "0",
                    "membership_type": "individual",
                    "import_file": uploaded,
                },
                follow=False,
            )

        self.assertEqual(resp.status_code, 200)

        csv_stats = resp.context.get("csv_stats")
        self.assertIsInstance(csv_stats, dict)
        assert isinstance(csv_stats, dict)
        self.assertEqual(csv_stats.get("total_records"), 2)
        self.assertEqual(csv_stats.get("matched_by_email"), 1)
        self.assertEqual(csv_stats.get("matched_total"), 1)
        self.assertEqual(csv_stats.get("matched_total_percent"), 50.0)

        self.assertEqual(len(resp.context["matches"]), 1)
        self.assertEqual(len(resp.context["skipped"]), 1)

    def test_preview_can_match_private_profile_by_name_when_enabled(self) -> None:
        ensure_membership_type("individual")

        login_as_freeipa(self.client, "alex")

        csv_content = (
            b"Name,Email,Active Member,Membership Start Date,Membership Type\n"
            b"Bob Example,bob@unknown.example.org,Active Member,2024-01-02,individual\n"
        )
        uploaded = SimpleUploadedFile("members.csv", csv_content, content_type="text/csv")

        admin_user = FreeIPAUser(
            "alex",
            {
                "uid": ["alex"],
                "mail": ["alex@example.org"],
                "memberof_group": ["admins"],
            },
        )
        bob_user = SimpleNamespace(
            username="bob",
            email="bob@example.org",
            full_name="Bob Example",
            real_name="Bob Example",
            is_active=True,
            is_staff=False,
            is_superuser=False,
            is_authenticated=True,
            is_anonymous=False,
            get_username=lambda: "bob",
        )

        def _all_users(*, respect_privacy: bool = True) -> list[SimpleNamespace]:
            self.assertFalse(respect_privacy)
            return [admin_user, bob_user]

        with (
            patch("core.freeipa.user.FreeIPAUser.all", side_effect=_all_users),
            patch(
                "core.freeipa.user.FreeIPAUser.get",
                side_effect=lambda username: admin_user if username == "alex" else bob_user if username == "bob" else None,
            ),
            patch("core.membership_csv_import.missing_required_agreements_for_user_in_group", return_value=[]),
        ):
            url = reverse("admin:core_membershipcsvimportlink_import")
            resp = self.client.post(
                url,
                data={
                    "resource": "0",
                    "format": "0",
                    "membership_type": "individual",
                    "import_file": uploaded,
                    "enable_name_matching": "on",
                },
                follow=False,
            )

        self.assertEqual(resp.status_code, 200)
        csv_stats = resp.context.get("csv_stats")
        self.assertIsInstance(csv_stats, dict)
        assert isinstance(csv_stats, dict)
        self.assertEqual(csv_stats.get("total_records"), 1)
        self.assertEqual(csv_stats.get("matched_by_email"), 0)
        self.assertEqual(csv_stats.get("matched_by_name"), 1)
        self.assertEqual(csv_stats.get("matched_total"), 1)

    def test_preview_reason_on_hold_request_is_ignored(self) -> None:
        ensure_membership_type("individual")

        login_as_freeipa(self.client, "alex")

        MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.on_hold,
            responses=[{"Existing": "Yes"}],
        )

        dataset = Dataset(headers=["Email", "Start date", "Notes"])
        dataset.append(["alice@example.org", "2024-01-02", ""])

        admin_user = FreeIPAUser(
            "alex",
            {
                "uid": ["alex"],
                "mail": ["alex@example.org"],
                "memberof_group": ["admins"],
            },
        )
        alice_user = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.org"],
                "memberof_group": [],
            },
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[admin_user, alice_user]),
            patch_freeipa_users(admin_user, alice_user),
            patch("core.membership_csv_import.missing_required_agreements_for_user_in_group", return_value=[]),
        ):
            resource = MembershipCSVImportResource(
                membership_type=MembershipType.objects.get(code="individual"),
                actor_username="alex",
            )
            resource.before_import(dataset)
            row_decision = resource._decision_for_row(dataset.dict[0])
            decision = row_decision.decision
            reason = row_decision.reason

        self.assertEqual(decision, "SKIP")
        self.assertEqual(reason, "Request on hold, will ignore")

    def test_preview_skips_an_embargoed_country_that_an_import_cannot_confirm(self) -> None:
        ensure_membership_type("individual")
        MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")
        dataset = Dataset(headers=["Email", "Start date"])
        dataset.append(["alice@example.org", "2024-01-02"])
        alice_user = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.org"],
                "memberof_group": [],
                settings.SELF_SERVICE_ADDRESS_COUNTRY_ATTR: ["CU"],
            },
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[alice_user]),
            patch_freeipa_users(alice_user),
            patch("core.membership_csv_import.missing_required_agreements_for_user_in_group", return_value=[]),
        ):
            resource = MembershipCSVImportResource(
                membership_type=MembershipType.objects.get(code="individual"),
                actor_username="alex",
            )
            resource.before_import(dataset)
            row_decision = resource._decision_for_row(dataset.dict[0])

        self.assertEqual(row_decision.decision, "SKIP")
        self.assertEqual(row_decision.reason, "Embargoed country; decide it in Membership requests")

    def test_preview_reason_active_membership_imports_updates_when_start_matches(self) -> None:
        ensure_membership_type("individual")

        login_as_freeipa(self.client, "alex")

        now = timezone.now().astimezone(datetime.UTC)
        Membership.objects.create(
            target_username="alice",
            membership_type_id="individual",
            created_at=datetime.datetime(2024, 1, 2, 0, 0, 0, tzinfo=datetime.UTC),
            expires_at=now + datetime.timedelta(days=30),
        )

        dataset = Dataset(headers=["Email", "Start date", "Notes"])
        dataset.append(["alice@example.org", "2024-01-02", "Updated note"])

        admin_user = FreeIPAUser(
            "alex",
            {
                "uid": ["alex"],
                "mail": ["alex@example.org"],
                "memberof_group": ["admins"],
            },
        )
        alice_user = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.org"],
                "memberof_group": [],
            },
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[admin_user, alice_user]),
            patch_freeipa_users(admin_user, alice_user),
            patch("core.membership_csv_import.missing_required_agreements_for_user_in_group", return_value=[]),
        ):
            resource = MembershipCSVImportResource(
                membership_type=MembershipType.objects.get(code="individual"),
                actor_username="alex",
                skip_existing_active_membership=False,
            )
            resource.before_import(dataset)
            row_decision = resource._decision_for_row(dataset.dict[0])
            decision = row_decision.decision
            reason = row_decision.reason

        self.assertEqual(decision, "IMPORT")
        self.assertEqual(reason, "Active membership, importing updates")

    def test_preview_reason_skips_active_membership_when_option_enabled(self) -> None:
        ensure_membership_type("individual")

        login_as_freeipa(self.client, "alex")

        now = timezone.now().astimezone(datetime.UTC)
        Membership.objects.create(
            target_username="alice",
            membership_type_id="individual",
            expires_at=now + datetime.timedelta(days=30),
        )

        dataset = Dataset(headers=["Email", "Start date", "Notes"])
        dataset.append(["alice@example.org", "2024-01-02", "Updated note"])

        admin_user = FreeIPAUser(
            "alex",
            {
                "uid": ["alex"],
                "mail": ["alex@example.org"],
                "memberof_group": ["admins"],
            },
        )
        alice_user = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.org"],
                "memberof_group": [],
            },
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[admin_user, alice_user]),
            patch_freeipa_users(admin_user, alice_user),
            patch("core.membership_csv_import.missing_required_agreements_for_user_in_group", return_value=[]),
        ):
            resource = MembershipCSVImportResource(
                membership_type=MembershipType.objects.get(code="individual"),
                actor_username="alex",
                skip_existing_active_membership=True,
            )
            resource.before_import(dataset)
            row_decision = resource._decision_for_row(dataset.dict[0])
            decision = row_decision.decision
            reason = row_decision.reason

        self.assertEqual(decision, "SKIP")
        self.assertEqual(reason, "Skipped due to active membership")

    def test_second_import_is_marked_up_to_date(self) -> None:
        ensure_membership_type("individual")

        login_as_freeipa(self.client, "alex")

        csv_content = (
            b"Email,Start date,Notes\n"
            b"alice@example.org,2024-01-02,Imported note\n"
        )
        uploaded = SimpleUploadedFile("members.csv", csv_content, content_type="text/csv")

        admin_user = FreeIPAUser(
            "alex",
            {
                "uid": ["alex"],
                "mail": ["alex@example.org"],
                "memberof_group": ["admins"],
            },
        )
        alice_user = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.org"],
                "memberof_group": [],
            },
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[admin_user, alice_user]),
            patch_freeipa_users(admin_user, alice_user),
            patch("core.membership_csv_import.missing_required_agreements_for_user_in_group", return_value=[]),
            patch.object(FreeIPAUser, "add_to_group", autospec=True),
        ):
            import_url = reverse("admin:core_membershipcsvimportlink_import")
            preview_resp = self.client.post(
                import_url,
                data={
                    "resource": "0",
                    "format": "0",
                    "membership_type": "individual",
                    "import_file": uploaded,
                },
                follow=False,
            )

            self.assertEqual(preview_resp.status_code, 200)
            confirm_form = preview_resp.context.get("confirm_form")
            self.assertIsNotNone(confirm_form)

            process_url = reverse("admin:core_membershipcsvimportlink_process_import")
            confirm_data = dict(confirm_form.initial)
            confirm_data["membership_type"] = "individual"
            with self.captureOnCommitCallbacks(execute=True):
                resp = self.client.post(process_url, data=confirm_data, follow=False)

        self.assertEqual(resp.status_code, 302)

        dataset = Dataset(headers=["Email", "Start date", "Notes"])
        dataset.append(["alice@example.org", "2024-01-02", "Imported note"])

        with (
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[admin_user, alice_user]),
            patch_freeipa_users(admin_user, alice_user),
            patch("core.membership_csv_import.missing_required_agreements_for_user_in_group", return_value=[]),
        ):
            resource = MembershipCSVImportResource(
                membership_type=MembershipType.objects.get(code="individual"),
                actor_username="alex",
                skip_existing_active_membership=False,
            )
            resource.before_import(dataset)
            row_decision = resource._decision_for_row(dataset.dict[0])
            decision = row_decision.decision
            reason = row_decision.reason

        self.assertEqual(decision, "SKIP")
        self.assertEqual(reason, "Already up-to-date")

    def test_live_import_mirror_question_columns_are_used(self) -> None:
        ensure_membership_type("mirror")

        login_as_freeipa(self.client, "alex")

        csv_content = (
            b"Email,Active Member,Membership Start Date,Membership Type,Domain,Pull request,Additional info\n"
            b"alice@example.org,Active Member,2024-01-02,mirror,mirror.example.org,https://github.com/AlmaLinux/mirrors/pull/1,Some notes\n"
        )
        uploaded = SimpleUploadedFile("members.csv", csv_content, content_type="text/csv")

        admin_user = FreeIPAUser(
            "alex",
            {
                "uid": ["alex"],
                "mail": ["alex@example.org"],
                "memberof_group": ["admins"],
            },
        )
        alice_user = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.org"],
                "memberof_group": [],
            },
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[admin_user, alice_user]),
            patch_freeipa_users(admin_user, alice_user),
            patch("core.membership_csv_import.missing_required_agreements_for_user_in_group", return_value=[]),
            patch.object(FreeIPAUser, "add_to_group", autospec=True),
        ):
            import_url = reverse("admin:core_membershipcsvimportlink_import")
            preview_resp = self.client.post(
                import_url,
                data={
                    "resource": "0",
                    "format": "0",
                    "membership_type": "mirror",
                    "import_file": uploaded,
                },
                follow=False,
            )

            self.assertEqual(preview_resp.status_code, 200)
            confirm_form = preview_resp.context.get("confirm_form")
            self.assertIsNotNone(confirm_form)

            process_url = reverse("admin:core_membershipcsvimportlink_process_import")
            confirm_data = dict(confirm_form.initial)
            confirm_data["membership_type"] = "mirror"
            resp = self.client.post(process_url, data=confirm_data, follow=False)

        self.assertEqual(resp.status_code, 302)

        req = MembershipRequest.objects.get(requested_username="alice", membership_type_id="mirror")
        self.assertEqual(
            req.responses,
            [
                {"Domain": "mirror.example.org"},
                {"Pull request": "https://github.com/AlmaLinux/mirrors/pull/1"},
                {"Additional information": "Some notes"},
            ],
        )

    def test_mirror_import_auto_detect_maps_legacy_additional_info_field_headers(self) -> None:
        ensure_membership_type("mirror")

        membership_type = MembershipType.objects.get(code="mirror")

        for header in ("q_additional_info", "additional_info"):
            with self.subTest(header=header):
                dataset = Dataset(
                    headers=[
                        "Email",
                        "Active Member",
                        "Membership Start Date",
                        "Membership Type",
                        "Domain",
                        "Pull request",
                        header,
                    ]
                )
                dataset.append(
                    [
                        "alice@example.org",
                        "Active Member",
                        "2024-01-02",
                        "mirror",
                        "mirror.example.org",
                        "https://github.com/AlmaLinux/mirrors/pull/1",
                        "Some notes",
                    ]
                )

                resource = MembershipCSVImportResource(
                    membership_type=membership_type,
                    actor_username="alex",
                )
                resource.before_import(dataset)

                self.assertEqual(
                    resource._row_responses(dataset.dict[0]),
                    [
                        {"Domain": "mirror.example.org"},
                        {"Pull request": "https://github.com/AlmaLinux/mirrors/pull/1"},
                        {"Additional information": "Some notes"},
                    ],
                )

    def test_live_import_old_start_date_still_creates_valid_membership(self) -> None:
        ensure_membership_type("individual")

        login_as_freeipa(self.client, "alex")

        # The profile view only shows unexpired memberships. If the CSV start
        # date is a "member since" value far in the past, the import must not
        # backdate the approval time used for expiry calculations.
        old_start_date = (timezone.now() - datetime.timedelta(days=800)).date().isoformat().encode("utf-8")
        csv_content = b"Email,Start date,Notes\n" + b"alice@example.org," + old_start_date + b",Imported note\n"
        uploaded = SimpleUploadedFile("members.csv", csv_content, content_type="text/csv")

        admin_user = FreeIPAUser(
            "alex",
            {
                "uid": ["alex"],
                "mail": ["alex@example.org"],
                "memberof_group": ["admins"],
            },
        )
        alice_user = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.org"],
                "memberof_group": [],
            },
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[admin_user, alice_user]),
            patch_freeipa_users(admin_user, alice_user),
            patch("core.membership_csv_import.missing_required_agreements_for_user_in_group", return_value=[]),
            patch.object(FreeIPAUser, "add_to_group", autospec=True),
        ):
            import_url = reverse("admin:core_membershipcsvimportlink_import")
            preview_resp = self.client.post(
                import_url,
                data={
                    "resource": "0",
                    "format": "0",
                    "membership_type": "individual",
                    "import_file": uploaded,
                },
                follow=False,
            )

            self.assertEqual(preview_resp.status_code, 200)
            confirm_form = preview_resp.context.get("confirm_form")
            self.assertIsNotNone(confirm_form)

            process_url = reverse("admin:core_membershipcsvimportlink_process_import")
            confirm_data = dict(confirm_form.initial)
            confirm_data["membership_type"] = "individual"
            resp = self.client.post(process_url, data=confirm_data, follow=False)

        self.assertEqual(resp.status_code, 302)
        self.assertTrue(Membership.objects.filter(target_username="alice", membership_type_id="individual").exists())
        self.assertEqual(len(get_valid_memberships(username="alice")), 1)

    def test_live_import_does_not_skip_expired_membership_row(self) -> None:
        membership_type = ensure_membership_type("individual")

        Membership.objects.create(
            target_username="alice",
            membership_type=membership_type,
            expires_at=timezone.now() - datetime.timedelta(days=1),
        )

        login_as_freeipa(self.client, "alex")

        old_start_date = (timezone.now() - datetime.timedelta(days=800)).date().isoformat().encode("utf-8")
        csv_content = b"Email,Start date,Notes\n" + b"alice@example.org," + old_start_date + b",Imported note\n"
        uploaded = SimpleUploadedFile("members.csv", csv_content, content_type="text/csv")

        admin_user = FreeIPAUser(
            "alex",
            {
                "uid": ["alex"],
                "mail": ["alex@example.org"],
                "memberof_group": ["admins"],
            },
        )
        alice_user = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.org"],
                "memberof_group": [],
            },
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[admin_user, alice_user]),
            patch_freeipa_users(admin_user, alice_user),
            patch("core.membership_csv_import.missing_required_agreements_for_user_in_group", return_value=[]),
            patch.object(FreeIPAUser, "add_to_group", autospec=True),
        ):
            import_url = reverse("admin:core_membershipcsvimportlink_import")
            preview_resp = self.client.post(
                import_url,
                data={
                    "resource": "0",
                    "format": "0",
                    "membership_type": "individual",
                    "import_file": uploaded,
                    "skip_existing_active_membership": "on",
                },
                follow=False,
            )

            self.assertEqual(preview_resp.status_code, 200)
            confirm_form = preview_resp.context.get("confirm_form")
            self.assertIsNotNone(confirm_form)

            process_url = reverse("admin:core_membershipcsvimportlink_process_import")
            confirm_data = dict(confirm_form.initial)
            confirm_data["membership_type"] = "individual"
            resp = self.client.post(process_url, data=confirm_data, follow=False)

        self.assertEqual(resp.status_code, 302)
        self.assertEqual(len(get_valid_memberships(username="alice")), 1)

    def test_live_import_reuses_existing_pending_request_without_null_requested_at(self) -> None:
        """CSV import should be idempotent when a pending request already exists."""

        ensure_membership_type("individual")

        login_as_freeipa(self.client, "alex")

        # Existing pending request which the import should reuse.
        existing = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
            responses=[{"Existing": "Yes"}],
        )
        # Make the timestamp deterministic.
        MembershipRequest.objects.filter(pk=existing.pk).update(
            requested_at=datetime.datetime(2023, 12, 1, 0, 0, 0, tzinfo=datetime.UTC)
        )

        csv_content = (
            b"Email,Start date,Notes,Why?\n"
            b"alice@example.org,2024-01-02,Imported note,Because\n"
        )
        uploaded = SimpleUploadedFile("members.csv", csv_content, content_type="text/csv")

        admin_user = FreeIPAUser(
            "alex",
            {
                "uid": ["alex"],
                "mail": ["alex@example.org"],
                "memberof_group": ["admins"],
            },
        )
        alice_user = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.org"],
                "memberof_group": [],
            },
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[admin_user, alice_user]),
            patch_freeipa_users(admin_user, alice_user),
            patch("core.membership_csv_import.missing_required_agreements_for_user_in_group", return_value=[]),
            patch.object(FreeIPAUser, "add_to_group", autospec=True),
            capture_sent_emails() as send_mail,
        ):
            import_url = reverse("admin:core_membershipcsvimportlink_import")
            preview_resp = self.client.post(
                import_url,
                data={
                    "resource": "0",
                    "format": "0",
                    "membership_type": "individual",
                    "import_file": uploaded,
                },
                follow=False,
            )

            self.assertEqual(preview_resp.status_code, 200)
            confirm_form = preview_resp.context.get("confirm_form")
            self.assertIsNotNone(confirm_form)

            process_url = reverse("admin:core_membershipcsvimportlink_process_import")
            confirm_data = dict(confirm_form.initial)
            confirm_data["membership_type"] = "individual"
            resp = self.client.post(process_url, data=confirm_data, follow=False)

        self.assertEqual(resp.status_code, 302)

        # Existing pending request should be approved via normal workflow, including email.
        send_mail.assert_called()

        # Still one request, not a duplicate.
        self.assertEqual(
            MembershipRequest.objects.filter(
                requested_username="alice",
                membership_type_id="individual",
                status=MembershipRequest.Status.pending,
            ).count(),
            0,
        )

        req = MembershipRequest.objects.get(pk=existing.pk)
        expected_start = datetime.datetime(2024, 1, 2, 0, 0, 0, tzinfo=datetime.UTC)
        self.assertEqual(req.requested_at, expected_start)
        # Responses are merged.
        self.assertIn({"Existing": "Yes"}, req.responses)
        self.assertIn({"Why?": "Because"}, req.responses)

        self.assertTrue(
            Membership.objects.filter(target_username="alice", membership_type_id="individual").exists()
        )

    def test_live_import_updates_start_date_for_existing_active_membership(self) -> None:
        ensure_membership_type("individual")

        login_as_freeipa(self.client, "alex")

        now = timezone.now().astimezone(datetime.UTC)
        membership = Membership.objects.create(
            target_username="alice",
            membership_type_id="individual",
            expires_at=now + datetime.timedelta(days=30),
        )
        original_expires_at = membership.expires_at
        Membership.objects.filter(pk=membership.pk).update(
            created_at=datetime.datetime(2020, 1, 1, 0, 0, 0, tzinfo=datetime.UTC)
        )

        csv_content = (
            b"Email,Start date,Notes\n"
            b"alice@example.org,2024-01-02,Imported note\n"
        )
        uploaded = SimpleUploadedFile("members.csv", csv_content, content_type="text/csv")

        admin_user = FreeIPAUser(
            "alex",
            {
                "uid": ["alex"],
                "mail": ["alex@example.org"],
                "memberof_group": ["admins"],
            },
        )
        alice_user = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.org"],
                "memberof_group": [],
            },
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[admin_user, alice_user]),
            patch_freeipa_users(admin_user, alice_user),
            patch("core.membership_csv_import.missing_required_agreements_for_user_in_group", return_value=[]),
            patch.object(FreeIPAUser, "add_to_group", autospec=True) as add_to_group,
            capture_sent_emails() as send_mail,
        ):
            import_url = reverse("admin:core_membershipcsvimportlink_import")
            preview_resp = self.client.post(
                import_url,
                data={
                    "resource": "0",
                    "format": "0",
                    "membership_type": "individual",
                    "import_file": uploaded,
                },
                follow=False,
            )

            self.assertEqual(preview_resp.status_code, 200)
            confirm_form = preview_resp.context.get("confirm_form")
            self.assertIsNotNone(confirm_form)

            process_url = reverse("admin:core_membershipcsvimportlink_process_import")
            confirm_data = dict(confirm_form.initial)
            confirm_data["membership_type"] = "individual"
            with self.captureOnCommitCallbacks(execute=True):
                resp = self.client.post(process_url, data=confirm_data, follow=False)

        self.assertEqual(resp.status_code, 302)

        membership.refresh_from_db()
        expected_start = datetime.datetime(2024, 1, 2, 0, 0, 0, tzinfo=datetime.UTC)
        self.assertEqual(membership.created_at, expected_start)
        self.assertEqual(membership.expires_at, original_expires_at)

        add_to_group.assert_called()
        send_mail.assert_not_called()

    def _preview_as_admin(self, csv_content: str, users: list[FreeIPAUser]):
        login_as_freeipa(self.client, "alex")
        admin_user = FreeIPAUser("alex", {"uid": ["alex"], "mail": ["alex@example.org"], "memberof_group": ["admins"]})
        everyone = [admin_user, *users]
        with (
            patch("core.freeipa.user.FreeIPAUser.all", return_value=everyone),
            patch_freeipa_users(*everyone),
            patch(
                "core.membership_csv_import.missing_required_agreements_for_user_in_group",
                side_effect=lambda username, _group: ["Code of Conduct"] if username == "dave" else [],
            ),
        ):
            return self.client.post(
                reverse("admin:core_membershipcsvimportlink_import"),
                data={
                    "resource": "0",
                    "format": "0",
                    "membership_type": "individual",
                    "enable_name_matching": "on",
                    "import_file": SimpleUploadedFile("members.csv", csv_content.encode(), content_type="text/csv"),
                },
            )

    def test_preview_leads_with_the_result_and_the_outcome_counts_the_refused_rows(self) -> None:
        ensure_membership_type("individual")
        users = [make_freeipa_user(name, email=f"{name}@example.org") for name in ("alice", "bob")]
        preview = self._preview_as_admin(
            "Email,Start date\nalice@example.org,2024-01-02\nbob@example.org,31/31/2026\n", users
        )

        headers = re.findall(r"<th>(.*?)</th>", preview.content.decode())
        self.assertEqual(headers[:4], ["Person", "In the file", "Membership", "Result"])
        for result, count in (("Import", 1), ("Not imported", 1)):
            self.assertContains(preview, f">{result}</span>", count=count)

        admin_user = make_freeipa_user("alex", groups=["admins"])
        with (
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[admin_user, *users]),
            patch_freeipa_users(admin_user, *users),
            patch("core.membership_csv_import.missing_required_agreements_for_user_in_group", return_value=[]),
            patch.object(FreeIPAUser, "add_to_group", autospec=True),
        ):
            confirmed = self.client.post(
                reverse("admin:core_membershipcsvimportlink_process_import"),
                data=dict(preview.context["confirm_form"].initial),
            )

        (message,) = [str(m) for m in get_messages(confirmed.wsgi_request) if str(m).startswith("Import finished")]
        self.assertIn("1 new, 0 updated, 0 deleted and 1 skipped", message)

    def test_preview_says_why_each_row_is_or_is_not_imported(self) -> None:
        membership_type = ensure_membership_type("individual")
        # A name unlike the code, so the CSV's type column is matched by either.
        membership_type.name = "Individual Member"
        membership_type.save(update_fields=["name"])
        Membership.objects.create(
            target_username="erin",
            membership_type=membership_type,
            expires_at=timezone.now() + datetime.timedelta(days=30),
        )

        def user(username: str, mail: str, name: str = "") -> FreeIPAUser:
            return FreeIPAUser(username, {"uid": [username], "mail": [mail], "displayname": [name or username]})

        users = [
            user("alice", "alice@example.org"),
            user("dave", "dave@example.org"),
            user("erin", "erin@example.org"),
            user("sam1", "shared@example.org", "Sam Twin"),
            user("sam2", "shared@example.org", "Sam Twin"),
        ]
        rows = [
            # name, email, active, start, end, type, note, expected reason
            ("Alice", "", "yes", "", "", "", "", "Missing Email"),
            ("", "shared@example.org", "yes", "", "", "", "", "Ambiguous email (matches 2 users)"),
            ("", "who@example.org", "yes", "", "", "", "", "No FreeIPA user with this email"),
            ("Sam Twin", "who@example.org", "yes", "", "", "", "", "Ambiguous name (matches 2 users)"),
            ("Nobody", "who@example.org", "yes", "", "", "", "", "No FreeIPA user with this email or name"),
            ("", "alice@example.org", "no", "", "", "", "", "Not an Active Member"),
            ("", "alice@example.org", "yes", "", "", "mirror", "", "CSV type 'mirror' does not match selected 'individual'"),
            ("", "alice@example.org", "yes", "", "", membership_type.name, "", "New request will be created"),
            ("", "alice@example.org", "yes", "", "someday", "", "", "This isn't a date."),
            ("", "alice@example.org", "yes", "2024-01-02", "2023-01-01", "", "", "Membership end date must be after start date"),
            (
                "",
                "dave@example.org",
                "yes",
                "",
                "",
                "",
                "",
                f"Missing required agreements for '{membership_type.group_cn}': Code of Conduct",
            ),
            ("", "erin@example.org", "yes", "", "", "", "", "Already up-to-date"),
            ("", "erin@example.org", "yes", "", "", "", "New note", "Active membership, importing updates"),
        ]
        content = "Name,Email,Active Member,Start date,End date,Membership Type,Committee Notes\n" + "".join(
            ",".join(row[:-1]) + "\n" for row in rows
        )

        preview = self._preview_as_admin(content, users)

        reasons = [row.instance.decision_reason for row in preview.context["result"].rows]
        self.assertEqual(reasons, [row[-1] for row in rows])
        self.assertEqual(MembershipRequest.objects.count(), 0)

    def test_a_file_without_an_email_column_is_refused(self) -> None:
        ensure_membership_type("individual")

        preview = self._preview_as_admin("Name,Active Member\nAlice,yes\n", [])

        self.assertContains(preview, "CSV must include an Email column")
        self.assertIsNone(preview.context.get("confirm_form"))

    def test_a_row_without_a_start_date_starts_the_membership_now(self) -> None:
        before = timezone.now()
        dataset = Dataset(headers=["Email"])
        dataset.append(["alice@example.org"])

        self._import_alice_rows(dataset)

        membership = Membership.objects.get(target_username="alice", membership_type_id="individual")
        self.assertTrue(before <= membership.created_at <= timezone.now())

    def test_an_answer_the_open_request_already_has_is_not_added_twice(self) -> None:
        ensure_membership_type("individual")
        request = MembershipRequest.objects.create(
            requested_username="alice", membership_type_id="individual", responses=[{"Team": "SIG"}]
        )
        dataset = Dataset(headers=["Email", "Team", "City"])
        dataset.append(["alice@example.org", "SIG", "Geneva"])

        self._import_alice_rows(dataset)

        request.refresh_from_db()
        self.assertEqual(request.responses, [{"Team": "SIG"}, {"City": "Geneva"}])

    def test_the_unmatched_export_keeps_a_reason_column_the_file_already_had(self) -> None:
        dataset = Dataset(headers=["Email", "Reason"])
        dataset.append(["who@example.org", "Joined at a conference"])

        with (
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.find_usernames_by_email", return_value=[]),
        ):
            result = MembershipCSVImportResource(
                membership_type=ensure_membership_type("individual"), actor_username="alex"
            ).import_data(dataset, dry_run=True)

        self.assertEqual(
            list(csv.DictReader(io.StringIO(result.unmatched_csv_content))),
            [
                {
                    "Email": "who@example.org",
                    "Reason": "Joined at a conference",
                    "unmatched_reason": "No FreeIPA user with this email",
                }
            ],
        )

    def test_the_unmatched_export_has_the_rows_without_an_email_but_not_the_blank_ones(self) -> None:
        dataset = Dataset(headers=["Name", "Email"])
        dataset.append(["Bob Builder", " "])
        dataset.append(["", " "])

        with patch("core.freeipa.user.FreeIPAUser.all", return_value=[]):
            result = MembershipCSVImportResource(
                membership_type=ensure_membership_type("individual"), actor_username="alex"
            ).import_data(dataset, dry_run=True)

        self.assertEqual(
            list(csv.DictReader(io.StringIO(result.unmatched_csv_content))),
            [{"Name": "Bob Builder", "Email": "", "reason": "Missing Email"}],
        )

    def test_preview_shows_the_term_as_saved_and_refuses_unclear_dates(self) -> None:
        membership_type = ensure_membership_type("individual")
        login_as_freeipa(self.client, "alex")
        admin_user = FreeIPAUser("alex", {"uid": ["alex"], "mail": ["alex@example.org"], "memberof_group": ["admins"]})
        users = [
            make_freeipa_user(username, email=f"{username}@example.org")
            for username in ("alice", "bob", "carol", "dave", "erin", "frank")
        ]
        # An active membership keeps its expiry when the file has no end date.
        Membership.objects.create(
            target_username="erin",
            membership_type=membership_type,
            expires_at=timezone.now() + datetime.timedelta(days=30),
        )
        content = (
            "Email,Start date,End date\n"
            "alice@example.org,2024-01-02,\n"
            "bob@example.org,01/11/2026,\n"
            "carol@example.org,31/31/2026,\n"
            "dave@example.org,,25/12/2099\n"
            "erin@example.org,2024-03-04,\n"
            "frank@example.org,2024-03-04,12\n"
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[admin_user, *users]),
            patch_freeipa_users(admin_user, *users),
            patch("core.membership_csv_import.missing_required_agreements_for_user_in_group", return_value=[]),
            patch.object(FreeIPAUser, "add_to_group", autospec=True),
        ):
            preview = self.client.post(
                reverse("admin:core_membershipcsvimportlink_import"),
                data={
                    "resource": "0",
                    "format": "0",
                    "membership_type": "individual",
                    "import_file": SimpleUploadedFile("members.csv", content.encode(), content_type="text/csv"),
                },
            )
            terms = {row.instance._csv_email.split("@")[0]: row.instance.membership_term for row in preview.context["result"].rows}
            download = self.client.get(preview.context["unmatched_download_url"]).content.decode()
            confirm_data = dict(preview.context["confirm_form"].initial)
            # Asking for every row must not import a refused one.
            confirm_data["selected_row_numbers"] = "1,2,3,4,5,6"
            with self.captureOnCommitCallbacks(execute=True):
                self.client.post(reverse("admin:core_membershipcsvimportlink_process_import"), data=confirm_data)

        self.assertContains(preview, '<td class="import-term text-danger">', count=3)
        self.assertEqual(
            {name: terms[name] for name in ("bob", "carol", "frank")},
            {
                "bob": "Jan 11 or Nov 1? Write the date as 2026-11-01.",
                "carol": "This isn't a date.",
                "frank": "This isn't a date.",
            },
        )
        self.assertEqual(
            {row["Email"].split("@")[0]: row["reason"] for row in csv.DictReader(io.StringIO(download))},
            {name: terms[name] for name in ("bob", "carol", "frank")},
        )

        saved = {
            membership.target_username: " to ".join(
                f"{moment:%b} {moment.day}, {moment.year}"
                for moment in (membership.created_at, membership.expires_at)
            )
            for membership in Membership.objects.all()
        }
        self.assertEqual(saved, {name: terms[name] for name in ("alice", "dave", "erin")})
        self.assertTrue(terms["alice"].startswith("Jan 2, 2024 to "))
        self.assertTrue(terms["dave"].endswith(" to Dec 25, 2099"))

    def _import_alice_rows(self, dataset: Dataset) -> None:
        membership_type = ensure_membership_type("individual")
        alice_user = FreeIPAUser("alice", {"uid": ["alice"], "mail": ["alice@example.org"], "memberof_group": []})
        with (
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[alice_user]),
            patch_freeipa_users(alice_user),
            patch("core.membership_csv_import.missing_required_agreements_for_user_in_group", return_value=[]),
            patch.object(FreeIPAUser, "add_to_group", autospec=True),
            self.captureOnCommitCallbacks(execute=True),
        ):
            result = MembershipCSVImportResource(
                membership_type=membership_type, actor_username="alex", skip_existing_active_membership=False
            ).import_data(dataset, dry_run=False, raise_errors=True)
        self.assertEqual(result.totals["error"], 0)

    def test_live_import_end_date_is_logged_as_expiry_change(self) -> None:
        start_at = datetime.datetime(2024, 1, 2, tzinfo=datetime.UTC)
        end_at = (timezone.now() + datetime.timedelta(days=200)).astimezone(datetime.UTC).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        dataset = Dataset(headers=["Email", "Start date", "End date"])
        dataset.append(["alice@example.org", "2024-01-02", end_at.date().isoformat()])

        self._import_alice_rows(dataset)

        membership = Membership.objects.get(target_username="alice", membership_type_id="individual")
        self.assertEqual(membership.expires_at, end_at)
        self.assertEqual(membership.created_at, start_at)
        # The logs are the term's history, so they must agree with the row.
        expiry_log = MembershipLog.objects.get(target_username="alice", action=MembershipLog.Action.expiry_changed)
        self.assertEqual(expiry_log.expires_at, end_at)
        self.assertIsNotNone(expiry_log.import_batch_id)
        approval_log = MembershipLog.objects.get(target_username="alice", action=MembershipLog.Action.approved)
        self.assertEqual(approval_log.created_at, start_at)

    def test_live_import_keeping_active_expiry_is_logged_as_expiry_change(self) -> None:
        original_expires_at = timezone.now() + datetime.timedelta(days=30)
        membership = Membership.objects.create(
            target_username="alice",
            membership_type=MembershipType.objects.get_or_create(
                code="individual",
                defaults={"name": "Individual", "group_cn": "almalinux-individual", "category_id": "individual"},
            )[0],
            expires_at=original_expires_at,
        )
        dataset = Dataset(headers=["Email", "Start date"])
        dataset.append(["alice@example.org", "2024-01-02"])

        self._import_alice_rows(dataset)

        membership.refresh_from_db()
        self.assertEqual(membership.expires_at, original_expires_at)
        self.assertTrue(
            MembershipLog.objects.filter(
                target_username="alice",
                action=MembershipLog.Action.expiry_changed,
                expires_at=original_expires_at,
            ).exists()
        )

    def test_before_import_auto_detects_question_headers_from_question_title(self) -> None:
        membership_type = ensure_membership_type("mirror")
        dataset = Dataset(headers=["Email", "Domain name of the mirror"])
        dataset.append(["alice@example.org", "mirror.example.org"])

        resource = MembershipCSVImportResource(membership_type=membership_type, actor_username="alex")
        with patch("core.freeipa.user.FreeIPAUser.all", return_value=[]):
            resource.before_import(dataset)

        self.assertEqual(resource._row_responses(dataset.dict[0]), [{"Domain": "mirror.example.org"}])

    def test_live_import_skips_row_when_membership_end_date_is_not_after_start_date(self) -> None:
        ensure_membership_type("individual")

        login_as_freeipa(self.client, "alex")

        csv_content = (
            b"Email,Start date,End date,Notes\n"
            b"alice@example.org,2024-01-02,2024-01-02,Imported note\n"
        )
        uploaded = SimpleUploadedFile("members.csv", csv_content, content_type="text/csv")

        admin_user = FreeIPAUser(
            "alex",
            {
                "uid": ["alex"],
                "mail": ["alex@example.org"],
                "memberof_group": ["admins"],
            },
        )
        alice_user = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.org"],
                "memberof_group": [],
            },
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[admin_user, alice_user]),
            patch_freeipa_users(admin_user, alice_user),
            patch("core.membership_csv_import.missing_required_agreements_for_user_in_group", return_value=[]),
            patch.object(FreeIPAUser, "add_to_group", autospec=True),
        ):
            import_url = reverse("admin:core_membershipcsvimportlink_import")
            preview_resp = self.client.post(
                import_url,
                data={
                    "resource": "0",
                    "format": "0",
                    "membership_type": "individual",
                    "import_file": uploaded,
                },
                follow=False,
            )

            self.assertEqual(preview_resp.status_code, 200)
            confirm_form = preview_resp.context.get("confirm_form")
            self.assertIsNotNone(confirm_form)

            process_url = reverse("admin:core_membershipcsvimportlink_process_import")
            confirm_data = dict(confirm_form.initial)
            confirm_data["membership_type"] = "individual"
            resp = self.client.post(process_url, data=confirm_data, follow=False)

        self.assertEqual(resp.status_code, 200)
        self.assertIn("selected_row_numbers", resp.context["confirm_form"].errors)
        self.assertFalse(Membership.objects.filter(target_username="alice", membership_type_id="individual").exists())

    def test_live_import_on_hold_request_adds_note_without_updating_membership(self) -> None:
        ensure_membership_type("individual")

        login_as_freeipa(self.client, "alex")

        existing_request = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.on_hold,
            responses=[{"Existing": "Yes"}],
        )
        MembershipRequest.objects.filter(pk=existing_request.pk).update(
            requested_at=datetime.datetime(2023, 12, 1, 0, 0, 0, tzinfo=datetime.UTC)
        )

        now = timezone.now().astimezone(datetime.UTC)
        membership = Membership.objects.create(
            target_username="alice",
            membership_type_id="individual",
            expires_at=now + datetime.timedelta(days=30),
        )
        Membership.objects.filter(pk=membership.pk).update(
            created_at=datetime.datetime(2020, 1, 1, 0, 0, 0, tzinfo=datetime.UTC)
        )

        csv_content = (
            b"Email,Start date,Notes\n"
            b"alice@example.org,2024-01-02,Imported note\n"
        )
        uploaded = SimpleUploadedFile("members.csv", csv_content, content_type="text/csv")

        admin_user = FreeIPAUser(
            "alex",
            {
                "uid": ["alex"],
                "mail": ["alex@example.org"],
                "memberof_group": ["admins"],
            },
        )
        alice_user = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.org"],
                "memberof_group": [],
            },
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[admin_user, alice_user]),
            patch_freeipa_users(admin_user, alice_user),
            patch("core.membership_csv_import.missing_required_agreements_for_user_in_group", return_value=[]),
            patch.object(FreeIPAUser, "add_to_group", autospec=True) as add_to_group,
            capture_sent_emails() as send_mail,
        ):
            import_url = reverse("admin:core_membershipcsvimportlink_import")
            preview_resp = self.client.post(
                import_url,
                data={
                    "resource": "0",
                    "format": "0",
                    "membership_type": "individual",
                    "import_file": uploaded,
                },
                follow=False,
            )

            self.assertEqual(preview_resp.status_code, 200)
            confirm_form = preview_resp.context.get("confirm_form")
            self.assertIsNotNone(confirm_form)

            process_url = reverse("admin:core_membershipcsvimportlink_process_import")
            confirm_data = dict(confirm_form.initial)
            confirm_data["membership_type"] = "individual"
            resp = self.client.post(process_url, data=confirm_data, follow=False)

        self.assertEqual(resp.status_code, 302)

        membership.refresh_from_db()
        self.assertEqual(
            membership.created_at,
            datetime.datetime(2020, 1, 1, 0, 0, 0, tzinfo=datetime.UTC),
        )

        req = MembershipRequest.objects.get(pk=existing_request.pk)
        self.assertEqual(req.status, MembershipRequest.Status.on_hold)
        self.assertEqual(
            req.requested_at,
            datetime.datetime(2023, 12, 1, 0, 0, 0, tzinfo=datetime.UTC),
        )

        self.assertTrue(
            Note.objects.filter(
                membership_request=req,
                username="alex",
                content="[Import] Imported note",
            ).exists()
        )

        add_to_group.assert_not_called()
        send_mail.assert_not_called()

    def test_live_import_falls_back_to_email_search_when_directory_list_missing_email(self) -> None:
        ensure_membership_type("individual")

        login_as_freeipa(self.client, "alex")

        csv_content = (
            b"Email,Start date,Notes\n"
            b"alex.iribarren@gmail.com,2024-01-02,Imported note\n"
        )
        uploaded = SimpleUploadedFile("members.csv", csv_content, content_type="text/csv")

        admin_user = FreeIPAUser(
            "alex",
            {
                "uid": ["alex"],
                "mail": ["alex@example.org"],
                "memberof_group": ["admins"],
            },
        )
        imported_user = FreeIPAUser(
            "alexi",
            {
                "uid": ["alexi"],
                "mail": ["alex.iribarren@gmail.com"],
                "memberof_group": [],
            },
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[admin_user]),
            patch_freeipa_users(admin_user, imported_user),
            patch("core.freeipa.user.FreeIPAUser.find_usernames_by_email", return_value=["alexi"]) as email_search,
            patch("core.membership_csv_import.missing_required_agreements_for_user_in_group", return_value=[]),
            patch.object(FreeIPAUser, "add_to_group", autospec=True),
        ):
            import_url = reverse("admin:core_membershipcsvimportlink_import")
            preview_resp = self.client.post(
                import_url,
                data={
                    "resource": "0",
                    "format": "0",
                    "membership_type": "individual",
                    "import_file": uploaded,
                },
                follow=False,
            )

            self.assertEqual(preview_resp.status_code, 200)
            confirm_form = preview_resp.context.get("confirm_form")
            self.assertIsNotNone(confirm_form)

            process_url = reverse("admin:core_membershipcsvimportlink_process_import")
            confirm_data = dict(confirm_form.initial)
            confirm_data["membership_type"] = "individual"
            resp = self.client.post(process_url, data=confirm_data, follow=False)

        self.assertEqual(resp.status_code, 302)
        email_search.assert_called_with("alex.iribarren@gmail.com")
        self.assertTrue(
            Membership.objects.filter(target_username="alexi", membership_type_id="individual").exists()
        )

    def test_group_add_failure_does_not_set_note(self) -> None:
        ensure_membership_type("individual")

        login_as_freeipa(self.client, "alex")

        csv_content = (
            b"Email,Start date,Notes\n"
            b"alice@example.org,2024-01-02,Imported note\n"
        )
        uploaded = SimpleUploadedFile("members.csv", csv_content, content_type="text/csv")

        admin_user = FreeIPAUser(
            "alex",
            {
                "uid": ["alex"],
                "mail": ["alex@example.org"],
                "memberof_group": ["admins"],
            },
        )
        alice_user = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.org"],
                "memberof_group": [],
            },
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[admin_user, alice_user]),
            patch_freeipa_users(admin_user, alice_user),
            patch("core.membership_csv_import.missing_required_agreements_for_user_in_group", return_value=[]),
            patch.object(FreeIPAUser, "add_to_group", autospec=True, side_effect=RuntimeError("boom")),
        ):
            import_url = reverse("admin:core_membershipcsvimportlink_import")
            preview_resp = self.client.post(
                import_url,
                data={
                    "resource": "0",
                    "format": "0",
                    "membership_type": "individual",
                    "import_file": uploaded,
                },
                follow=False,
            )

            self.assertEqual(preview_resp.status_code, 200)
            confirm_form = preview_resp.context.get("confirm_form")
            self.assertIsNotNone(confirm_form)

            process_url = reverse("admin:core_membershipcsvimportlink_process_import")
            confirm_data = dict(confirm_form.initial)
            confirm_data["membership_type"] = "individual"
            with self.captureOnCommitCallbacks(execute=True):
                resp = self.client.post(process_url, data=confirm_data, follow=False)

        self.assertEqual(resp.status_code, 302)
        req = MembershipRequest.objects.filter(requested_username="alice", membership_type_id="individual").first()
        self.assertIsNotNone(req)
        assert req is not None
        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.approved)
        self.assertFalse(
            Note.objects.filter(
                membership_request=req,
                username="alex",
                content="[Import] Imported note",
            ).exists()
        )
        self.assertTrue(
            Membership.objects.filter(target_username="alice", membership_type_id="individual").exists()
        )

    def test_live_import_creates_request_and_requested_log(self) -> None:
        """CSV import should follow the same workflow as user requests.

        Specifically: create a MembershipRequest + a "requested" MembershipLog,
        then approve it (without emailing the user).
        """

        ensure_membership_type("individual")

        login_as_freeipa(self.client, "alex")

        csv_content = (
            b"Email,Start date,Notes\n"
            b"alice@example.org,2024-01-02,Imported note\n"
        )
        uploaded = SimpleUploadedFile("members.csv", csv_content, content_type="text/csv")

        admin_user = FreeIPAUser(
            "alex",
            {
                "uid": ["alex"],
                "mail": ["alex@example.org"],
                "memberof_group": ["admins"],
            },
        )
        alice_user = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.org"],
                "memberof_group": [],
            },
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[admin_user, alice_user]),
            patch_freeipa_users(admin_user, alice_user),
            patch("core.membership_csv_import.missing_required_agreements_for_user_in_group", return_value=[]),
            patch.object(FreeIPAUser, "add_to_group", autospec=True),
            capture_sent_emails() as send_mail,
        ):
            import_url = reverse("admin:core_membershipcsvimportlink_import")
            preview_resp = self.client.post(
                import_url,
                data={
                    "resource": "0",
                    "format": "0",
                    "membership_type": "individual",
                    "import_file": uploaded,
                },
                follow=False,
            )
            self.assertEqual(preview_resp.status_code, 200)
            confirm_form = preview_resp.context.get("confirm_form")
            self.assertIsNotNone(confirm_form)

            process_url = reverse("admin:core_membershipcsvimportlink_process_import")
            confirm_data = dict(confirm_form.initial)
            confirm_data["membership_type"] = "individual"
            resp = self.client.post(process_url, data=confirm_data, follow=False)

        self.assertEqual(resp.status_code, 302)
        self.assertTrue(MembershipRequest.objects.filter(requested_username="alice", membership_type_id="individual").exists())
        self.assertTrue(
            MembershipLog.objects.filter(
                target_username="alice",
                membership_type_id="individual",
                action=MembershipLog.Action.requested,
            ).exists()
        )
        self.assertTrue(
            MembershipLog.objects.filter(
                target_username="alice",
                membership_type_id="individual",
                action=MembershipLog.Action.approved,
            ).exists()
        )
        send_mail.assert_not_called()
