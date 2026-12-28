from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase

from core.freeipa.user import FreeIPAUser
from core.freeipa.utils import _users_list_cache_key, invalidate_users_list_cache
from core.freeipa_directory import search_freeipa_users, snapshot_freeipa_users, user_matches_search_query


class _DummyUserFindClient:
    def __init__(self, result: dict[str, object]) -> None:
        self.result = result
        self.calls: list[tuple[tuple[object, ...], dict[str, object]]] = []

    def user_find(self, *args: object, **kwargs: object) -> dict[str, object]:
        self.calls.append((args, kwargs))
        return self.result


class _BranchingUserFindClient:
    def __init__(self, results_by_criteria: dict[str, dict[str, object]]) -> None:
        self.results_by_criteria = results_by_criteria
        self.calls: list[tuple[tuple[object, ...], dict[str, object]]] = []

    def user_find(self, *args: object, **kwargs: object) -> dict[str, object]:
        self.calls.append((args, kwargs))
        criteria = str(kwargs.get("a_criteria") or "")
        return self.results_by_criteria.get(criteria, {"result": []})


class _DefaultAttrsUserFindClient:
    """Mimics FreeIPA: without `all`, user_find omits non-default attributes such as the FAS `fasIsPrivate`."""

    _ROW = {"uid": ["alice"], "givenname": ["Alice"], "sn": ["Private"], "mail": ["alice@private.example"]}

    def user_find(self, *args: object, **kwargs: object) -> dict[str, object]:
        row = {**self._ROW, "fasIsPrivate": ["TRUE"]} if kwargs.get("o_all") else dict(self._ROW)
        return {"result": [row]}


class FreeIPADirectoryPrivacyTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        cache.clear()

    def _assert_redacted(self, users: list[FreeIPAUser]) -> None:
        self.assertEqual([user.username for user in users], ["alice"])
        self.assertTrue(users[0].fas_is_private)
        self.assertEqual(users[0].email, "")
        self.assertEqual(users[0].full_name, "alice")

    def test_snapshot_redacts_private_users(self) -> None:
        with patch("core.freeipa_directory.FreeIPAUser.get_client", return_value=_DefaultAttrsUserFindClient()):
            self._assert_redacted(snapshot_freeipa_users())

    def test_search_redacts_private_users(self) -> None:
        with patch("core.freeipa_directory.FreeIPAUser.get_client", return_value=_DefaultAttrsUserFindClient()):
            self._assert_redacted(search_freeipa_users(query="alice", limit=10))


class FreeIPADirectoryPerformanceTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        cache.clear()

    def test_repeated_snapshots_share_one_user_find_until_the_users_cache_is_invalidated(self) -> None:
        client = _DummyUserFindClient({"result": [{"uid": ["alice"], "displayname": ["Alice Example"]}]})

        with patch("core.freeipa_directory.FreeIPAUser.get_client", return_value=client):
            first = snapshot_freeipa_users()
            second = snapshot_freeipa_users()
            self.assertEqual(len(client.calls), 1)

            invalidate_users_list_cache()
            snapshot_freeipa_users()

        self.assertEqual([user.username for user in first], ["alice"])
        self.assertEqual([user.username for user in second], ["alice"])
        self.assertEqual(len(client.calls), 2)

    def test_failed_directory_listing_is_not_cached(self) -> None:
        client = _DummyUserFindClient({"result": []})

        with patch("core.freeipa_directory.FreeIPAUser.get_client", return_value=client):
            snapshot_freeipa_users()
            snapshot_freeipa_users()

        self.assertEqual(len(client.calls), 2)

    def test_names_match_across_punctuation_and_by_first_name_and_initials(self) -> None:
        for query, full_name, expected in (
            ("o brien", "Sean O'Brien", True),
            ("mary jane", "Mary-Jane Watson", True),
            ("alex i r", "Alex Ivan Ramirez", True),
            ("", "Alex Ivan Ramirez", False),
            ("...", "Alex Ivan Ramirez", False),
            ("ramona", "Alex Ivan Ramirez", False),
            # Initials follow a first name that matches, and need more than one name.
            ("ivan i", "Alex Ivan Ramirez", False),
            ("alex r", "Alexandra", False),
        ):
            with self.subTest(query=query, full_name=full_name):
                matched = user_matches_search_query(normalized_query=query, username="jdoe", full_name=full_name)

                self.assertIs(matched, expected)

    def test_search_asks_nothing_for_a_blank_query_and_degrades_to_nothing_when_freeipa_fails(self) -> None:
        client = _DummyUserFindClient({"result": []})
        with patch("core.freeipa_directory.FreeIPAUser.get_client", return_value=client):
            self.assertEqual(search_freeipa_users(query="  ", limit=10), [])
        self.assertEqual(client.calls, [])

        with patch("core.freeipa_directory.FreeIPAUser.get_client", side_effect=RuntimeError("down")):
            self.assertEqual(search_freeipa_users(query="alice", limit=10), [])

    def test_search_lists_each_user_once_and_no_more_than_asked(self) -> None:
        rows = [{"uid": [name]} for name in ("alice1", "alice1", "alice2", "alice3")]

        with patch("core.freeipa_directory.FreeIPAUser.get_client", return_value=_DummyUserFindClient({"result": rows})):
            users = search_freeipa_users(query="alice", limit=2)

        self.assertEqual([user.username for user in users], ["alice1", "alice2"])

    def test_snapshot_uses_one_memberless_user_find_and_normalizes_rows(self) -> None:
        client = _DummyUserFindClient(
            {
                "result": [
                    {
                        "uid": ["Bob"],
                        "gecos": ["Bob Example"],
                        "mail": ["bob@example.org"],
                        "fasIsPrivate": ["TRUE"],
                    },
                    {
                        "uid": ["alice"],
                        "displayname": ["Alice Example"],
                        "mail": ["alice@example.org"],
                        "memberof_group": ["packagers"],
                    },
                    {
                        "uid": ["skipme"],
                        "displayname": ["Skip Me"],
                    },
                    {
                        "uid": [""],
                        "displayname": ["Missing Username"],
                    },
                    {
                        "cn": ["No Username"],
                    },
                    {
                        "uid": ["carol"],
                        "cn": ["Carol Common"],
                    },
                    {
                        "uid": ["dave"],
                        "givenname": ["Dave"],
                        "sn": ["User"],
                    },
                ]
            }
        )

        with (
            patch("core.freeipa_directory.FreeIPAUser.get_client", return_value=client),
            patch(
                "core.freeipa_directory.FreeIPAUser.all",
                side_effect=AssertionError("Shape E must not fall back to FreeIPAUser.all()"),
            ),
            self.settings(FREEIPA_FILTERED_USERNAMES=("skipme",)),
        ):
            users = snapshot_freeipa_users(respect_privacy=False)

        self.assertEqual([user.username for user in users], ["alice", "Bob", "carol", "dave"])
        self.assertEqual(users[0].full_name, "Alice Example")
        self.assertEqual(users[0].email, "alice@example.org")
        self.assertEqual(users[0].groups_list, [])
        self.assertEqual(users[1].full_name, "Bob Example")
        self.assertTrue(users[1].fas_is_private)
        self.assertEqual(users[2].full_name, "Carol Common")
        self.assertEqual(users[3].full_name, "Dave User")
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(
            client.calls[0][1],
            {
                "o_all": True,
                "o_no_members": True,
                "o_sizelimit": 0,
                "o_timelimit": 0,
            },
        )

    def test_snapshot_does_not_touch_full_detail_cache(self) -> None:
        client = _DummyUserFindClient(
            {
                "result": [
                    {
                        "uid": ["alice"],
                        "displayname": ["Alice Example"],
                    }
                ]
            }
        )

        full_detail_key = _users_list_cache_key()
        cache.set(full_detail_key, "sentinel")

        with patch("core.freeipa_directory.FreeIPAUser.get_client", return_value=client):
            users = snapshot_freeipa_users()

        self.assertEqual([user.username for user in users], ["alice"])
        self.assertEqual(cache.get(full_detail_key), "sentinel")

    def test_search_uses_server_side_user_find_not_full_directory_scan(self) -> None:
        client = _DummyUserFindClient(
            {
                "result": [
                    {
                        "uid": ["alice"],
                        "givenname": ["Alice"],
                        "sn": ["User"],
                        "displayname": ["Alice User"],
                        "mail": ["alice@example.org"],
                    }
                ]
            }
        )

        with (
            patch("core.freeipa_directory.FreeIPAUser.get_client", return_value=client),
            patch(
                "core.freeipa_directory.FreeIPAUser.all",
                side_effect=AssertionError("full directory scan should not be used for search"),
            ),
        ):
            users = search_freeipa_users(query="alice", limit=10)

        self.assertEqual([user.username for user in users], ["alice"])
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(
            client.calls[0][1],
            {
                "a_criteria": "alice",
                "o_all": True,
                "o_no_members": True,
                "o_sizelimit": 10,
                "o_timelimit": 0,
            },
        )

    def test_search_applies_exclusions_without_fallback_to_all(self) -> None:
        client = _DummyUserFindClient(
            {
                "result": [
                    {
                        "uid": ["alice"],
                        "displayname": ["Alice User"],
                    },
                    {
                        "uid": ["bob"],
                        "displayname": ["Bob User"],
                    },
                ]
            }
        )

        with (
            patch("core.freeipa_directory.FreeIPAUser.get_client", return_value=client),
            patch(
                "core.freeipa_directory.FreeIPAUser.all",
                side_effect=AssertionError("full directory scan should not be used for search"),
            ),
        ):
            users = search_freeipa_users(query="user", limit=10, exclude_usernames={"bob"})

        self.assertEqual([user.username for user in users], ["alice"])
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(
            client.calls[0][1],
            {
                "a_criteria": "user",
                "o_all": True,
                "o_no_members": True,
                "o_sizelimit": 11,
                "o_timelimit": 0,
            },
        )

    def test_search_filters_out_server_matches_from_non_name_attributes(self) -> None:
        client = _DummyUserFindClient(
            {
                "result": [
                    {
                        "uid": ["john"],
                        "displayname": ["John D."],
                        "mail": ["john@smith.com"],
                    }
                ]
            }
        )

        with (
            patch("core.freeipa_directory.FreeIPAUser.get_client", return_value=client),
            patch(
                "core.freeipa_directory.FreeIPAUser.all",
                side_effect=AssertionError("full directory scan should not be used for search"),
            ),
        ):
            users = search_freeipa_users(query="smith", limit=10)

        self.assertEqual([user.username for user in users], [])
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(
            client.calls[0][1],
            {
                "a_criteria": "smith",
                "o_all": True,
                "o_no_members": True,
                "o_sizelimit": 10,
                "o_timelimit": 0,
            },
        )

    def test_search_does_not_match_near_miss_multiword_initials_query(self) -> None:
        client = _DummyUserFindClient(
            {
                "result": [
                    {
                        "uid": ["alice"],
                        "displayname": ["Alex Ivan Ramirez"],
                    }
                ]
            }
        )

        with patch("core.freeipa_directory.FreeIPAUser.get_client", return_value=client):
            users = search_freeipa_users(query="lex ir", limit=10)

        self.assertEqual([user.username for user in users], [])

    def test_search_recovers_alex_ir_when_phrase_lookup_is_empty(self) -> None:
        client = _BranchingUserFindClient(
            {
                "alex ir": {"result": []},
                "alex": {
                    "result": [
                        {
                            "uid": ["alice"],
                            "displayname": ["Alex Ivan Ramirez"],
                        }
                    ]
                },
            }
        )

        with (
            patch("core.freeipa_directory.FreeIPAUser.get_client", return_value=client),
            patch(
                "core.freeipa_directory.FreeIPAUser.all",
                side_effect=AssertionError("full directory scan should not be used for search"),
            ),
        ):
            users = search_freeipa_users(query="alex ir", limit=10)

        self.assertEqual([user.username for user in users], ["alice"])
        self.assertEqual([call[1].get("a_criteria") for call in client.calls], ["alex ir", "alex"])
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(
            client.calls[0][1],
            {
                "a_criteria": "alex ir",
                "o_all": True,
                "o_no_members": True,
                "o_sizelimit": 10,
                "o_timelimit": 0,
            },
        )
        self.assertEqual(
            client.calls[1][1],
            {
                "a_criteria": "alex",
                "o_all": True,
                "o_no_members": True,
                "o_sizelimit": 10,
                "o_timelimit": 0,
            },
        )
