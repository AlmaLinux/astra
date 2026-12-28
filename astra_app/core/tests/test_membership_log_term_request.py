import datetime

from django.test import TestCase

from core.models import MembershipLog, MembershipRequest
from core.tests.test_membership_dues import MembershipDuesTestMixin


class LifecycleLogTermRequestTests(MembershipDuesTestMixin, TestCase):
    """Expiry changes and terminations are filed under the request that granted the term,
    so the audit log links them to the membership like every other event."""

    def test_sponsorship_expiry_changes_and_termination_use_the_term_request(self) -> None:
        membership = self._active_gold()
        term_request = MembershipRequest.objects.get(requested_organization=self.organization)
        # A pending renewal is not the term being changed.
        self._request(self.gold)

        expiry_log = MembershipLog.create_for_expiry_change(
            actor_username="committee",
            membership_type=self.gold,
            expires_at=membership.expires_at + datetime.timedelta(days=10),
            target_organization=self.organization,
        )
        termination_log = MembershipLog.create_for_termination(
            actor_username="committee",
            membership_type=self.gold,
            target_organization=self.organization,
        )

        self.assertEqual(expiry_log.membership_request, term_request)
        self.assertEqual(termination_log.membership_request, term_request)
