from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse

from core.freeipa.exceptions import FreeIPAUnavailableError
from core.freeipa.user import FreeIPAUser
from core.tests.utils_test_data import login_as_freeipa, patch_freeipa_users


def _user(username: str) -> FreeIPAUser:
    return FreeIPAUser(username, {"uid": [username], "givenname": ["A"], "sn": ["User"]})


@override_settings(USER_PROFILE_RATE_LIMIT_LIMIT=2, USER_PROFILE_RATE_LIMIT_WINDOW_SECONDS=600)
class UserProfileDetailRateLimitTests(TestCase):
    """Any logged-in account can open profiles, so bulk lookups must be throttled to slow down harvesting."""

    def _get_profiles(self, viewer: str, usernames: list[str], *, committee_viewer: bool = False) -> list[int]:
        login_as_freeipa(self.client, viewer)
        with (
            patch_freeipa_users(_user(viewer)),
            patch(
                "core.freeipa.user.FreeIPAUser.get",
                side_effect=lambda username, **_kwargs: None if username == "ghost" else _user(username),
            ),
            patch("core.views_users._is_membership_committee_viewer", return_value=committee_viewer),
            patch("core.views_users.FreeIPAGroup.all", return_value=[]),
            patch("core.views_users.has_enabled_agreements", return_value=False),
            patch(
                "core.views_users.membership_review_permissions",
                return_value={
                    "membership_can_view": committee_viewer,
                    "membership_can_add": False,
                    "membership_can_change": False,
                    "membership_can_delete": False,
                },
            ),
        ):
            return [
                self.client.get(reverse("api-user-profile-detail", args=[username])).status_code
                for username in usernames
            ]

    def test_other_profiles_are_limited_including_unknown_usernames(self) -> None:
        self.assertEqual(self._get_profiles("alice", ["bob", "ghost", "carol"]), [200, 404, 429])

    def _get_pages(self, viewer: str, usernames: list[str]) -> list[int]:
        """The statuses of the profile pages, each opened as a browser does: the page, then its data."""
        login_as_freeipa(self.client, viewer)
        with (
            patch_freeipa_users(_user(viewer)),
            patch(
                "core.freeipa.user.FreeIPAUser.get",
                side_effect=lambda username, **_kwargs: None if username.startswith("ghost") else _user(username),
            ),
        ):
            return [self.client.get(reverse("user-profile", args=[username])).status_code for username in usernames]

    def test_someone_who_does_not_exist_is_the_404_page(self) -> None:
        self.assertEqual(self._get_pages("alice", ["ghost", "bob"]), [404, 200])

    @override_settings(FREEIPA_FILTERED_USERNAMES=frozenset({"admin"}))
    def test_a_hidden_account_looks_like_someone_who_does_not_exist(self) -> None:
        self.assertEqual(self._get_pages("alice", ["admin"]), [404])

    def test_a_freeipa_outage_is_not_a_404(self) -> None:
        login_as_freeipa(self.client, "alice")
        with (
            patch_freeipa_users(_user("alice")),
            patch("core.freeipa.user.FreeIPAUser.get", side_effect=FreeIPAUnavailableError("down")),
        ):
            response = self.client.get(reverse("user-profile", args=["bob"]))

        self.assertEqual(response.status_code, 503)

    def test_pages_do_not_answer_more_lookups_of_unknown_names_than_the_data_does(self) -> None:
        # Over the limit the page is the same for everyone, and its data request says to wait.
        self.assertEqual(self._get_pages("alice", ["ghost1", "ghost2", "ghost3", "bob"]), [404, 404, 200, 200])
        self.assertEqual(self._get_profiles("alice", ["carol"]), [429])

    def test_the_page_of_someone_who_exists_costs_nothing_beside_its_data(self) -> None:
        self.assertEqual(self._get_pages("alice", ["bob", "carol", "dave"]), [200, 200, 200])
        self.assertEqual(self._get_profiles("alice", ["bob", "carol", "dave"]), [200, 200, 429])

    @override_settings(FREEIPA_FILTERED_USERNAMES=frozenset({"admin", "svc-account"}))
    def test_filtered_system_accounts_are_not_served_to_others_but_their_own_login_still_works(self) -> None:
        self.assertEqual(self._get_profiles("alice", ["admin", "svc-account"], committee_viewer=True), [404, 404])
        self.assertEqual(self._get_profiles("admin", ["admin"]), [200])

    def test_own_profile_does_not_count(self) -> None:
        self.assertEqual(
            self._get_profiles("alice", ["alice", "alice", "alice", "bob", "carol"]),
            [200, 200, 200, 200, 200],
        )

    def test_membership_reviewers_are_not_limited(self) -> None:
        self.assertEqual(
            self._get_profiles("reviewer", ["bob", "carol", "dave"], committee_viewer=True),
            [200, 200, 200],
        )
