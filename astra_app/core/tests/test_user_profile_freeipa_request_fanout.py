from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.conf import settings
from django.core.cache import cache
from django.test import RequestFactory, TestCase

from core import views_users
from core.freeipa.user import FreeIPAUser
from core.models import FreeIPAPermissionGrant, MembershipRequest, MembershipType
from core.permissions import ASTRA_ADD_MEMBERSHIP, ASTRA_VIEW_MEMBERSHIP
from core.tests.utils_test_data import ensure_core_categories, grant_permission


class UserProfileFreeIPARequestFanoutTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()

        grant_permission(
            settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
            ASTRA_ADD_MEMBERSHIP,
            principal_type=FreeIPAPermissionGrant.PrincipalType.group,
        )
        grant_permission("viewer", ASTRA_VIEW_MEMBERSHIP)

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )

        self.factory = RequestFactory()

    def tearDown(self) -> None:
        cache.clear()
        super().tearDown()

    def _reviewer_user(self) -> FreeIPAUser:
        return FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
            },
        )

    def _target_user(self, username: str = "alice") -> FreeIPAUser:
        return FreeIPAUser(
            username,
            {
                "uid": [username],
                "givenname": [username.title()],
                "sn": ["Example"],
                "displayname": [f"{username.title()} Example"],
                "mail": [f"{username}@example.com"],
                "memberof_group": [],
                "fasIsPrivate": ["FALSE"],
            },
        )

    def _request_for_user(self, user: object, *, username: str = "alice"):
        request = self.factory.get(f"/user/{username}/")
        request.user = user
        viewer_username = ""
        if hasattr(user, "username"):
            viewer_username = str(user.username or "").strip()
        request.session = {"_freeipa_username": viewer_username}
        return request

    def test_reviewer_profile_render_cold_cache_avoids_badge_username_fanout(self) -> None:
        MembershipRequest.objects.create(
            requested_username="alpha",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )
        MembershipRequest.objects.create(
            requested_username="beta",
            membership_type_id="individual",
            status=MembershipRequest.Status.on_hold,
        )

        request = self._request_for_user(self._reviewer_user())

        with (
            patch(
                "core.membership.FreeIPAUser.find_lightweight_by_usernames",
                side_effect=AssertionError("cold-cache profile render must not fan out badge usernames"),
            ),
            patch(
                "core.membership.FreeIPAUser.get",
                side_effect=AssertionError("cold-cache profile render must not use badge FreeIPA get lookups"),
            ),
            patch(
                "core.membership.FreeIPAUser.all",
                side_effect=AssertionError("cold-cache profile render must not use badge FreeIPA all lookups"),
            ),
            patch("core.views_users._get_full_user", return_value=self._target_user("alice")),
            patch("core.views_users.FreeIPAGroup.all", return_value=[]),
            patch("core.views_users.has_enabled_agreements", return_value=False),
        ):
            response = views_users.user_profile(request, "alice")

        self.assertEqual(response.status_code, 200)

    def test_reviewer_profile_render_after_badge_cache_expiry_avoids_badge_username_fanout(self) -> None:
        from core.membership import get_membership_review_badge_counts

        MembershipRequest.objects.create(
            requested_username="alpha",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )
        MembershipRequest.objects.create(
            requested_username="beta",
            membership_type_id="individual",
            status=MembershipRequest.Status.on_hold,
        )

        warmed_counts = get_membership_review_badge_counts()
        self.assertEqual(warmed_counts, {"pending_count": 1, "on_hold_count": 1})
        cache.delete("membership_review_badge_counts:v1")

        request = self._request_for_user(self._reviewer_user())

        with (
            patch(
                "core.membership.FreeIPAUser.find_lightweight_by_usernames",
                side_effect=AssertionError("expired-cache profile render must not fan out badge usernames"),
            ),
            patch(
                "core.membership.FreeIPAUser.get",
                side_effect=AssertionError("expired-cache profile render must not use badge FreeIPA get lookups"),
            ),
            patch(
                "core.membership.FreeIPAUser.all",
                side_effect=AssertionError("expired-cache profile render must not use badge FreeIPA all lookups"),
            ),
            patch("core.views_users._get_full_user", return_value=self._target_user("alice")),
            patch("core.views_users.FreeIPAGroup.all", return_value=[]),
            patch("core.views_users.has_enabled_agreements", return_value=False),
        ):
            response = views_users.user_profile(request, "alice")

        self.assertEqual(response.status_code, 200)

    def test_reviewer_profile_render_when_badge_cache_backend_fails_avoids_badge_username_fanout(self) -> None:
        MembershipRequest.objects.create(
            requested_username="alpha",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )

        request = self._request_for_user(self._reviewer_user())
        failing_cache = Mock()
        failing_cache.get.side_effect = RuntimeError("cache down")
        failing_cache.set.side_effect = RuntimeError("cache down")

        with (
            patch("core.membership.cache", failing_cache),
            patch(
                "core.membership.FreeIPAUser.find_lightweight_by_usernames",
                side_effect=AssertionError("cache-failure profile render must not fan out badge usernames"),
            ),
            patch(
                "core.membership.FreeIPAUser.get",
                side_effect=AssertionError("cache-failure profile render must not use badge FreeIPA get lookups"),
            ),
            patch(
                "core.membership.FreeIPAUser.all",
                side_effect=AssertionError("cache-failure profile render must not use badge FreeIPA all lookups"),
            ),
            patch("core.views_users._get_full_user", return_value=self._target_user("alice")),
            patch("core.views_users.FreeIPAGroup.all", return_value=[]),
            patch("core.views_users.has_enabled_agreements", return_value=False),
        ):
            response = views_users.user_profile(request, "alice")

        self.assertEqual(response.status_code, 200)

    def test_membership_view_only_profile_render_does_not_compute_badge_counts(self) -> None:
        viewer = SimpleNamespace(
            username="viewer",
            is_authenticated=True,
            get_username=lambda: "viewer",
            groups_list=[],
            has_perm=lambda permission: permission == ASTRA_VIEW_MEMBERSHIP,
        )
        request = self._request_for_user(viewer)

        with (
            patch(
                "core.context_processors.get_membership_review_badge_counts",
                side_effect=AssertionError("view-only profile render must not compute reviewer badge counts"),
            ),
            patch("core.views_users._get_full_user", return_value=self._target_user("alice")),
            patch("core.views_users.FreeIPAGroup.all", return_value=[]),
            patch("core.views_users.has_enabled_agreements", return_value=False),
        ):
            response = views_users.user_profile(request, "alice")

        self.assertEqual(response.status_code, 200)

    def test_user_profile_detail_committee_fallback_stays_cold_when_request_user_groups_are_present(self) -> None:
        reviewer = SimpleNamespace(
            username="reviewer",
            is_authenticated=True,
            get_username=lambda: "reviewer",
            groups_list=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
        )
        request = self._request_for_user(reviewer)

        with (
            patch(
                "core.views_users.FreeIPAUser.get",
                side_effect=AssertionError("groups_list should keep the committee fallback cold"),
            ),
            patch("core.views_users._get_full_user", return_value=self._target_user("alice")),
            patch("core.views_users.FreeIPAGroup.all", return_value=[]),
            patch("core.views_users.has_enabled_agreements", return_value=False),
            patch(
                "core.views_users.membership_review_permissions",
                return_value={
                    "membership_can_view": True,
                    "membership_can_add": False,
                    "membership_can_change": False,
                    "membership_can_delete": False,
                },
            ),
        ):
            response = views_users.user_profile_detail_api(request, "alice")

        self.assertEqual(response.status_code, 200)

    def test_user_profile_detail_does_not_fetch_viewer_when_groups_are_missing(self) -> None:
        reviewer = self._reviewer_user()
        request_user = SimpleNamespace(
            username="reviewer",
            is_authenticated=True,
            get_username=lambda: "reviewer",
        )
        request = self._request_for_user(request_user)

        with (
            patch("core.views_users.FreeIPAUser.get", return_value=reviewer) as get_mock,
            patch("core.views_users._get_full_user", return_value=self._target_user("alice")),
            patch("core.views_users.FreeIPAGroup.all", return_value=[]),
            patch("core.views_users.has_enabled_agreements", return_value=False),
            patch(
                "core.views_users.membership_review_permissions",
                return_value={
                    "membership_can_view": True,
                    "membership_can_add": False,
                    "membership_can_change": False,
                    "membership_can_delete": False,
                },
            ),
        ):
            response = views_users.user_profile_detail_api(request, "alice")

        self.assertEqual(response.status_code, 200)
        # Committee visibility comes from membership_review_permissions, not a viewer lookup.
        get_mock.assert_not_called()
