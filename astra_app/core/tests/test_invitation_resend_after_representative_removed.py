from types import SimpleNamespace
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase
from django.utils import timezone

from core.models import AccountInvitation, Organization
from core.organization_representative_transition import apply_organization_representative_transition
from core.tests.utils_test_data import login_as_freeipa, make_freeipa_user, patch_freeipa_users


class InvitationResendAfterRepresentativeRemovedTests(TestCase):
    def _set_representative(self, organization: Organization, username: str) -> None:
        """Each change rotates the claim secret, as the real claim and removal flows do."""
        apply_organization_representative_transition(
            organization_id=organization.pk,
            new_representative=username,
            caller_label="test",
            actor_username="committee",
            persist_changes=lambda locked: locked.save(),
        )

    def _resend(self, invitation: AccountInvitation):
        login_as_freeipa(self.client, "committee")
        committee = make_freeipa_user(
            "committee", email="committee@example.com", groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]
        )
        with (
            patch_freeipa_users(committee),
            patch("core.views_invitations_api.find_account_invitation_matches", return_value=[]),
            patch("core.account_invitations.queue_templated_email", return_value=SimpleNamespace(id=456)) as queue,
        ):
            response = self.client.post(
                f"/api/v1/membership/invitations/{invitation.pk}/resend", HTTP_ACCEPT="application/json"
            )
        return response, queue

    def test_a_dismissed_claim_invitation_is_not_resent_after_its_contact_was_removed_as_representative(self) -> None:
        organization = Organization.objects.create(name="Org", business_contact_email="contact@example.com")
        invitation = AccountInvitation.objects.create(
            email="contact@example.com",
            invited_by_username="committee",
            email_template_name=settings.ORG_CLAIM_INVITATION_EMAIL_TEMPLATE_NAME,
            organization=organization,
            dismissed_at=timezone.now(),
            dismissed_by_username="committee",
        )
        self._set_representative(organization, "contact")
        self._set_representative(organization, "")

        response, queue = self._resend(invitation)

        self.assertEqual(response.status_code, 400)
        queue.assert_not_called()
        invitation.refresh_from_db()
        self.assertIsNotNone(invitation.dismissed_at)

    def test_resend_does_not_reopen_a_dismissed_invitation(self) -> None:
        invitation = AccountInvitation.objects.create(
            email="plain@example.com", invited_by_username="committee", dismissed_at=timezone.now()
        )

        response, queue = self._resend(invitation)

        self.assertEqual(response.status_code, 400)
        queue.assert_not_called()
        invitation.refresh_from_db()
        self.assertIsNotNone(invitation.dismissed_at)

    def test_a_pending_claim_invitation_for_a_claimed_organization_is_not_resent(self) -> None:
        organization = Organization.objects.create(name="Org", business_contact_email="contact@example.com")
        invitation = AccountInvitation.objects.create(
            email="contact@example.com",
            invited_by_username="committee",
            email_template_name=settings.ORG_CLAIM_INVITATION_EMAIL_TEMPLATE_NAME,
            organization=organization,
        )
        self._set_representative(organization, "someone")

        response, queue = self._resend(invitation)

        self.assertEqual(response.status_code, 400)
        queue.assert_not_called()
