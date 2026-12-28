from unittest.mock import patch

from django.test import Client, TestCase

from core.freeipa.user import FreeIPAUser
from core.models import AccountInvitation, Organization
from core.tests.utils_test_data import patch_freeipa_users
from core.views_auth import PENDING_ACCOUNT_INVITATION_TOKEN_SESSION_KEY


class LoginInviteTokenSemanticsTests(TestCase):
    def test_login_with_an_invite_for_another_email_drops_it_and_says_so(self) -> None:
        client = Client()
        invitation = AccountInvitation.objects.create(
            email="attackers-guest@example.com", invited_by_username="committee"
        )
        token = str(invitation.invitation_token)
        user = FreeIPAUser(
            "alice", {"uid": ["alice"], "givenname": ["Alice"], "sn": ["User"], "mail": ["alice@example.com"]}
        )
        client.get(f"/login/?invite={token}")

        with patch("django.contrib.auth.forms.authenticate", return_value=user), patch_freeipa_users(user):
            resp = client.post("/login/", data={"username": "alice", "password": "pw"}, follow=True)

        invitation.refresh_from_db()
        self.assertIsNone(invitation.accepted_at)
        self.assertEqual(invitation.freeipa_matched_usernames, [])
        self.assertNotIn(PENDING_ACCOUNT_INVITATION_TOKEN_SESSION_KEY, client.session)
        self.assertTrue(any("different email" in str(m) for m in resp.context["messages"]))

    def test_login_from_a_link_whose_invitation_is_gone_still_logs_in(self) -> None:
        user = FreeIPAUser("alice", {"uid": ["alice"], "mail": ["alice@example.com"]})

        with patch("django.contrib.auth.forms.authenticate", return_value=user), patch_freeipa_users(user):
            resp = Client().post("/login/?invite=no-such-invitation", data={"username": "alice", "password": "pw"})

        self.assertEqual(resp.status_code, 302)

    def test_login_with_non_org_invite_marks_invitation_accepted(self) -> None:
        client = Client()

        invitation = AccountInvitation.objects.create(
            email="alice@example.com",
            full_name="Invitee",
            note="",
            invited_by_username="committee",
        )
        token = str(invitation.invitation_token)

        user = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["alice@example.com"],
            },
        )

        with patch("django.contrib.auth.forms.authenticate", return_value=user), patch_freeipa_users(user):
            resp = client.post(
                f"/login/?invite={token}",
                data={
                    "username": "alice",
                    "password": "pw",
                    "invite": token,
                },
                follow=False,
            )

        self.assertEqual(resp.status_code, 302)
        invitation.refresh_from_db()
        self.assertIsNotNone(invitation.accepted_at)
        self.assertIn("alice", invitation.freeipa_matched_usernames)

    def test_login_with_org_linked_invite_keeps_invitation_pending(self) -> None:
        client = Client()

        organization = Organization.objects.create(
            name="Pending Claim Org",
            business_contact_email="invitee@example.com",
        )
        invitation = AccountInvitation.objects.create(
            email="alice@example.com",
            full_name="Invitee",
            note="",
            invited_by_username="committee",
            organization=organization,
        )
        token = str(invitation.invitation_token)

        user = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["alice@example.com"],
            },
        )

        with patch("django.contrib.auth.forms.authenticate", return_value=user), patch_freeipa_users(user):
            resp = client.post(
                f"/login/?invite={token}",
                data={
                    "username": "alice",
                    "password": "pw",
                    "invite": token,
                },
                follow=False,
            )

        self.assertEqual(resp.status_code, 302)
        invitation.refresh_from_db()
        self.assertIsNone(invitation.accepted_at)
        self.assertIn("alice", invitation.freeipa_matched_usernames)
