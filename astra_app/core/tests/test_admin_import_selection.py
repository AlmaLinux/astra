import csv
import io
from typing import Any
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.models import Membership, MembershipRequest, Organization
from core.tests.utils_test_data import (
    ensure_core_categories,
    ensure_email_templates,
    ensure_membership_type,
    login_as_freeipa,
    patch_freeipa_users,
)


def _admin() -> FreeIPAUser:
    return FreeIPAUser("alex", {"uid": ["alex"], "mail": ["alex@example.org"], "memberof_group": ["admins"]})


def _csv_upload(rows: list[list[str]], headers: list[str]) -> SimpleUploadedFile:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(headers)
    writer.writerows(rows)
    return SimpleUploadedFile("import.csv", buffer.getvalue().encode(), content_type="text/csv")


class MembershipImportSelectionTests(TestCase):
    """The preview shows every row and the confirm imports exactly the ticked rows."""

    headers = ["Name", "Email", "Active Member", "Membership Start Date", "Membership Type"]

    @classmethod
    def setUpTestData(cls) -> None:
        super().setUpTestData()
        ensure_core_categories()
        ensure_email_templates()
        ensure_membership_type("individual")

    def _preview(self, users: list[FreeIPAUser], rows: list[list[str]]) -> Any:
        login_as_freeipa(self.client, "alex")
        with (
            patch("core.freeipa.user.FreeIPAUser.all", return_value=users),
            patch_freeipa_users(*users),
            patch("core.membership_csv_import.missing_required_agreements_for_user_in_group", return_value=[]),
        ):
            return self.client.post(
                reverse("admin:core_membershipcsvimportlink_import"),
                data={
                    "resource": "0",
                    "format": "0",
                    "membership_type": "individual",
                    "import_file": _csv_upload(rows, self.headers),
                },
            )

    def _alice_preview(self) -> tuple[Any, list[FreeIPAUser]]:
        alice = FreeIPAUser("alice", {"uid": ["alice"], "mail": ["alice@example.org"], "memberof_group": []})
        users = [_admin(), alice]
        rows = [["Alice", "alice@example.org", "Active Member", "2024-01-02", "individual"]]
        return self._preview(users, rows), users

    def test_preview_lists_every_row_past_the_first_fifty(self) -> None:
        users = [
            FreeIPAUser(f"user{n}", {"uid": [f"user{n}"], "mail": [f"user{n}@example.org"], "memberof_group": []})
            for n in range(1, 61)
        ]
        rows = [[f"User {n}", f"user{n}@example.org", "Active Member", "2024-01-02", "individual"] for n in range(1, 61)]

        resp = self._preview([_admin(), *users], rows)

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "user60@example.org")
        self.assertEqual(len(resp.context["confirm_form"].initial["selected_row_numbers"].split(",")), 60)

    def test_preview_numbers_rows_by_dataset_position_and_confirm_imports_that_row(self) -> None:
        # A skipped row comes first: the importable row is the dataset's second row, not the first match.
        alice = FreeIPAUser("alice", {"uid": ["alice"], "mail": ["alice@example.org"], "memberof_group": []})
        users = [_admin(), alice]
        rows = [
            ["Nobody", "nobody@example.org", "Active Member", "2024-01-02", "individual"],
            ["Alice", "alice@example.org", "Active Member", "2024-01-02", "individual"],
        ]
        # The unknown address is looked up per email, as FreeIPA's directory would answer: nobody.
        self.enterContext(patch("core.freeipa.user.FreeIPAUser.find_usernames_by_email", return_value=[]))
        preview = self._preview(users, rows)
        confirm_data = dict(preview.context["confirm_form"].initial)
        self.assertEqual(confirm_data["selected_row_numbers"], "2")

        with (
            patch("core.freeipa.user.FreeIPAUser.all", return_value=users),
            patch_freeipa_users(*users),
            patch("core.membership_csv_import.missing_required_agreements_for_user_in_group", return_value=[]),
            patch("core.freeipa.agreement.FreeIPAFASAgreement.all", return_value=[]),
            patch.object(FreeIPAUser, "add_to_group", autospec=True),
        ):
            confirm = self.client.post(reverse("admin:core_membershipcsvimportlink_process_import"), data=confirm_data)

        self.assertEqual(confirm.status_code, 302)
        self.assertEqual(
            list(MembershipRequest.objects.values_list("requested_username", flat=True)), ["alice"]
        )

    def test_confirm_with_empty_selection_is_rejected_and_imports_nothing(self) -> None:
        preview, users = self._alice_preview()
        confirm_data = dict(preview.context["confirm_form"].initial)
        confirm_data["selected_row_numbers"] = ""

        with (
            patch("core.freeipa.user.FreeIPAUser.all", return_value=users),
            patch_freeipa_users(*users),
            patch.object(FreeIPAUser, "add_to_group", autospec=True) as add_to_group,
        ):
            confirm = self.client.post(reverse("admin:core_membershipcsvimportlink_process_import"), data=confirm_data)

        self.assertEqual(confirm.status_code, 200)
        self.assertIn("selected_row_numbers", confirm.context["confirm_form"].errors)
        self.assertEqual(MembershipRequest.objects.count(), 0)
        self.assertEqual(Membership.objects.count(), 0)
        add_to_group.assert_not_called()

    def test_confirm_with_unparsable_selection_is_rejected(self) -> None:
        preview, users = self._alice_preview()
        confirm_data = dict(preview.context["confirm_form"].initial)

        # Row 0 would be read as the file's last row.
        for selection in ("one,two", "0"):
            with self.subTest(selection=selection), patch_freeipa_users(*users):
                confirm_data["selected_row_numbers"] = selection
                confirm = self.client.post(reverse("admin:core_membershipcsvimportlink_process_import"), data=confirm_data)

                self.assertEqual(confirm.status_code, 200)
                self.assertIn("selected_row_numbers", confirm.context["confirm_form"].errors)
                self.assertEqual(MembershipRequest.objects.count(), 0)

    def test_confirm_ignores_a_selected_row_the_file_does_not_have(self) -> None:
        preview, users = self._alice_preview()
        confirm_data = dict(preview.context["confirm_form"].initial)
        confirm_data["selected_row_numbers"] = "1,999"

        with (
            patch("core.freeipa.user.FreeIPAUser.all", return_value=users),
            patch_freeipa_users(*users),
            patch("core.membership_csv_import.missing_required_agreements_for_user_in_group", return_value=[]),
            patch("core.freeipa.agreement.FreeIPAFASAgreement.all", return_value=[]),
            patch.object(FreeIPAUser, "add_to_group", autospec=True),
        ):
            confirm = self.client.post(reverse("admin:core_membershipcsvimportlink_process_import"), data=confirm_data)

        self.assertEqual(confirm.status_code, 302)
        self.assertEqual(list(MembershipRequest.objects.values_list("requested_username", flat=True)), ["alice"])


class OrganizationImportSelectionTests(TestCase):
    headers = [
        "name",
        "business_contact_name",
        "business_contact_email",
        "website",
        "country_code",
    ]

    def _preview(self, users: list[FreeIPAUser], rows: list[list[str]]) -> Any:
        login_as_freeipa(self.client, "alex")
        with (
            patch_freeipa_users(*users),
            patch("core.organization_csv_import.FreeIPAUser.all", return_value=users),
            patch("core.organization_csv_import.FreeIPAUser.find_usernames_by_email", return_value=[]),
        ):
            return self.client.post(
                reverse("admin:core_organizationcsvimportlink_import"),
                data={"resource": "0", "format": "0", "import_file": _csv_upload(rows, self.headers)},
            )

    @staticmethod
    def _row(name: str) -> list[str]:
        return [name, "Biz", f"biz@{name.lower()}.example.com", f"https://{name.lower()}.example.com", "US"]

    def _confirm(self, users: list[FreeIPAUser], data: dict[str, Any]) -> Any:
        with (
            patch_freeipa_users(*users),
            patch("core.organization_csv_import.FreeIPAUser.all", return_value=users),
            patch("core.organization_csv_import.FreeIPAUser.find_usernames_by_email", return_value=[]),
        ):
            return self.client.post(reverse("admin:core_organizationcsvimportlink_process_import"), data=data)

    def test_confirm_imports_only_the_selected_rows(self) -> None:
        users = [_admin()]
        preview = self._preview(users, [self._row("Acme"), self._row("Globex")])
        confirm_data = dict(preview.context["confirm_form"].initial)
        self.assertEqual(confirm_data["selected_row_numbers"], "1,2")
        confirm_data["selected_row_numbers"] = "2"

        resp = self._confirm(users, confirm_data)

        self.assertEqual(resp.status_code, 302)
        self.assertEqual(list(Organization.objects.values_list("name", flat=True)), ["Globex"])

    def test_preview_has_a_selection_checkbox_per_row(self) -> None:
        preview = self._preview([_admin()], [self._row("Acme")])

        self.assertContains(preview, 'data-row-number="1"')
