
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.permissions import ASTRA_CHANGE_MEMBERSHIP
from core.tests.utils_test_data import grant_permission, login_as_freeipa


class OrganizationCreateRepresentativesTests(TestCase):
    def test_representatives_search_requires_membership_add_or_change_permission(self) -> None:
        url = reverse("api-organization-representatives-search")

        login_as_freeipa(self.client, "alice")

        def get_user(username: str):
            return FreeIPAUser(username, {"uid": [username], "memberof_group": []})

        with patch("core.freeipa.user.FreeIPAUser.get", side_effect=get_user):
            resp = self.client.get(url, {"q": "bo"})
            self.assertEqual(resp.status_code, 403)
            self.assertEqual(resp.json().get("error"), "Permission denied.")

        grant_permission("reviewer", ASTRA_CHANGE_MEMBERSHIP)
        login_as_freeipa(self.client, "reviewer")

        bob = FreeIPAUser("bob", {"uid": ["bob"], "displayname": ["Bob Example"], "memberof_group": []})
        bobby = FreeIPAUser("bobby", {"uid": ["bobby"], "memberof_group": []})
        helper_calls: list[dict[str, object]] = []

        def fake_search_freeipa_users(
            *,
            query: str,
            limit: int,
            exclude_usernames=None,
        ) -> list[FreeIPAUser]:
            helper_calls.append(
                {
                    "query": query,
                    "limit": limit,
                    "exclude_usernames": set(exclude_usernames or set()),
                }
            )
            return [bob, bobby]

        with (
            patch("core.freeipa.user.FreeIPAUser.get", side_effect=get_user),
            patch("core.views_organizations.search_freeipa_users", side_effect=fake_search_freeipa_users),
        ):
            resp = self.client.get(url, {"q": "bo"})
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(
                resp.json(),
                {
                    "users": [
                        {"username": "bob", "full_name": "Bob Example"},
                        {"username": "bobby", "full_name": "bobby"},
                    ]
                },
            )

        self.assertEqual(
            helper_calls,
            [
                {
                    "query": "bo",
                    "limit": 20,
                    "exclude_usernames": set(),
                }
            ],
        )
