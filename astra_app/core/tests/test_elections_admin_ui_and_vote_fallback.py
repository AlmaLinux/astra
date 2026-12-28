
import datetime
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from post_office.models import EmailTemplate

from core.freeipa.user import FreeIPAUser
from core.models import Candidate, Election
from core.permissions import ASTRA_ADD_ELECTION
from core.tests.utils_test_data import (
    ensure_core_categories,
    grant_permission,
    login_as_freeipa,
    seed_row,
)


class _CoreCategoriesTestCase(TestCase):
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()


class ElectionDetailAdminControlsTests(_CoreCategoriesTestCase):
    def test_resend_credentials_api_reports_missing_credentials(self) -> None:
        login_as_freeipa(self.client, "viewer")

        grant_permission("viewer", ASTRA_ADD_ELECTION)

        now = timezone.now()
        election = Election.objects.create(
            name="Resend credentials error redirect election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )
        seed_row(Candidate,
            election=election,
            freeipa_username="alice",
            nominated_by="nominator",
        )

        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "mail": ["viewer@example.com"], "memberof_group": []})
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
            response = self.client.post(
                reverse("api-election-send-mail-credentials", args=[election.id]),
                data={"username": "alice"},
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json()["error"],
            "No voting credentials exist for this election. Credentials are issued only at election start (draft -> open).",
        )



class ElectionEditEmailTemplateActionsTests(_CoreCategoriesTestCase):
    def test_election_manager_without_send_mail_cannot_overwrite_or_create_templates(self) -> None:
        login_as_freeipa(self.client, "viewer")
        grant_permission("viewer", ASTRA_ADD_ELECTION)
        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})
        tpl = EmailTemplate.objects.create(
            name="Election Template",
            subject="Old subject",
            html_content="<p>Old</p>",
            content="Old text",
        )
        content = {"subject": "New subject", "html_content": "<p>New</p>", "text_content": "New text"}

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
            save_resp = self.client.post(reverse("api-email-template-edit", kwargs={"template_id": tpl.pk}), data=content)
            save_as_resp = self.client.post(reverse("api-email-template-create"), data={"name": "New Election Template", **content})

        self.assertEqual(save_resp.status_code, 403)
        self.assertEqual(save_as_resp.status_code, 403)
        tpl.refresh_from_db()
        self.assertEqual(tpl.subject, "Old subject")
        self.assertFalse(EmailTemplate.objects.filter(name="New Election Template").exists())


class UnifiedEmailPreviewTests(_CoreCategoriesTestCase):
    def test_election_preview_endpoint_renders(self) -> None:
        login_as_freeipa(self.client, "editor")
        grant_permission("editor", ASTRA_ADD_ELECTION)

        now = timezone.now()
        election = Election.objects.create(
            name="Preview election",
            description="",
            start_datetime=now,
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.draft,
        )

        editor = FreeIPAUser(
            "editor",
            {
                "uid": ["editor"],
                "mail": ["editor@example.com"],
                "memberof_group": [],
            },
        )

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=editor):
            resp = self.client.post(
                reverse("api-election-email-render-preview", args=[election.id]),
                data={
                    "subject": "Hello {{ username }}",
                    "html_content": "<p>{{ election_name }}</p>",
                    "text_content": "{{ election_name }}",
                },
            )

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertIn("Preview election", payload.get("text", ""))
