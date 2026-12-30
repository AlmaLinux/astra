from unittest.mock import patch

from django.conf import settings
from django.core.cache import cache
from django.test import RequestFactory, TestCase

from core import views_users
from core.freeipa.user import FreeIPAUser
from core.models import FreeIPAPermissionGrant, MembershipRequest
from core.permissions import ASTRA_ADD_MEMBERSHIP
from core.tests.utils_test_data import (
    ensure_core_categories,
    ensure_membership_type,
    grant_permission,
)


class UserProfileFreeIPARequestFanoutTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()

        grant_permission(
            settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
            ASTRA_ADD_MEMBERSHIP,
            principal_type=FreeIPAPermissionGrant.PrincipalType.group,
        )

        ensure_membership_type("individual")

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

        def profile_user_only(username: str, **_kwargs: object) -> FreeIPAUser:
            # The page looks up whose profile it is, and nobody else.
            if username != "alice":
                raise AssertionError("cold-cache profile render must not use badge FreeIPA get lookups")
            return FreeIPAUser("alice", {"uid": ["alice"]})

        with (
            patch(
                "core.membership.FreeIPAUser.get_many",
                side_effect=AssertionError("cold-cache profile render must not fan out badge usernames"),
            ),
            patch("core.membership.FreeIPAUser.get", side_effect=profile_user_only),
            patch(
                "core.membership.FreeIPAUser.all",
                side_effect=AssertionError("cold-cache profile render must not use badge FreeIPA all lookups"),
            ),
            patch("core.views_users.FreeIPAGroup.all", return_value=[]),
            patch("core.views_users.has_enabled_agreements", return_value=False),
        ):
            response = views_users.user_profile(request, "alice")

        self.assertEqual(response.status_code, 200)
