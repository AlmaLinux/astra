from collections.abc import Callable
from unittest.mock import patch

import requests
from django.core.cache import cache
from django.test import TestCase
from python_freeipa import exceptions

from core.freeipa.client import (
    clear_current_viewer_username,
    clear_freeipa_service_client_cache,
    set_current_viewer_username,
)
from core.freeipa.user import FreeIPAUser
from core.freeipa.utils import _user_cache_key, _users_list_cache_key, invalidate_user_cache
from core.freeipa_directory import search_freeipa_users


class _ShapeLookupClient:
    def __init__(
        self,
        *,
        search_results: dict[str, dict[str, object]] | None = None,
        username_results: dict[str, dict[str, object]] | None = None,
        email_results: dict[str, dict[str, object]] | None = None,
        user_show_results: dict[str, dict[str, object]] | None = None,
    ) -> None:
        self.search_results = dict(search_results or {})
        self.username_results = dict(username_results or {})
        self.email_results = dict(email_results or {})
        self.user_show_results = dict(user_show_results or {})
        self.user_find_calls: list[dict[str, object]] = []
        self.user_show_calls: list[tuple[str, dict[str, object]]] = []

    def user_find(self, *args: object, **kwargs: object) -> dict[str, object]:
        del args
        self.user_find_calls.append(dict(kwargs))

        email = str(kwargs.get("o_mail") or "").strip().lower()
        if email:
            return self.email_results.get(email, {"count": 0, "result": []})

        username = str(kwargs.get("o_uid") or "").strip().lower()
        if username:
            return self.username_results.get(username, {"count": 0, "result": []})

        criteria = str(kwargs.get("a_criteria") or "").strip().lower()
        return self.search_results.get(criteria, {"result": []})

    def user_show(self, username: str, *args: object, **kwargs: object) -> dict[str, object]:
        del args
        self.user_show_calls.append((username, dict(kwargs)))
        if username not in self.user_show_results:
            raise exceptions.NotFound(message=f"{username}: user not found", code=4001)
        return {"result": self.user_show_results[username]}


def _lightweight_row(username: str, *, full_name: str | None = None) -> dict[str, object]:
    display_name = full_name or username
    return {
        "uid": [username],
        "displayname": [display_name],
        "mail": [f"{username}@example.com"],
    }


def _full_detail_row(username: str) -> dict[str, object]:
    return {
        "uid": [username],
        "givenname": ["Alice"],
        "sn": ["Example"],
        "displayname": ["Alice Example"],
        "mail": [f"{username}@example.com"],
        "memberof_group": ["packagers"],
        "fasIsPrivate": ["FALSE"],
    }


class FreeIPAUserRequestTimeLookupTests(TestCase):
    def tearDown(self) -> None:
        cache.delete(_user_cache_key("alice"))
        super().tearDown()

    def test_find_by_email_uses_lightweight_request_time_shape(self) -> None:
        client = _ShapeLookupClient(
            email_results={
                "alice@example.com": {
                    "count": 1,
                    "result": [_lightweight_row("alice", full_name="Alice Example")],
                }
            }
        )

        with patch("core.freeipa.user.FreeIPAUser.get_client", return_value=client):
            user = FreeIPAUser.find_by_email("  ALICE@example.com ")

        self.assertIsNotNone(user)
        assert user is not None
        self.assertEqual(user.username, "alice")
        self.assertEqual(user.full_name, "Alice Example")
        self.assertEqual(
            client.user_find_calls,
            [
                {
                    "o_mail": "alice@example.com",
                    "o_all": False,
                    "o_no_members": True,
                    "o_sizelimit": 2,
                    "o_timelimit": 0,
                }
            ],
        )

    def test_find_by_email_treats_a_shared_address_as_ambiguous(self) -> None:
        client = _ShapeLookupClient(
            email_results={
                "shared@example.com": {
                    "count": 2,
                    "result": [_lightweight_row("alice"), _lightweight_row("bob")],
                }
            }
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.get_client", return_value=client),
            self.assertLogs("core.backends", level="WARNING") as logs,
        ):
            user = FreeIPAUser.find_by_email("shared@example.com")

        self.assertIsNone(user)
        # Asking for two rows is enough to tell one match from several.
        self.assertEqual(client.user_find_calls[0]["o_sizelimit"], 2)
        self.assertIn("shared@example.com", "\n".join(logs.output))

    def test_find_by_email_returns_none_for_blank_empty_results_and_missing_uid(self) -> None:
        missing_uid_client = _ShapeLookupClient(
            email_results={
                "alice@example.com": {
                    "count": 1,
                    "result": [{"displayname": ["Alice Example"]}],
                }
            }
        )

        self.assertIsNone(FreeIPAUser.find_by_email(""))

        with patch("core.freeipa.user.FreeIPAUser.get_client", return_value=_ShapeLookupClient()):
            self.assertIsNone(FreeIPAUser.find_by_email("alice@example.com"))

        with patch("core.freeipa.user.FreeIPAUser.get_client", return_value=missing_uid_client):
            self.assertIsNone(FreeIPAUser.find_by_email("alice@example.com"))

    def test_shape_a_search_does_not_touch_full_detail_cache(self) -> None:
        client = _ShapeLookupClient(
            search_results={
                "alice": {
                    "result": [_lightweight_row("alice", full_name="Alice Example")],
                }
            }
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.get_client", return_value=client),
            patch.object(cache, "get", side_effect=AssertionError("search helper must not read the full-detail cache")),
            patch.object(cache, "set", side_effect=AssertionError("search helper must not write the full-detail cache")),
            patch.object(cache, "get_or_set", side_effect=AssertionError("search helper must not prime cache aliases")),
            patch.object(cache, "delete", side_effect=AssertionError("search helper must not invalidate the full-detail cache")),
        ):
            users = search_freeipa_users(query="alice", limit=10)

        self.assertEqual([user.username for user in users], ["alice"])

    def test_shape_c_lightweight_email_lookup_does_not_touch_full_detail_cache(self) -> None:
        client = _ShapeLookupClient(
            email_results={
                "alice@example.com": {
                    "count": 1,
                    "result": [_lightweight_row("alice", full_name="Alice Example")],
                }
            }
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.get_client", return_value=client),
            patch.object(cache, "get", side_effect=AssertionError("shape C must not read the full-detail cache")),
            patch.object(cache, "set", side_effect=AssertionError("shape C must not write the full-detail cache")),
            patch.object(cache, "get_or_set", side_effect=AssertionError("shape C must not prime cache aliases")),
            patch.object(cache, "delete", side_effect=AssertionError("shape C must not invalidate the full-detail cache")),
        ):
            user = FreeIPAUser.find_by_email("alice@example.com")

        self.assertIsNotNone(user)
        assert user is not None
        self.assertEqual(user.username, "alice")

    def test_shape_a_search_lookup_does_not_satisfy_later_full_detail_get(self) -> None:
        self._assert_later_get_fetches_full_detail(
            lambda: search_freeipa_users(query="alice", limit=10),
            client=_ShapeLookupClient(
                search_results={
                    "alice": {
                        "result": [_lightweight_row("alice", full_name="Alice Example")],
                    }
                },
                user_show_results={"alice": _full_detail_row("alice")},
            ),
        )

    def test_shape_c_email_lookup_does_not_satisfy_later_full_detail_get(self) -> None:
        self._assert_later_get_fetches_full_detail(
            lambda: FreeIPAUser.find_by_email("alice@example.com"),
            client=_ShapeLookupClient(
                email_results={
                    "alice@example.com": {
                        "count": 1,
                        "result": [_lightweight_row("alice", full_name="Alice Example")],
                    }
                },
                user_show_results={"alice": _full_detail_row("alice")},
            ),
        )

    def _assert_later_get_fetches_full_detail(
        self,
        helper_call: Callable[[], object],
        *,
        client: _ShapeLookupClient,
    ) -> None:
        cache.delete(_user_cache_key("alice"))

        with patch("core.freeipa.user.FreeIPAUser.get_client", return_value=client):
            helper_call()
            full_user = FreeIPAUser.get("alice")

        self.assertIsNotNone(full_user)
        assert full_user is not None
        self.assertEqual(full_user.full_name, "Alice Example")
        self.assertEqual(full_user.groups_list, ["packagers"])
        self.assertEqual(
            client.user_show_calls,
            [("alice", {"o_all": True, "o_no_members": False})],
        )


class FreeIPAUserGetManyTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        cache.clear()
        clear_freeipa_service_client_cache()
        self.addCleanup(clear_freeipa_service_client_cache)

    @staticmethod
    def _client(usernames: list[str]) -> _ShapeLookupClient:
        return _ShapeLookupClient(user_show_results={name: _full_detail_row(name) for name in usernames})

    def test_returns_each_distinct_user_once_keyed_by_lowercase_username(self) -> None:
        client = self._client(["alice", "bob"])

        with patch("core.freeipa.user.FreeIPAUser.get_client", return_value=client):
            users = FreeIPAUser.get_many(["Alice", "alice", "bob", ""])

        self.assertEqual(set(users), {"alice", "bob"})
        self.assertEqual(users["alice"].full_name, "Alice Example")
        self.assertEqual(sorted(name for name, _ in client.user_show_calls), ["alice", "bob"])

    def test_cached_users_cost_no_freeipa_call_and_only_missing_ones_are_fetched(self) -> None:
        client = self._client(["alice", "bob", "carol"])

        with patch("core.freeipa.user.FreeIPAUser.get_client", return_value=client):
            FreeIPAUser.get_many(["alice", "bob"])
            client.user_show_calls.clear()
            self.assertEqual(set(FreeIPAUser.get_many(["alice", "bob"])), {"alice", "bob"})
            self.assertEqual(client.user_show_calls, [])

            self.assertEqual(set(FreeIPAUser.get_many(["alice", "bob", "carol"])), {"alice", "bob", "carol"})

        self.assertEqual([name for name, _ in client.user_show_calls], ["carol"])

    def test_a_batch_costs_one_service_login_and_never_reads_the_whole_directory(self) -> None:
        usernames = [f"user{index}" for index in range(30)]
        client = self._client(usernames)

        with (
            patch("core.freeipa.client.get_freeipa_client", return_value=client) as login,
            patch("core.freeipa.user.FreeIPAUser.all", side_effect=AssertionError("get_many must not list the directory")),
            patch.object(cache, "get", wraps=cache.get) as cache_get,
        ):
            users = FreeIPAUser.get_many(usernames)

        self.assertEqual(set(users), set(usernames))
        login.assert_called_once()
        self.assertNotIn(_users_list_cache_key(), [call.args[0] for call in cache_get.call_args_list])

    def test_unknown_users_are_omitted(self) -> None:
        client = self._client(["alice"])

        with patch("core.freeipa.user.FreeIPAUser.get_client", return_value=client):
            users = FreeIPAUser.get_many(["alice", "ghost"])

        self.assertEqual(set(users), {"alice"})

    def test_a_missing_user_is_looked_up_once_until_the_cache_is_invalidated(self) -> None:
        client = self._client(["alice"])

        with patch("core.freeipa.user.FreeIPAUser.get_client", return_value=client):
            FreeIPAUser.get_many(["alice", "ghost"])
            self.assertEqual(set(FreeIPAUser.get_many(["alice", "ghost"])), {"alice"})
            self.assertEqual([name for name, _ in client.user_show_calls].count("ghost"), 1)
            self.assertEqual(len(client.user_find_calls), 1)

            client.user_show_results["ghost"] = _full_detail_row("ghost")
            invalidate_user_cache("ghost")
            self.assertEqual(set(FreeIPAUser.get_many(["ghost"])), {"ghost"})

    def test_get_stays_live_for_a_user_get_many_found_missing(self) -> None:
        # Login, password reset and activation must see a new account at once.
        client = self._client([])

        with patch("core.freeipa.user.FreeIPAUser.get_client", return_value=client):
            FreeIPAUser.get_many(["ghost"])
            client.user_show_results["ghost"] = _full_detail_row("ghost")

            self.assertIsNotNone(FreeIPAUser.get("ghost"))
            self.assertEqual(set(FreeIPAUser.get_many(["ghost"])), {"ghost"})

    def test_private_users_are_redacted_for_the_viewer_like_get(self) -> None:
        private_row = {**_full_detail_row("alice"), "fasIsPrivate": ["TRUE"]}
        client = _ShapeLookupClient(user_show_results={"alice": private_row})

        set_current_viewer_username("viewer")
        try:
            with patch("core.freeipa.user.FreeIPAUser.get_client", return_value=client):
                fresh = FreeIPAUser.get_many(["alice"])["alice"]
                cached = FreeIPAUser.get_many(["alice"])["alice"]
                single = FreeIPAUser.get("alice")
        finally:
            clear_current_viewer_username()

        for user in (fresh, cached, single):
            self.assertNotIn("Alice", user.full_name)
            self.assertEqual(user.email, "")

    def test_failure_raises_instead_of_looking_like_missing_users(self) -> None:
        client = self._client(["alice"])
        client.user_show = lambda *args, **kwargs: (_ for _ in ()).throw(requests.exceptions.ReadTimeout("slow"))  # type: ignore[method-assign]

        with patch("core.freeipa.user.FreeIPAUser.get_client", return_value=client):
            with self.assertRaises(requests.exceptions.ReadTimeout):
                FreeIPAUser.get_many(["alice"])

        # The outage must not be remembered as "no such user".
        with patch("core.freeipa.user.FreeIPAUser.get_client", return_value=self._client(["alice"])):
            self.assertEqual(set(FreeIPAUser.get_many(["alice"])), {"alice"})

    def test_expired_service_session_is_renewed_once_for_the_whole_batch(self) -> None:
        client = self._client(["alice", "bob"])
        original_show = client.user_show
        failures = [exceptions.Unauthorized()]

        def flaky_show(username: str, *args: object, **kwargs: object) -> dict[str, object]:
            if failures:
                raise failures.pop()
            return original_show(username, *args, **kwargs)

        client.user_show = flaky_show  # type: ignore[method-assign]

        with patch("core.freeipa.client.get_freeipa_client", return_value=client) as login:
            users = FreeIPAUser.get_many(["alice", "bob"])

        self.assertEqual(set(users), {"alice", "bob"})
        self.assertEqual(login.call_count, 2)
