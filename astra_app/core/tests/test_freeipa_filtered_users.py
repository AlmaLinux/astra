
from unittest.mock import Mock, patch

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.freeipa_directory import search_freeipa_users
from core.tests.utils_test_data import login_as_freeipa


class FreeIPAFilteredUsersTests(TestCase):
    def setUp(self) -> None:
        cache.delete("freeipa_users_all")

    @override_settings(
        FREEIPA_SERVICE_USER="svc",
        FREEIPA_FILTERED_USERNAMES=frozenset({"admin", "svc"}),
    )
    def test_all_excludes_filtered_usernames(self) -> None:
        client = Mock()
        client.user_find.return_value = {
            "result": [
                {"uid": ["admin"]},
                {"uid": ["svc"]},
                {"uid": ["alice"]},
            ]
        }

        with patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True, return_value=client):
            users = FreeIPAUser.all()

        self.assertEqual([u.username for u in users], ["alice"])

    @override_settings(FREEIPA_FILTERED_USERNAMES=frozenset({"admin", "svc"}))
    def test_search_excludes_filtered_usernames(self) -> None:
        client = Mock()
        client.user_find.return_value = {"result": [{"uid": ["admin"]}, {"uid": ["adam"]}]}

        with patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True, return_value=client):
            users = search_freeipa_users(query="ad", limit=10)

        self.assertEqual([u.username for u in users], ["adam"])

    @override_settings(FREEIPA_FILTERED_USERNAMES=frozenset({"admin", "svc"}))
    def test_admin_changelist_excludes_filtered_usernames(self) -> None:
        login_as_freeipa(self.client, "alice")
        viewer = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})
        client = Mock()
        client.user_find.return_value = {"result": [{"uid": ["svc"]}, {"uid": ["bobby"]}]}

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer),
            patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True, return_value=client),
        ):
            response = self.client.get(reverse("admin:auth_ipauser_changelist"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "bobby")
        self.assertNotContains(response, "/admin/auth/ipauser/svc/")

    @override_settings(
        FREEIPA_SERVICE_USER="svc",
        FREEIPA_FILTERED_USERNAMES=frozenset({"admin", "svc"}),
    )
    def test_get_still_returns_filtered_user(self) -> None:
        client = Mock()
        client.user_show.return_value = {"result": {"uid": ["admin"], "mail": ["admin@example.com"]}}

        with patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True, return_value=client):
            user = FreeIPAUser.get("admin")

        self.assertIsNotNone(user)
        assert user is not None
        self.assertEqual(user.username, "admin")
