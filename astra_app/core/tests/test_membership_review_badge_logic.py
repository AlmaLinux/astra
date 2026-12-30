
from unittest.mock import patch

from django.conf import settings
from django.core.cache import cache
from django.template.loader import render_to_string
from django.test import TestCase
from django.test.client import RequestFactory
from django.urls import reverse
from django.utils import timezone

from core.context_processors import membership_review
from core.freeipa.user import FreeIPAUser
from core.membership import visible_committee_membership_requests
from core.models import AccountInvitation, FreeIPAPermissionGrant, MembershipRequest
from core.permissions import ASTRA_ADD_MEMBERSHIP, ASTRA_VIEW_MEMBERSHIP
from core.tests.utils_test_data import ensure_membership_type, grant_permission


class MembershipReviewBadgeLogicTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        grant_permission(
            settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
            ASTRA_ADD_MEMBERSHIP,
            principal_type=FreeIPAPermissionGrant.PrincipalType.group,
        )
        ensure_membership_type("individual")

    def tearDown(self) -> None:
        cache.clear()
        super().tearDown()

    def test_context_processor_shows_review_counts_to_committee_member(self) -> None:
        MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )
        for username in ("bob", "carol"):
            MembershipRequest.objects.create(
                requested_username=username,
                membership_type_id="individual",
                status=MembershipRequest.Status.on_hold,
            )
        AccountInvitation.objects.create(
            email="accepted@example.com",
            full_name="Accepted User",
            note="",
            invited_by_username="committee",
            accepted_at=timezone.now(),
        )

        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
            },
        )

        rf = RequestFactory()
        request = rf.get("/")
        request.session = {"_freeipa_username": reviewer.username}

        request.user = reviewer
        ctx = membership_review(request)

        self.assertEqual(ctx["membership_requests_pending_count"], 1)
        self.assertEqual(ctx["membership_requests_on_hold_count"], 2)
        self.assertEqual(ctx["account_invitations_accepted_count"], 1)

        # The notification about accepted invitations opens their tab, not the waiting ones.
        page = render_to_string("core/base.html", request=request)
        self.assertInHTML(
            f'<a href="{reverse("account-invitations")}?tab=accepted" class="dropdown-item">'
            '<i class="fas fa-user-check me-2 text-success"></i> Accepted invitations'
            '<span class="float-end text-muted small">1</span></a>',
            page,
        )

    def test_shared_badge_count_owner_counts_workflow_state_rows_and_caches_without_freeipa_lookups(self) -> None:
        from core.membership import get_membership_review_badge_counts
        from core.models import Organization

        MembershipRequest.objects.create(
            requested_username="live-user",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )
        MembershipRequest.objects.create(
            requested_username="orphan-user",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )
        MembershipRequest.objects.create(
            requested_username="hold-user",
            membership_type_id="individual",
            status=MembershipRequest.Status.on_hold,
        )

        org = Organization.objects.create(name="Orphan Org", representative="reviewer")
        MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="individual",
            status=MembershipRequest.Status.on_hold,
        )
        org.delete()
        with (
            patch(
                "core.membership.FreeIPAUser.get_many",
                side_effect=AssertionError("badge counts must stay DB-only on cold-cache recompute"),
            ),
            patch(
                "core.membership.FreeIPAUser.get",
                side_effect=AssertionError("badge counts must stay DB-only on cold-cache recompute"),
            ),
            patch(
                "core.membership.FreeIPAUser.all",
                side_effect=AssertionError("badge counts must stay DB-only on cold-cache recompute"),
            ),
        ):
            counts_one = get_membership_review_badge_counts()
            counts_two = get_membership_review_badge_counts()

        # The queue does not list a deleted organization's request, so neither does the badge.
        self.assertEqual(counts_one, {"pending_count": 2, "on_hold_count": 1})
        self.assertEqual(counts_two, counts_one)

    def test_deleting_a_request_updates_the_cached_badge_counts(self) -> None:
        from core.membership import get_membership_review_badge_counts

        membership_request = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )
        self.assertEqual(get_membership_review_badge_counts()["pending_count"], 1)

        membership_request.delete()

        self.assertEqual(get_membership_review_badge_counts()["pending_count"], 0)

    def test_shared_badge_count_owner_recomputes_when_cache_backend_fails(self) -> None:
        from core.membership import get_membership_review_badge_counts

        MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )

        with (
            patch("core.membership.cache.get", side_effect=RuntimeError("cache down")),
            patch("core.membership.cache.set", side_effect=RuntimeError("cache down")),
            patch(
                "core.membership.FreeIPAUser.get_many",
                side_effect=AssertionError("cache-failure recompute must stay DB-only"),
            ),
            patch(
                "core.membership.FreeIPAUser.get",
                side_effect=AssertionError("cache-failure recompute must stay DB-only"),
            ),
            patch(
                "core.membership.FreeIPAUser.all",
                side_effect=AssertionError("cache-failure recompute must stay DB-only"),
            ),
        ):
            counts = get_membership_review_badge_counts()

        self.assertEqual(counts, {"pending_count": 1, "on_hold_count": 0})

        # Dropping the cached counts is part of saving a request, which must survive the outage too.
        with patch("core.membership.cache.delete", side_effect=RuntimeError("cache down")):
            MembershipRequest.objects.create(requested_username="bob", membership_type_id="individual")

        self.assertEqual(MembershipRequest.objects.count(), 2)

    def test_context_processor_hides_counts_for_view_only_user(self) -> None:
        MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )
        AccountInvitation.objects.create(
            email="accepted@example.com",
            full_name="Accepted User",
            note="",
            invited_by_username="committee",
            accepted_at=timezone.now(),
        )

        grant_permission("viewer", ASTRA_VIEW_MEMBERSHIP)

        viewer = FreeIPAUser(
            "viewer",
            {
                "uid": ["viewer"],
                "mail": ["viewer@example.com"],
                "memberof_group": [],
            },
        )

        rf = RequestFactory()
        request = rf.get("/")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
            request.user = viewer
            ctx = membership_review(request)

        self.assertTrue(ctx["membership_can_view"])
        self.assertFalse(ctx["membership_can_add"])
        self.assertNotIn("membership_requests_pending_count", ctx)
        self.assertNotIn("membership_requests_on_hold_count", ctx)
        self.assertNotIn("account_invitations_accepted_count", ctx)

    def test_visible_committee_membership_requests_accepts_precomputed_live_user_map(self) -> None:
        from core.models import Organization

        live_user = FreeIPAUser(
            "live-user",
            {
                "uid": ["live-user"],
                "mail": ["live-user@example.com"],
                "memberof_group": [],
            },
        )
        org = Organization.objects.create(name="Visible Org", representative="reviewer")
        live_user_request = MembershipRequest.objects.create(
            requested_username="live-user",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )
        orphan_user_request = MembershipRequest.objects.create(
            requested_username="ghost-user",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )
        org_request = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )
        org.delete()
        org_request.refresh_from_db()

        with patch("core.freeipa.user.FreeIPAUser.all", side_effect=AssertionError("should use the provided live-user map")):
            visible_requests = visible_committee_membership_requests(
                [live_user_request, orphan_user_request, org_request],
                live_usernames=[live_user.username],
            )

        self.assertEqual([request.pk for request in visible_requests], [live_user_request.pk])
