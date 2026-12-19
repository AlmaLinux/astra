
import datetime
from unittest.mock import ANY, patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from post_office.models import EmailTemplate

from core.freeipa.user import FreeIPAUser
from core.models import Candidate, Election, Membership, MembershipType, VotingCredential
from core.permissions import ASTRA_ADD_ELECTION
from core.tests.utils_test_data import FAR_FUTURE, ensure_core_categories, grant_permission, login_as_freeipa
from core.views_send_mail import _CSV_SESSION_KEY


class _CoreCategoriesTestCase(TestCase):
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()


class ElectionDetailAdminControlsTests(_CoreCategoriesTestCase):
    def test_vote_button_shows_email_hint(self) -> None:
        login_as_freeipa(self.client, "viewer")

        now = timezone.now()
        election = Election.objects.create(
            name="Board election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )
        Candidate.objects.create(
            election=election,
            freeipa_username="alice",
            nominated_by="nominator",
        )

        voter_type = MembershipType.objects.create(
            code="voter",
            name="Voter",
            votes=1,
            category_id="individual",
            enabled=True,
        )
        Membership.objects.create(
            target_username="viewer",
            membership_type=voter_type,
            created_at=election.start_datetime - datetime.timedelta(days=1),
            expires_at=FAR_FUTURE,
        )

        VotingCredential.objects.create(
            election=election,
            public_id="cred-viewer",
            freeipa_username="viewer",
            weight=1,
        )

        viewer = FreeIPAUser(
            "viewer",
            {
                "uid": ["viewer"],
                "mail": ["viewer@example.com"],
                "memberof_group": [],
            },
        )

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
            resp = self.client.get(reverse("election-detail", args=[election.id]))
            api_resp = self.client.get(reverse("api-election-detail-page", args=[election.id]))

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, reverse("api-election-detail-page", args=[election.id]))

        self.assertEqual(api_resp.status_code, 200)
        self.assertEqual(api_resp.json()["election"]["viewer_email"], "viewer@example.com")

    def test_shows_eligible_voters_and_allows_resend(self) -> None:
        login_as_freeipa(self.client, "viewer")

        grant_permission("viewer", ASTRA_ADD_ELECTION)

        now = timezone.now()
        election = Election.objects.create(
            name="Admin election",
            description="",
            start_datetime=now,
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )
        Candidate.objects.create(
            election=election,
            freeipa_username="alice",
            nominated_by="nominator",
        )

        voter_type = MembershipType.objects.create(
            code="voter",
            name="Voter",
            votes=1,
            category_id="individual",
        )
        Membership.objects.create(
            target_username="alice",
            membership_type=voter_type,
            created_at=election.start_datetime - datetime.timedelta(days=200),
            expires_at=FAR_FUTURE,
        )

        viewer = FreeIPAUser(
            "viewer",
            {
                "uid": ["viewer"],
                "mail": ["viewer@example.com"],
                "memberof_group": [],
            },
        )
        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "displayname": ["Alice User"],
                "mail": ["alice@example.com"],
                "memberof_group": [],
            },
        )

        def _get_user(username: str):
            if username == "viewer":
                return viewer
            if username == "alice":
                return alice
            if username == "nominator":
                return FreeIPAUser("nominator", {"uid": ["nominator"], "displayname": ["Nom"], "memberof_group": []})
            return None

        with patch("core.freeipa.user.FreeIPAUser.get", side_effect=_get_user):
            resp = self.client.get(reverse("election-detail", args=[election.id]))
            api_resp = self.client.get(reverse("api-election-detail-eligible-voters", args=[election.id]))

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, reverse("api-election-detail-eligible-voters", args=[election.id]))
        self.assertContains(resp, reverse("api-election-send-mail-credentials", args=[election.id]))

        self.assertEqual(api_resp.status_code, 200)
        payload = api_resp.json()["eligible_voters"]
        self.assertEqual([item["username"] for item in payload["items"]], ["alice"])
        self.assertEqual(payload["usernames"], ["alice"])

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
        Candidate.objects.create(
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

    def test_resend_uses_existing_credentials_when_present(self) -> None:
        login_as_freeipa(self.client, "viewer")

        grant_permission("viewer", ASTRA_ADD_ELECTION)

        now = timezone.now()
        election = Election.objects.create(
            name="Resend existing credentials election",
            description="",
            start_datetime=now,
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )
        Candidate.objects.create(
            election=election,
            freeipa_username="alice",
            nominated_by="nominator",
        )

        voter_type = MembershipType.objects.create(
            code="voter",
            name="Voter",
            votes=1,
            category_id="individual",
            enabled=True,
        )
        Membership.objects.create(
            target_username="alice",
            membership_type=voter_type,
            created_at=election.start_datetime - datetime.timedelta(days=200),
            expires_at=FAR_FUTURE,
        )

        VotingCredential.objects.create(
            election=election,
            public_id="cred-alice-existing",
            freeipa_username="alice",
            weight=5,
        )

        viewer = FreeIPAUser(
            "viewer",
            {
                "uid": ["viewer"],
                "mail": ["viewer@example.com"],
                "memberof_group": [],
            },
        )
        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "displayname": ["Alice User"],
                "mail": ["alice@example.com"],
                "memberof_group": [],
            },
        )

        def _get_user(username: str, respect_privacy: bool = True):
            if username == "viewer":
                return viewer
            if username == "alice":
                return alice
            if username == "nominator":
                return FreeIPAUser("nominator", {"uid": ["nominator"], "displayname": ["Nom"], "memberof_group": []})
            return None

        with (
            patch("core.freeipa.user.FreeIPAUser.get", side_effect=_get_user),
            patch(
                "core.views_elections.lifecycle.elections_services.send_voting_credential_email",
                autospec=True,
                return_value=None,
            ) as send_mock,
        ):
            resp = self.client.post(
                reverse("api-election-send-mail-credentials", args=[election.id]),
                data={"username": "alice"},
            )

        self.assertEqual(resp.status_code, 200)
        send_mock.assert_called_once_with(
            election=election,
            username="alice",
            email="alice@example.com",
            credential_public_id="cred-alice-existing",
            tz_name=None,
            user=ANY,
            subject_template=None,
            html_template=None,
            text_template=None,
            include_credentials=True,
            priority="high",
            commit=False,
        )
        self.assertIsNone(self.client.session.get(_CSV_SESSION_KEY))


class ElectionVoteNoJsFallbackTests(_CoreCategoriesTestCase):
    def test_vote_submit_accepts_username_ranking(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Vote fallback election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )
        c1 = Candidate.objects.create(
            election=election,
            freeipa_username="alice",
            nominated_by="nominator",
        )
        c2 = Candidate.objects.create(
            election=election,
            freeipa_username="bob",
            nominated_by="nominator",
        )

        cred = VotingCredential.objects.create(
            election=election,
            public_id="cred-1",
            freeipa_username="voter1",
            weight=1,
        )

        voter_type = MembershipType.objects.create(
            code="voter",
            name="Voter",
            votes=1,
            category_id="individual",
            enabled=True,
        )
        Membership.objects.create(
            target_username="voter1",
            membership_type=voter_type,
            created_at=election.start_datetime - datetime.timedelta(days=1),
            expires_at=FAR_FUTURE,
        )

        login_as_freeipa(self.client, "voter1")

        voter1 = FreeIPAUser("voter1", {"uid": ["voter1"], "memberof_group": []})

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=voter1),
            patch("core.views_utils.has_signed_coc", return_value=True),
        ):
            resp = self.client.post(
                reverse("api-election-vote-submit", args=[election.id]),
                data={
                    "credential_public_id": cred.public_id,
                    "ranking_usernames": f"{c1.freeipa_username},{c2.freeipa_username}",
                },
            )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json().get("ok"))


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
