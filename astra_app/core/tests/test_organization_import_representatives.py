import csv
import hashlib
import io
from typing import Any
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.models import Organization
from core.tests.utils_test_data import login_as_freeipa, patch_freeipa_users

_HEADERS = ["name", "business_contact_name", "business_contact_email", "website", "country_code"]


def _row_key(name: str, business_email: str) -> str:
    return hashlib.sha256("|".join([name, "US", business_email, ""]).encode()).hexdigest()[:16]


class OrganizationImportRepresentativeTests(TestCase):
    """The representative is whoever the admin picked in the preview, including nobody."""

    def setUp(self) -> None:
        super().setUp()
        login_as_freeipa(self.client, "alex")
        self.users = [
            FreeIPAUser("alex", {"uid": ["alex"], "mail": ["alex@example.com"], "memberof_group": ["admins"]}),
            FreeIPAUser("alice", {"uid": ["alice"], "mail": ["shared@example.com"]}),
        ]

    def _post(self, url_name: str, data: dict[str, Any]) -> Any:
        with (
            patch_freeipa_users(*self.users),
            patch("core.organization_csv_import.FreeIPAUser.all", return_value=self.users),
            patch("core.organization_csv_import.FreeIPAUser.find_usernames_by_email", return_value=[]),
        ):
            return self.client.post(reverse(url_name), data=data)

    def _preview(self, names: list[str]) -> Any:
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(_HEADERS)
        for name in names:
            writer.writerow([name, "Biz", "shared@example.com", f"https://{name.lower()}.example.com", "US"])
        upload = SimpleUploadedFile("orgs.csv", buffer.getvalue().encode(), content_type="text/csv")
        return self._post(
            "admin:core_organizationcsvimportlink_import",
            {"resource": "0", "format": "0", "import_file": upload},
        )

    def test_unclaimed_choice_beats_the_contact_email_suggestion(self) -> None:
        preview = self._preview(["Acme"])
        self.assertContains(preview, '<option value="alice" selected>')

        confirm_data = dict(preview.context["confirm_form"].initial)
        confirm_data[f"representative_for_{_row_key('Acme', 'shared@example.com')}"] = ""
        confirm = self._post("admin:core_organizationcsvimportlink_process_import", confirm_data)

        self.assertEqual(confirm.status_code, 302)
        self.assertEqual(Organization.objects.get(name="Acme").representative, "")

    def test_preview_shows_why_the_representative_was_suggested(self) -> None:
        preview = self._preview(["Acme"])

        self.assertContains(preview, "business contact email")

    def test_preview_skips_a_second_row_that_would_reuse_the_representative(self) -> None:
        preview = self._preview(["Acme", "Globex"])

        self.assertEqual([row.instance.csv_name for row in preview.context["matches"]], ["Acme"])
        skipped = preview.context["skipped"]
        self.assertEqual([row.instance.csv_name for row in skipped], ["Globex"])
        self.assertEqual(skipped[0].instance.decision_reason, "Representative already represents another organization")
