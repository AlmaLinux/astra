from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.core.cache import cache
from django.test import TestCase

from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser
from core.freeipa.utils import invalidate_group_cache, invalidate_user_cache


def _user_row(uid: str, **extra: object) -> dict[str, object]:
    return {"uid": [uid], "givenname": ["Alice"], "sn": ["User"], "mail": [f"{uid}@example.com"], **extra}


class FreeIPACacheKeyCaseTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        cache.clear()

    def _client(self) -> SimpleNamespace:
        return SimpleNamespace(
            user_show=Mock(side_effect=lambda *_a, **_k: {"result": _user_row("alice")}),
            group_find=Mock(side_effect=lambda **_k: {"count": 1, "result": [{"cn": ["admins"]}]}),
        )

    def test_user_get_returns_the_canonical_lowercase_username(self) -> None:
        with patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True, return_value=self._client()):
            self.assertEqual(FreeIPAUser.get("ALICE", respect_privacy=False).username, "alice")

    def test_invalidating_by_canonical_name_drops_an_entry_fetched_with_capitals(self) -> None:
        client = self._client()
        with patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True, return_value=client):
            FreeIPAUser.get("Alice")
            invalidate_user_cache("alice")
            FreeIPAUser.get("Alice")

        self.assertEqual(client.user_show.call_count, 2)

    def test_casings_of_one_user_share_one_cache_entry(self) -> None:
        client = self._client()
        with patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True, return_value=client):
            FreeIPAUser.get("alice")
            FreeIPAUser.get("Alice")
            FreeIPAUser.get("ALICE ")

        self.assertEqual(client.user_show.call_count, 1)

    def test_warmed_entries_serve_any_casing_without_an_rpc(self) -> None:
        client = self._client()
        cache.set("freeipa_users_all", [_user_row("alice")])
        with patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True, return_value=client):
            FreeIPAUser.warm_user_cache(["Alice"])
            user = FreeIPAUser.get("Alice")

        self.assertEqual(user.username, "alice")
        client.user_show.assert_not_called()

    def test_warming_keeps_an_entry_fresher_than_the_directory_list(self) -> None:
        cache.set("freeipa_users_all", [_user_row("alice", krbLastPwdChange=["20260101000000Z"])])
        cache.set("freeipa_user_alice", _user_row("alice", krbLastPwdChange=["20260201000000Z"]))

        FreeIPAUser.warm_user_cache(["alice", "bob"])

        self.assertEqual(cache.get("freeipa_user_alice")["krbLastPwdChange"], ["20260201000000Z"])

    def test_group_casings_share_one_cache_entry_and_invalidate_together(self) -> None:
        client = self._client()
        with patch("core.freeipa.group.FreeIPAGroup.get_client", autospec=True, return_value=client):
            FreeIPAGroup.get("Admins")
            FreeIPAGroup.get("admins")
            self.assertEqual(client.group_find.call_count, 1)

            invalidate_group_cache("admins")
            FreeIPAGroup.get("Admins")

        self.assertEqual(client.group_find.call_count, 2)
