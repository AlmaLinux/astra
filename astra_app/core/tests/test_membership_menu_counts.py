"""The menu counts the requests the committee's page lists, without asking FreeIPA about them."""

from typing import override
from unittest.mock import patch

from core.membership import get_membership_review_badge_counts, invalidate_membership_review_badge_cache
from core.models import MembershipRequest, MembershipType, Organization
from core.tests.membership_committee_case import CommitteeTestCase


class MenuCountTests(CommitteeTestCase):
    @override
    def setUp(self) -> None:
        super().setUp()
        self.add_user("alice")
        self.add_user("bob")
        individual = MembershipType.objects.get(code="individual")
        for username, status in (("alice", "pending"), ("ghost", "pending"), ("bob", "on_hold"), ("gone", "on_hold")):
            MembershipRequest.objects.create(requested_username=username, membership_type=individual, status=status)
        organization = Organization.objects.create(name="Gone Org", representative="alice")
        MembershipRequest.objects.create(
            requested_organization=organization, membership_type=MembershipType.objects.get(code="gold")
        )
        organization.delete()

    def _page_counts(self) -> dict[str, int]:
        query = {"page": "1", "page_size": "25"}
        return {
            "pending_count": self.client.get("/api/v1/membership/requests/pending", query).json()["pagination"]["count"],
            "on_hold_count": self.client.get("/api/v1/membership/requests/on-hold", query).json()["pagination"]["count"],
        }

    def test_the_menu_matches_the_page_once_the_page_has_been_read(self) -> None:
        # Deleted organizations are known from the database alone.
        self.assertEqual(get_membership_review_badge_counts(), {"pending_count": 2, "on_hold_count": 2})
        self.assertEqual(self.fetched, [])

        page = self._page_counts()

        self.assertEqual(page, {"pending_count": 1, "on_hold_count": 1})
        self.assertEqual(get_membership_review_badge_counts(), page)
        # A recompute, as after any change to a request, keeps what the page found.
        invalidate_membership_review_badge_cache()
        self.fetched.clear()
        self.assertEqual(get_membership_review_badge_counts(), page)
        self.assertEqual(self.fetched, [])

    def test_a_new_request_is_counted_and_an_outage_forgets_nothing(self) -> None:
        self._page_counts()
        MembershipRequest.objects.create(requested_username="ghost2", membership_type_id="individual")

        self.assertEqual(get_membership_review_badge_counts()["pending_count"], 2)

        # With no account readable, the page lists nobody; that must not read as "all deleted".
        before = get_membership_review_badge_counts()
        with patch("core.freeipa.user.FreeIPAUser.get_many", side_effect=RuntimeError("FreeIPA is down")):
            self.assertEqual(self._page_counts(), {"pending_count": 0, "on_hold_count": 0})

        self.assertEqual(get_membership_review_badge_counts(), before)
