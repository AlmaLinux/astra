from typing import Any
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.models import Membership
from core.tests.utils_test_data import (
    ensure_core_categories,
    ensure_email_templates,
    ensure_membership_type,
    login_as_freeipa,
    patch_freeipa_users,
)

_CSV_HEADER = "Name,Email,Active Member,Membership Start Date,Membership Type\n"


class MembershipImportNameMatchingTests(TestCase):
    """A name match is only a guess, so the admin sees why and ticks it deliberately."""

    @classmethod
    def setUpTestData(cls) -> None:
        super().setUpTestData()
        ensure_core_categories()
        ensure_email_templates()
        ensure_membership_type("individual")

    def setUp(self) -> None:
        super().setUp()
        login_as_freeipa(self.client, "alex")
        # Rows whose email is not in the directory listing fall back to a per-email search.
        self.enterContext(patch("core.freeipa.user.FreeIPAUser.find_usernames_by_email", return_value=[]))
        self.admin = FreeIPAUser("alex", {"uid": ["alex"], "mail": ["alex@example.org"], "memberof_group": ["admins"]})

    def _preview(self, users: list[FreeIPAUser], csv_rows: str) -> Any:
        everyone = [self.admin, *users]
        with (
            patch("core.freeipa.user.FreeIPAUser.all", return_value=everyone),
            patch_freeipa_users(*everyone),
            patch("core.membership_csv_import.missing_required_agreements_for_user_in_group", return_value=[]),
        ):
            return self.client.post(
                reverse("admin:core_membershipcsvimportlink_import"),
                data={
                    "resource": "0",
                    "format": "0",
                    "membership_type": "individual",
                    "enable_name_matching": "on",
                    "import_file": SimpleUploadedFile(
                        "members.csv", (_CSV_HEADER + csv_rows).encode(), content_type="text/csv"
                    ),
                },
            )

    def test_preview_shows_match_method_and_matched_email(self) -> None:
        bob = FreeIPAUser("bob", {"uid": ["bob"], "mail": ["bob.real@example.org"], "displayname": ["Bob Example"]})

        preview = self._preview([bob], "Bob Example,bob@unknown.example.org,Active Member,2024-01-02,individual\n")

        self.assertContains(preview, "Matched By")
        self.assertContains(preview, "bob.real@example.org")
        self.assertEqual(preview.context["matches"][0].instance._match_method, "name")

    def test_name_only_matches_are_not_preselected_and_not_imported_by_default(self) -> None:
        alice = FreeIPAUser("alice", {"uid": ["alice"], "mail": ["alice@example.org"], "displayname": ["Alice A"]})
        bob = FreeIPAUser("bob", {"uid": ["bob"], "mail": ["bob.real@example.org"], "displayname": ["Bob Example"]})
        rows = (
            "Alice A,alice@example.org,Active Member,2024-01-02,individual\n"
            "Bob Example,bob@unknown.example.org,Active Member,2024-01-02,individual\n"
        )

        preview = self._preview([alice, bob], rows)

        confirm_form = preview.context["confirm_form"]
        self.assertEqual(confirm_form.initial["selected_row_numbers"], "1")
        # "Select all" still offers the name match for a deliberate tick.
        self.assertEqual(preview.context["all_match_row_numbers_csv"], "1,2")

        with (
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[self.admin, alice, bob]),
            patch_freeipa_users(self.admin, alice, bob),
            patch("core.membership_csv_import.missing_required_agreements_for_user_in_group", return_value=[]),
            patch("core.membership_request_workflow.missing_required_agreements_for_user_in_group", return_value=[]),
            patch.object(FreeIPAUser, "add_to_group", autospec=True),
        ):
            self.client.post(
                reverse("admin:core_membershipcsvimportlink_process_import"),
                data={**confirm_form.initial, "enable_name_matching": "on"},
            )

        self.assertTrue(Membership.objects.filter(target_username="alice").exists())
        self.assertFalse(Membership.objects.filter(target_username="bob").exists())

    def test_account_without_a_name_is_not_matched_through_its_username(self) -> None:
        nameless = FreeIPAUser("bobexample", {"uid": ["bobexample"], "mail": ["bobexample@example.org"]})

        preview = self._preview([nameless], "Bob Example,bob@unknown.example.org,Active Member,2024-01-02,individual\n")

        self.assertEqual(len(preview.context["matches"]), 0)
        self.assertEqual(preview.context["skipped"][0].instance.decision_reason, "No FreeIPA user with this email or name")
