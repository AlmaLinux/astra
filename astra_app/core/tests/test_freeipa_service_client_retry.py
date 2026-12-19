import threading
from unittest.mock import Mock, patch

import requests
from django.core.cache import cache
from django.test import TestCase
from python_freeipa import exceptions

from core.cache_tools import state_cache
from core.freeipa.circuit_breaker import freeipa_breaker
from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser


def _clear_service_client_cache() -> None:
    # Import lazily so the tests remain robust if internals move.
    from core.freeipa.client import clear_freeipa_service_client_cache

    clear_freeipa_service_client_cache()


class FreeIPAServiceClientRetryTests(TestCase):
    def setUp(self):
        cache.delete("freeipa_users_all")
        cache.delete("freeipa_user_alice")
        _clear_service_client_cache()

    def test_all_retries_on_unauthorized(self):
        first_client = Mock()
        second_client = Mock()

        first_client.user_find.side_effect = exceptions.Unauthorized()
        second_client.user_find.return_value = {"result": [{"uid": ["alice"]}]}

        with patch(
            "core.freeipa.user.FreeIPAUser.get_client",
            autospec=True,
            side_effect=[first_client, second_client],
        ) as get_client:
            users = FreeIPAUser.all()

        self.assertEqual([u.username for u in users], ["alice"])
        self.assertEqual(get_client.call_count, 2)

    def test_get_retries_on_unauthorized(self):
        first_client = Mock()
        second_client = Mock()

        first_client.user_show.side_effect = exceptions.Unauthorized()
        second_client.user_show.return_value = {"result": {"uid": ["alice"], "mail": ["a@example.com"]}}

        with patch(
            "core.freeipa.user.FreeIPAUser.get_client",
            autospec=True,
            side_effect=[first_client, second_client],
        ) as get_client:
            user = FreeIPAUser.get("alice")

        self.assertIsNotNone(user)
        assert user is not None
        self.assertEqual(user.username, "alice")
        self.assertEqual(get_client.call_count, 2)

    def test_get_raises_when_the_lookup_fails_and_returns_none_only_for_a_missing_user(self) -> None:
        for error in (
            requests.exceptions.Timeout("read timed out"),
            exceptions.FreeIPAError("HTTP 503"),
            exceptions.BadRequest(message="boom", code=3009),
        ):
            with self.subTest(error=type(error).__name__):
                client = Mock()
                client.user_show.side_effect = error
                client.user_find.side_effect = error
                with patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True, return_value=client):
                    with self.assertRaises(type(error)):
                        FreeIPAUser.get("alice")

        client = Mock()
        client.user_show.side_effect = exceptions.NotFound(message="alice: user not found", code=4001)
        client.user_find.return_value = {"count": 0, "result": []}
        with patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True, return_value=client):
            self.assertIsNone(FreeIPAUser.get("alice"))

    def test_get_records_a_breaker_failure_when_the_lookup_times_out(self) -> None:
        client = Mock()
        client.user_show.side_effect = requests.exceptions.Timeout("read timed out")
        state_cache.delete(freeipa_breaker.failures_key)
        self.addCleanup(state_cache.delete, freeipa_breaker.failures_key)

        with patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True, return_value=client):
            with self.assertRaises(requests.exceptions.Timeout):
                FreeIPAUser.get("alice")

        self.assertEqual(state_cache.get(freeipa_breaker.failures_key), 1)

    def test_group_get_raises_when_the_lookup_fails_and_returns_none_only_for_a_missing_group(self) -> None:
        client = Mock()
        client.group_find.side_effect = requests.exceptions.Timeout("read timed out")
        with patch("core.freeipa.group.FreeIPAGroup.get_client", autospec=True, return_value=client):
            with self.assertRaises(requests.exceptions.Timeout):
                FreeIPAGroup.get("missing-group-timeout")

        client.group_find.side_effect = None
        client.group_find.return_value = {"count": 0, "result": []}
        with patch("core.freeipa.group.FreeIPAGroup.get_client", autospec=True, return_value=client):
            self.assertIsNone(FreeIPAGroup.get("missing-group-none"))

    def test_get_raises_on_password_expired(self) -> None:
        with patch(
            "core.freeipa.client._get_freeipa_client",
            autospec=True,
            side_effect=exceptions.PasswordExpired(),
        ):
            with self.assertLogs("core.backends", level="ERROR") as captured:
                with self.assertRaises(exceptions.PasswordExpired):
                    FreeIPAUser.get("alice")

        # Ensure we emit a clear log line (not just a silent None).
        combined = "\n".join(captured.output).lower()
        self.assertIn("password expired", combined)

    def test_retry_password_expired_clears_cached_service_client(self) -> None:
        first_client = Mock()
        second_client = Mock()
        first_client.user_show.side_effect = exceptions.Unauthorized()
        second_client.user_show.side_effect = exceptions.PasswordExpired()

        patched_local = threading.local()
        with (
            patch("core.freeipa.client._service_client_local", new=patched_local),
            patch(
                "core.freeipa.client._get_freeipa_client",
                autospec=True,
                side_effect=[first_client, second_client],
            ),
        ):
            with self.assertRaises(exceptions.PasswordExpired):
                FreeIPAUser.get("alice")

        self.assertFalse(hasattr(patched_local, "client"))
