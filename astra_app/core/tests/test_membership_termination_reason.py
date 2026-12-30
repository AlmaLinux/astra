"""Ending a membership takes a reason, kept for the committee and never shown to the member."""

import datetime
from unittest.mock import patch

from django.urls import reverse
from django.utils import timezone

from core.membership_request_workflow import grant_direct_membership
from core.models import Membership, MembershipType, Note, Organization
from core.tests.membership_committee_case import CommitteeTestCase
from core.tests.utils_test_data import login_as_freeipa

_REASON = "The mirror has been offline since October."


class TerminationReasonTests(CommitteeTestCase):
    def _membership(self, *, username: str = "", organization: Organization | None = None) -> Membership:
        return grant_direct_membership(
            actor_username="reviewer",
            membership_type=MembershipType.objects.get(code="gold" if organization else "individual"),
            starts_at=None,
            expires_at=timezone.now() + datetime.timedelta(days=30),
            target_username=username,
            target_organization=organization,
            verify_representative=False,
        )

    def test_a_reason_is_required_and_becomes_a_committee_note_the_member_never_sees(self) -> None:
        self.add_user("alice")
        membership = self._membership(username="alice")
        url = reverse("api-membership-terminate", args=[membership.pk])

        response = self.client.post(url, data={"confirm": "alice", "reason": "  "})

        self.assertEqual(response.status_code, 400)
        self.assertIn("reason", response.json()["errors"])
        self.assertTrue(Membership.objects.filter(pk=membership.pk).exists())

        response = self.client.post(url, data={"confirm": "alice", "reason": _REASON})

        self.assertEqual(response.status_code, 200)
        note = Note.objects.get(action__type="terminated")
        self.assertEqual(note.content, _REASON)

        self.client = self.client_class()
        login_as_freeipa(self.client, "alice")
        self.enterContext(patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]))
        self.enterContext(patch("core.freeipa.user.FreeIPAUser.otp_tokens", return_value=[]))
        self.enterContext(patch("core.forms_security.password_min_length", return_value=12))
        for url in (
            reverse("api-settings-detail") + "?tab=membership",
            reverse("api-user-profile-detail", args=["alice"]),
            reverse("api-membership-request-detail", args=[note.membership_request_id]),
        ):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertNotContains(response, "offline since October")

    def test_an_organization_sponsorship_needs_the_reason_too(self) -> None:
        self.add_user("rep")
        organization = Organization.objects.create(name="Acme", representative="rep")
        membership = self._membership(organization=organization)
        url = reverse("api-membership-terminate", args=[membership.pk])

        self.assertEqual(self.client.post(url, data={"confirm": "Acme"}).status_code, 400)
        response = self.client.post(url, data={"confirm": "Acme", "reason": _REASON})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Note.objects.get(action__type="terminated").content, _REASON)
