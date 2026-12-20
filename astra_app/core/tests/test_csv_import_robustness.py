from collections.abc import Callable
from typing import Any
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DataError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from import_export.formats import base_formats
from tablib import Dataset

from core.freeipa.user import FreeIPAUser
from core.membership_request_workflow import approve_membership_request
from core.models import Membership, MembershipLog, MembershipRequest, Organization
from core.organization_csv_import import OrganizationCSVImportForm, OrganizationCSVImportResource
from core.tests.utils_test_data import (
    capture_sent_emails,
    ensure_core_categories,
    ensure_email_templates,
    ensure_membership_type,
    flood_default_cache_past_its_cap,
    login_as_freeipa,
    patch_freeipa_users,
)

_ORG_HEADERS = ["name", "business_contact_name", "business_contact_email", "website", "country_code"]
_MEMBER_HEADER = "Name,Email,Active Member,Membership Start Date,Membership Type,Committee Notes\n"


def _upload(text: str) -> SimpleUploadedFile:
    return SimpleUploadedFile("import.csv", text.encode(), content_type="text/csv")


def _admin() -> FreeIPAUser:
    return FreeIPAUser("alex", {"uid": ["alex"], "mail": ["alex@example.org"], "memberof_group": ["admins"]})


def _messages(response: Any) -> list[str]:
    return [str(message) for message in response.context["messages"]]


class CsvUploadTests(TestCase):
    def _org_form(self, text: str) -> OrganizationCSVImportForm:
        return OrganizationCSVImportForm(
            formats=[base_formats.CSV],
            resources=[OrganizationCSVImportResource],
            data={"format": "0", "resource": "0"},
            files={"import_file": _upload(text)},
        )

    @override_settings(CSV_IMPORT_MAX_ROWS=2)
    def test_upload_over_the_row_cap_is_rejected(self) -> None:
        rows = "".join(f"Org {n},Biz,biz{n}@example.com,https://o{n}.example.com,US\n" for n in range(3))

        form = self._org_form(",".join(_ORG_HEADERS) + "\n" + rows)

        self.assertFalse(form.is_valid())
        self.assertIn("import_file", form.errors)

    @override_settings(CSV_IMPORT_MAX_ROWS=2)
    def test_upload_at_the_row_cap_is_accepted(self) -> None:
        rows = "".join(f"Org {n},Biz,biz{n}@example.com,https://o{n}.example.com,US\n" for n in range(2))

        form = self._org_form(",".join(_ORG_HEADERS) + "\n" + rows)

        self.assertNotIn("import_file", form.errors)

    def test_exported_cells_round_trip_through_a_re_upload(self) -> None:
        # sanitize_csv_cell prefixes a quote on export; re-uploading the export must not keep it.
        dataset = Dataset(headers=[*_ORG_HEADERS, "business_contact_phone"])
        dataset.append(["Acme", "Biz", "biz@example.com", "https://acme.example.com", "US", "'+44 20 7946 0000"])
        users = [_admin()]

        with (
            patch("core.organization_csv_import.FreeIPAUser.all", return_value=users),
            patch("core.organization_csv_import.FreeIPAUser.find_usernames_by_email", return_value=[]),
        ):
            resource = OrganizationCSVImportResource(actor_username="alex")
            resource.before_import(dataset)
            decision = resource._decision_for_row(dataset.dict[0])

        self.assertEqual(decision.decision, "IMPORT")


class SemicolonCsvTests(TestCase):
    def test_semicolon_file_previews_and_imports_what_the_header_dropdowns_promised(self) -> None:
        login_as_freeipa(self.client, "alex")
        users = [_admin()]
        text = ";".join(_ORG_HEADERS) + "\n" + "Acme;Biz;biz@example.com;https://acme.example.com;US\n"

        with (
            patch_freeipa_users(*users),
            patch("core.organization_csv_import.FreeIPAUser.all", return_value=users),
            patch("core.organization_csv_import.FreeIPAUser.find_usernames_by_email", return_value=[]),
        ):
            preview = self.client.post(
                reverse("admin:core_organizationcsvimportlink_import"),
                data={"resource": "0", "format": "0", "import_file": _upload(text)},
            )
            self.assertEqual([row.instance.csv_name for row in preview.context["matches"]], ["Acme"])
            confirm = self.client.post(
                reverse("admin:core_organizationcsvimportlink_process_import"),
                data=dict(preview.context["confirm_form"].initial),
            )

        self.assertEqual(confirm.status_code, 302)
        self.assertTrue(Organization.objects.filter(name="Acme").exists())


class GeneratedCsvStorageTests(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        super().setUpTestData()
        ensure_core_categories()
        ensure_email_templates()
        ensure_membership_type("individual")

    def test_unmatched_csv_survives_the_preview_and_is_not_copied_into_the_session(self) -> None:
        login_as_freeipa(self.client, "alex")
        users = [_admin()]
        text = _MEMBER_HEADER + "Nobody,nobody@example.org,Active Member,2024-01-02,individual,\n"

        with (
            patch("core.freeipa.user.FreeIPAUser.all", return_value=users),
            patch("core.freeipa.user.FreeIPAUser.find_usernames_by_email", return_value=[]),
            patch_freeipa_users(*users),
        ):
            preview = self.client.post(
                reverse("admin:core_membershipcsvimportlink_import"),
                data={
                    "resource": "0",
                    "format": "0",
                    "membership_type": "individual",
                    "import_file": _upload(text),
                },
            )
            download_url = preview.context["unmatched_download_url"]
            self.assertFalse([key for key in self.client.session.keys() if "unmatched" in key])
            # The preview's dry run is rolled back; the cached CSV must have been written after it.
            flood_default_cache_past_its_cap()
            download = self.client.get(download_url)
            with patch("core.admin.csv_import.state_cache.get", return_value=None):
                expired = self.client.get(download_url)

        self.assertEqual(download.status_code, 200)
        self.assertIn("nobody@example.org", download.content.decode())
        self.assertEqual(expired.status_code, 404)


class OrganizationConfirmFailureTests(TestCase):
    def _preview_and_confirm(self, website: str, *, save_error: Exception | None = None) -> tuple[Any, Any]:
        login_as_freeipa(self.client, "alex")
        users = [_admin()]
        text = ",".join(_ORG_HEADERS) + f"\nAcme,Biz,biz@example.com,{website},US\n"
        with (
            patch_freeipa_users(*users),
            patch("core.organization_csv_import.FreeIPAUser.all", return_value=users),
            patch("core.organization_csv_import.FreeIPAUser.find_usernames_by_email", return_value=[]),
        ):
            preview = self.client.post(
                reverse("admin:core_organizationcsvimportlink_import"),
                data={"resource": "0", "format": "0", "import_file": _upload(text)},
            )
            if "confirm_form" not in preview.context:
                return preview, None
            with patch("core.models.Organization.save", side_effect=save_error):
                confirm = self.client.post(
                    reverse("admin:core_organizationcsvimportlink_process_import"),
                    data=dict(preview.context["confirm_form"].initial),
                    follow=True,
                )
        return preview, confirm

    def test_over_long_field_is_invalid_in_the_preview(self) -> None:
        preview, _ = self._preview_and_confirm("https://acme.example.com/" + "a" * 250)

        self.assertTrue(preview.context["result"].has_validation_errors())
        self.assertNotIn("confirm_form", preview.context)
        self.assertContains(preview, "Some rows failed to validate")

    def test_rolled_back_confirm_reports_failure_not_success(self) -> None:
        _, confirm = self._preview_and_confirm("https://acme.example.com", save_error=DataError("value too long"))

        messages = _messages(confirm)
        self.assertFalse(any("Import complete" in message for message in messages))
        self.assertTrue(any("nothing was imported" in message.lower() for message in messages))
        self.assertFalse(Organization.objects.exists())


class MembershipConfirmFailureTests(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        super().setUpTestData()
        ensure_core_categories()
        ensure_email_templates()
        ensure_membership_type("individual")

    def setUp(self) -> None:
        super().setUp()
        login_as_freeipa(self.client, "alex")
        self.alice = FreeIPAUser("alice", {"uid": ["alice"], "mail": ["alice@example.org"], "memberof_group": []})
        self.bob = FreeIPAUser("bob", {"uid": ["bob"], "mail": ["bob@example.org"], "memberof_group": []})
        self.users = [_admin(), self.alice, self.bob]

    def _import(self, rows: str, *, approve: Callable[..., Any]) -> Any:
        """Preview and confirm an import; `approve` replaces the approval step."""
        with (
            patch("core.freeipa.user.FreeIPAUser.all", return_value=self.users),
            patch_freeipa_users(*self.users),
            patch("core.membership_csv_import.missing_required_agreements_for_user_in_group", return_value=[]),
            patch("core.membership_request_workflow.missing_required_agreements_for_user_in_group", return_value=[]),
            patch.object(FreeIPAUser, "add_to_group", autospec=True),
            patch("core.membership_csv_import.approve_membership_request", side_effect=approve),
        ):
            preview = self.client.post(
                reverse("admin:core_membershipcsvimportlink_import"),
                data={
                    "resource": "0",
                    "format": "0",
                    "membership_type": "individual",
                    "import_file": _upload(_MEMBER_HEADER + rows),
                },
            )
            return self.client.post(
                reverse("admin:core_membershipcsvimportlink_process_import"),
                data=dict(preview.context["confirm_form"].initial),
                follow=True,
            )

    @staticmethod
    def _approve_unless_bob(**kwargs: Any) -> Any:
        if kwargs["membership_request"].requested_username == "bob":
            raise RuntimeError("freeipa is down")
        return approve_membership_request(**kwargs)

    def test_failed_rows_are_reported_and_the_others_still_apply(self) -> None:
        rows = (
            "Alice,alice@example.org,Active Member,2024-01-02,individual,\n"
            "Bob,bob@example.org,Active Member,2024-01-02,individual,\n"
        )

        confirm = self._import(rows, approve=self._approve_unless_bob)

        messages = _messages(confirm)
        self.assertTrue(any("1 row failed" in message and "freeipa is down" in message for message in messages))
        self.assertTrue(Membership.objects.filter(target_username="alice").exists())
        self.assertFalse(Membership.objects.filter(target_username="bob").exists())

    def test_re_import_after_a_failed_approval_does_not_send_the_approval_email(self) -> None:
        rows = "Bob,bob@example.org,Active Member,2024-01-02,individual,\n"
        self._import(rows, approve=self._approve_unless_bob)
        self.assertTrue(MembershipRequest.objects.filter(requested_username="bob", status="pending").exists())

        with capture_sent_emails() as send_mail:
            self._import(rows, approve=approve_membership_request)

        self.assertTrue(Membership.objects.filter(target_username="bob").exists())
        send_mail.assert_not_called()

    def test_import_row_for_an_on_hold_request_keeps_its_hold_timestamp(self) -> None:
        held_at = timezone.now().replace(microsecond=0)
        request = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.on_hold,
            on_hold_at=held_at,
            responses=[],
        )

        self._import(
            "Alice,alice@example.org,Active Member,2024-01-02,individual,Hello\n", approve=approve_membership_request
        )

        request.refresh_from_db()
        self.assertEqual(request.status, MembershipRequest.Status.on_hold)
        self.assertEqual(request.on_hold_at, held_at)
        self.assertFalse(MembershipLog.objects.filter(membership_request=request, action="approved").exists())
