import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

import requests
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from urllib3.exceptions import MaxRetryError, NewConnectionError, ProtocolError

from core.cache_tools import state_cache
from core.freeipa.circuit_breaker import freeipa_breaker
from core.freeipa.client import (
    _get_freeipa_service_client_cached,
    build_freeipa_client,
    clear_freeipa_service_client_cache,
    get_freeipa_client,
    with_freeipa_service_client_retry,
)
from core.tests import runner
from core.tokens import make_password_reset_token
from core.views_settings.otp import _otp_provisioning


def _refused() -> requests.exceptions.ConnectionError:
    """What `requests` raises when nothing accepts the TCP connection."""
    return requests.exceptions.ConnectionError(
        MaxRetryError(None, "/", reason=NewConnectionError(None, "Connection refused"))
    )


def _dropped() -> requests.exceptions.ConnectionError:
    """What `requests` raises when the connection dies after the request may have been applied."""
    return requests.exceptions.ConnectionError(ProtocolError("Connection aborted."))


class _FakeFreeIPA:
    """Stands in for the network below `requests.Session`, one scripted outcome per (host, path)."""

    def __init__(self, hosts: tuple[str, ...]) -> None:
        self.failures: dict[tuple[str, str], Exception] = {}
        self.calls: list[tuple[str, str]] = []
        self.hosts = hosts

    def fail(self, host: str, exc: Exception, *, path: str = "*") -> None:
        self.failures[(host, path)] = exc

    def recover(self, host: str) -> None:
        self.failures = {key: exc for key, exc in self.failures.items() if key[0] != host}

    def hosts_called(self, path: str = "") -> list[str]:
        return [host for host, called_path in self.calls if called_path.endswith(path)]

    def send(self, adapter: object, request: requests.PreparedRequest, **kwargs: object) -> requests.Response:
        parts = urlsplit(request.url or "")
        assert parts.hostname is not None
        self.calls.append((parts.hostname, parts.path))
        for key in ((parts.hostname, parts.path), (parts.hostname, "*")):
            if key in self.failures:
                raise self.failures[key]
        response = requests.Response()
        response.status_code = 200
        response.headers["X-IPA-Pwchange-Result"] = "ok"
        response.url = request.url or ""
        response.request = request
        response._content = json.dumps({"result": {"result": {}}, "error": None}).encode()
        return response

    @contextmanager
    def installed(self) -> Iterator[None]:
        with patch("requests.adapters.HTTPAdapter.send", autospec=True, side_effect=self.send):
            yield


@override_settings(
    FREEIPA_HOST="ipa1.test,ipa2.test",
    FREEIPA_VERIFY_SSL=False,
    FREEIPA_SERVICE_USER="svc",
    FREEIPA_SERVICE_PASSWORD="svc-pw",
)
class FreeIPAFailoverTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        cache.clear()
        self._clear()
        self.addCleanup(self._clear)
        self.network = _FakeFreeIPA(("ipa1.test", "ipa2.test"))

    @staticmethod
    def _clear() -> None:
        clear_freeipa_service_client_cache()
        state_cache.delete_many(
            [freeipa_breaker.failures_key, freeipa_breaker.open_key, f"{freeipa_breaker.open_key}:probe"]
        )

    def _failures(self) -> int:
        return state_cache.get(freeipa_breaker.failures_key) or 0

    @staticmethod
    def _failover_records(records: list[logging.LogRecord]) -> list[logging.LogRecord]:
        return [record for record in records if record.__dict__.get("event") == "astra.freeipa.failover"]

    def test_service_login_falls_over_to_the_second_host_and_logs_once(self) -> None:
        for failure in (_refused(), requests.exceptions.ConnectTimeout("connect timed out")):
            with self.subTest(failure=type(failure).__name__):
                self._clear()
                self.network = _FakeFreeIPA(("ipa1.test", "ipa2.test"))
                self.network.fail("ipa1.test", failure)

                with self.network.installed(), self.assertLogs("core.backends", level="WARNING") as logs:
                    client = _get_freeipa_service_client_cached()
                    client.user_show("alice")

                self.assertEqual(self.network.hosts_called("login_password"), ["ipa1.test", "ipa2.test"])
                self.assertEqual(self.network.hosts_called("json"), ["ipa2.test"])
                records = self._failover_records(logs.records)
                self.assertEqual(len(records), 1)
                self.assertEqual(records[0].__dict__["failed_host"], "ipa1.test")
                self.assertEqual(records[0].__dict__["host_used"], "ipa2.test")

    def test_user_login_falls_over_to_the_second_host(self) -> None:
        self.network.fail("ipa1.test", _refused())

        with self.network.installed():
            client = get_freeipa_client("alice", "pw")
            client.user_show("alice")

        self.assertEqual(self.network.hosts_called("json"), ["ipa2.test"])

    def test_login_itself_falls_over_on_a_read_timeout(self) -> None:
        # Logging in changes nothing, so repeating it on the next host is safe.
        self.network.fail("ipa1.test", requests.exceptions.ReadTimeout("slow"), path="/ipa/session/login_password")

        with self.network.installed():
            get_freeipa_client("alice", "pw")

        self.assertEqual(self.network.hosts_called("login_password"), ["ipa1.test", "ipa2.test"])

    def test_a_write_is_not_repeated_on_the_second_host_after_a_read_timeout(self) -> None:
        self.network.fail("ipa1.test", requests.exceptions.ReadTimeout("slow"), path="/ipa/session/json")

        with self.network.installed(), self.assertRaises(requests.exceptions.ReadTimeout):
            with_freeipa_service_client_retry(
                _get_freeipa_service_client_cached,
                lambda client: client.otptoken_add(o_ipatokenowner="alice"),
            )

        self.assertEqual(self.network.hosts_called(), ["ipa1.test", "ipa1.test"])
        self.assertEqual(self._failures(), 1)

    def test_anonymous_password_change_falls_over_only_when_the_connection_was_refused(self) -> None:
        self.network.fail("ipa1.test", _refused())
        with self.network.installed():
            build_freeipa_client().change_password("alice", "new", "old")
        self.assertEqual(self.network.hosts_called("change_password"), ["ipa1.test", "ipa2.test"])

        # A dropped connection may follow a change the server already applied.
        self.network = _FakeFreeIPA(("ipa1.test", "ipa2.test"))
        self.network.fail("ipa1.test", _dropped())
        with self.network.installed(), self.assertRaises(requests.exceptions.ConnectionError):
            build_freeipa_client().change_password("alice", "new", "old")
        self.assertEqual(self.network.hosts_called("change_password"), ["ipa1.test"])

    def test_a_logged_in_client_stays_on_its_host_until_the_cache_is_dropped(self) -> None:
        self.network.fail("ipa1.test", _refused())
        with self.network.installed():
            client = _get_freeipa_service_client_cached()
            self.network.recover("ipa1.test")
            client.user_show("alice")
            _get_freeipa_service_client_cached().user_show("bob")

        self.assertEqual(self.network.hosts_called("json"), ["ipa2.test", "ipa2.test"])

        clear_freeipa_service_client_cache()
        self.network.calls.clear()
        with self.network.installed():
            _get_freeipa_service_client_cached().user_show("alice")

        self.assertEqual(self.network.hosts_called(), ["ipa1.test", "ipa1.test"])

    def test_an_unreachable_sticky_host_drops_the_cached_client_so_the_next_login_starts_at_host_one(self) -> None:
        self.network.fail("ipa1.test", _refused())
        with self.network.installed():
            _get_freeipa_service_client_cached()
        self.network.recover("ipa1.test")
        self.network.fail("ipa2.test", requests.exceptions.ReadTimeout("slow"), path="/ipa/session/json")

        with self.network.installed(), self.assertRaises(requests.exceptions.ReadTimeout):
            with_freeipa_service_client_retry(_get_freeipa_service_client_cached, lambda c: c.user_show("alice"))
        self.network.calls.clear()
        with self.network.installed():
            _get_freeipa_service_client_cached()

        self.assertEqual(self.network.hosts_called("login_password"), ["ipa1.test"])

    def test_one_dead_host_is_no_breaker_failure_and_all_dead_hosts_are_exactly_one(self) -> None:
        self.network.fail("ipa1.test", _refused())
        with self.network.installed():
            with_freeipa_service_client_retry(_get_freeipa_service_client_cached, lambda c: c.user_show("alice"))
        self.assertEqual(self._failures(), 0)

        self._clear()
        self.network.fail("ipa2.test", requests.exceptions.ConnectTimeout("connect timed out"))
        with self.network.installed(), self.assertRaises(requests.exceptions.ConnectTimeout):
            with_freeipa_service_client_retry(_get_freeipa_service_client_cached, lambda c: c.user_show("alice"))
        self.assertEqual(self._failures(), 1)

    def test_otp_sync_posts_to_the_second_host_when_the_first_refuses_connections(self) -> None:
        self.network.fail("ipa1.test", _refused())

        with self.network.installed():
            response = self.client.post(
                reverse("api-otp-sync"),
                data={"username": "alice", "password": "pw", "first_code": "123456", "second_code": "234567"},
            )

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.network.hosts_called("sync_token"), ["ipa1.test", "ipa2.test"])
        self.assertEqual(self._failures(), 0)


    def test_password_reset_changes_the_password_on_the_host_that_took_the_temporary_one(self) -> None:
        # Host 1 is back but has not replicated the temporary password the service client set on host 2.
        self.network.fail("ipa1.test", _refused())
        with self.network.installed():
            _get_freeipa_service_client_cached()
        self.network.recover("ipa1.test")
        self.network.calls.clear()
        token = make_password_reset_token({"u": "alice", "e": "alice@example.com", "lpc": "20260323074752Z"})
        user = SimpleNamespace(
            username="alice",
            email="alice@example.com",
            last_password_change="20260323074752Z",
            first_name="Alice",
            last_name="User",
            full_name="Alice User",
            is_superuser=False,
        )

        with (
            self.network.installed(),
            patch("core.views_auth.find_user_for_password_reset", autospec=True, return_value=user),
            patch("core.views_auth.send_password_reset_success_email", autospec=True),
        ):
            response = self.client.post(
                reverse("api-password-reset-confirm") + f"?token={token}",
                data={"password": "S3curePassword!", "password_confirm": "S3curePassword!", "otp": ""},
            )

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.network.hosts_called("change_password"), ["ipa2.test"])


class OTPIssuerTests(TestCase):
    def _uri(self, host: str) -> str:
        with override_settings(FREEIPA_HOST=host):
            return _otp_provisioning(username="alice", secret="JBSWY3DPEHPK3PXP", description="phone")[0]

    def test_issuer_comes_from_the_first_host_and_is_the_same_for_a_single_host(self) -> None:
        single = self._uri("ipa02.awsuseast1.ipa.example.org")

        self.assertIn("alice%40AWSUSEAST1.IPA.EXAMPLE.ORG", single)
        self.assertEqual(self._uri("ipa02.awsuseast1.ipa.example.org,ipa01.other.example.org"), single)


@override_settings(FREEIPA_HOST="ipa1.test,ipa2.test")
class FreeIPAGuardCoversEveryHostTests(TestCase):
    def test_a_call_to_the_second_configured_host_is_stopped(self) -> None:
        recorded = len(runner._violations)

        with self.assertRaises(runner.UnmockedFreeIPACallError):
            requests.post("https://ipa2.test/ipa/session/json", data="{}")

        # The runner would fail the whole run for this deliberate call; drop it.
        del runner._violations[recorded:]
