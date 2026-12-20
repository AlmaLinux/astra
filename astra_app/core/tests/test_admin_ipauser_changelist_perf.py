from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.tests.utils_test_data import login_as_freeipa, patch_freeipa_users


class AdminIPAUserChangelistTests(TestCase):
    def _get(self, url: str, *, users: list[FreeIPAUser]) -> object:
        login_as_freeipa(self.client, "alice")
        admin_user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})
        with (
            patch_freeipa_users(admin_user, *users),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=users),
            patch("core.freeipa.user.FreeIPAUser.get_client", side_effect=AssertionError("no per-page user_find")),
        ):
            return self.client.get(url)

    def _users(self, count: int) -> list[FreeIPAUser]:
        return [
            FreeIPAUser(f"user{i:03d}", {"uid": [f"user{i:03d}"], "mail": [f"user{i:03d}@example.org"]})
            for i in range(count)
        ]

    def test_changelist_paginates_the_full_cached_listing(self) -> None:
        users = self._users(150)

        first = self._get(reverse("admin:core_ipauser_changelist"), users=users)
        second = self._get(f"{reverse('admin:core_ipauser_changelist')}?p=2", users=users)

        self.assertContains(first, "user000")
        self.assertNotContains(first, "user149")
        self.assertContains(first, "?p=2")
        self.assertContains(second, "user149")
        self.assertNotContains(second, "user000")

    def test_changelist_search_filters_the_listing(self) -> None:
        response = self._get(f"{reverse('admin:core_ipauser_changelist')}?q=user042", users=self._users(150))

        self.assertContains(response, "user042")
        self.assertNotContains(response, "user041")

    def test_url_lookup_filters_are_rejected_instead_of_silently_ignored(self) -> None:
        for query in ("is_active=False", "username=user001"):
            with self.subTest(query=query):
                response = self._get(f"{reverse('admin:core_ipauser_changelist')}?{query}", users=self._users(3))

                self.assertEqual(response.status_code, 302)
                self.assertIn("e=1", response["Location"])

    def test_out_of_range_page_does_not_crash(self) -> None:
        response = self._get(f"{reverse('admin:core_ipauser_changelist')}?p=100000", users=self._users(150))

        self.assertEqual(response.status_code, 302)
