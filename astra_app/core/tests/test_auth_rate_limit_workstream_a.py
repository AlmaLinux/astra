from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.conf import settings
from django.core.cache import cache
from django.test import Client, RequestFactory, TestCase
from django.test.utils import override_settings
from django.urls import reverse
from python_freeipa import exceptions

from core.rate_limit import _rate_limit_cache_key, allow_request, request_client_ip


@dataclass
class _Entry:
    # Counters are ints; the per-subject key index is a list of counter keys.
    value: int | list[str]
    expires_at: float | None


class _RaceyCache:
    def __init__(self) -> None:
        self._now = 1000.0
        self._entries: dict[str, _Entry] = {}

    def _is_expired(self, key: str) -> bool:
        entry = self._entries.get(key)
        if entry is None:
            return True
        if entry.expires_at is None:
            return False
        return entry.expires_at <= self._now

    def add(self, key: str, value: int, timeout: int) -> bool:
        if key in self._entries and not self._is_expired(key):
            return False
        self._entries[key] = _Entry(value=value, expires_at=self._now + float(timeout))
        return True

    def get(self, key: str) -> int | list[str] | None:
        if self._is_expired(key):
            return None
        return self._entries[key].value

    def incr(self, key: str) -> int:
        if self._is_expired(key):
            raise ValueError("Key does not exist")
        entry = self._entries[key]
        assert isinstance(entry.value, int)
        entry.value += 1
        entry.expires_at = None
        return entry.value

    def touch(self, key: str, timeout: int) -> bool:
        if self._is_expired(key):
            return False
        self._entries[key].expires_at = self._now + float(timeout)
        return True

    def set(self, key: str, value: int | list[str], timeout: int) -> None:
        self._entries[key] = _Entry(value=value, expires_at=self._now + float(timeout))

    def get_expiry(self, key: str) -> float | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        return entry.expires_at

    def advance(self, seconds: int) -> None:
        self._now += float(seconds)


class RateLimitTtlBehaviorTests(TestCase):
    def test_allow_request_reapplies_ttl_after_increment_when_backend_drops_expiry(self) -> None:
        cache_backend = _RaceyCache()
        with patch("core.rate_limit.security_cache", cache_backend):
            first_allowed = allow_request(
                scope="auth.login",
                key_parts=["198.51.100.10", "alice"],
                limit=3,
                window_seconds=60,
            )
            second_allowed = allow_request(
                scope="auth.login",
                key_parts=["198.51.100.10", "alice"],
                limit=3,
                window_seconds=60,
            )

        self.assertTrue(first_allowed)
        self.assertTrue(second_allowed)

        cache_key = _rate_limit_cache_key("auth.login", ["198.51.100.10", "alice"])
        self.assertIsNotNone(cache_backend.get_expiry(cache_key))

    def test_allow_request_allows_again_after_window_expires(self) -> None:
        cache_backend = _RaceyCache()
        with patch("core.rate_limit.security_cache", cache_backend):
            self.assertTrue(
                allow_request(
                    scope="auth.password_reset",
                    key_parts=["198.51.100.11", "alice@example.com"],
                    limit=1,
                    window_seconds=5,
                )
            )
            self.assertFalse(
                allow_request(
                    scope="auth.password_reset",
                    key_parts=["198.51.100.11", "alice@example.com"],
                    limit=1,
                    window_seconds=5,
                )
            )
            cache_backend.advance(6)
            self.assertTrue(
                allow_request(
                    scope="auth.password_reset",
                    key_parts=["198.51.100.11", "alice@example.com"],
                    limit=1,
                    window_seconds=5,
                )
            )


class CacheFloodTests(TestCase):
    @override_settings(
        CACHES={
            **settings.CACHES,
            "default": {**settings.CACHES["default"], "OPTIONS": {"MAX_ENTRIES": 10, "CULL_FREQUENCY": 0}},
        }
    )
    def test_flooding_the_general_cache_does_not_reset_rate_limits(self) -> None:
        # Anyone can add general cache entries (e.g. by viewing pages); once the table is full Django
        # culls it, which must not wipe throttle counters.
        def allowed() -> bool:
            return allow_request(scope="auth.login", key_parts=["198.51.100.40", "alice"], limit=1, window_seconds=60)

        self.assertTrue(allowed())
        self.assertFalse(allowed())
        for index in range(30):
            cache.set(f"flood-{index}", index)

        self.assertFalse(allowed())


class IPv6ThrottleBucketTests(TestCase):
    def test_addresses_in_one_ipv6_64_share_a_bucket(self) -> None:
        # A single IPv6 subscriber gets a whole /64, so rotating its interface bits must not reset a limit.
        cache.clear()

        def allowed(client_ip: str) -> bool:
            return allow_request(scope="auth.login", key_parts=[client_ip, "alice"], limit=1, window_seconds=60)

        self.assertTrue(allowed("2a03:f80:49:f3f7::1"))
        self.assertFalse(allowed("2a03:f80:49:f3f7::2"))
        self.assertFalse(allowed("2A03:0F80:0049:F3F7:dead:beef:0:1"))
        self.assertTrue(allowed("2a03:f80:49:f3f8::1"))
        # IPv4 clients keep one bucket per address.
        self.assertTrue(allowed("198.51.100.30"))
        self.assertTrue(allowed("198.51.100.31"))


class RequestClientIpTests(TestCase):
    def test_reads_the_trusted_hop_from_the_right_of_forwarded_for(self) -> None:
        cases = [
            # (trusted hops, X-Forwarded-For, expected client IP)
            (0, "203.0.113.9, 192.0.2.1", "10.0.0.2"),
            (1, "203.0.113.9, 192.0.2.1", "192.0.2.1"),
            (2, "203.0.113.9, 192.0.2.1", "203.0.113.9"),
            # Fewer entries than trusted proxies: the header didn't come through them, ignore it.
            (2, "192.0.2.1", "10.0.0.2"),
            (1, "", "10.0.0.2"),
        ]
        for hops, forwarded_for, expected in cases:
            with self.subTest(hops=hops, forwarded_for=forwarded_for), override_settings(TRUSTED_PROXY_HOPS=hops):
                request = RequestFactory().get("/", REMOTE_ADDR="10.0.0.2", HTTP_X_FORWARDED_FOR=forwarded_for)
                self.assertEqual(request_client_ip(request), expected)


@override_settings(TRUSTED_PROXY_HOPS=1)
class SpoofedForwardedForThrottleTests(TestCase):
    """The leftmost X-Forwarded-For entries are client-controlled and must not pick the throttle bucket."""

    def setUp(self) -> None:
        super().setUp()
        cache.clear()

    @override_settings(AUTH_RATE_LIMIT_LOGIN_LIMIT=2)
    def test_login_throttle_survives_rotating_spoofed_forwarded_for(self) -> None:
        statuses: list[int] = []
        with patch("django.contrib.auth.forms.authenticate", autospec=True, return_value=None):
            for attempt in range(3):
                response = Client().post(
                    reverse("login"),
                    data={"username": "alice", "password": "bad-password"},
                    REMOTE_ADDR="127.0.0.1",
                    HTTP_X_FORWARDED_FOR=f"198.18.0.{attempt}, 203.0.113.7",
                )
                statuses.append(response.status_code)

        self.assertEqual(statuses[-1], 429)

    @override_settings(ELECTION_RATE_LIMIT_BALLOT_VERIFY_LIMIT=1)
    def test_ballot_verify_throttles_each_forwarded_client_separately(self) -> None:
        def verify(forwarded_for: str) -> int:
            return Client().get(
                reverse("api-ballot-verify"),
                {"receipt": "0" * 64},
                REMOTE_ADDR="127.0.0.1",
                HTTP_X_FORWARDED_FOR=forwarded_for,
            ).status_code

        self.assertEqual(verify("203.0.113.1"), 200)
        self.assertEqual(verify("198.18.0.1, 203.0.113.1"), 429)
        # Another client behind the same proxy has its own bucket.
        self.assertEqual(verify("203.0.113.2"), 200)


@override_settings(TRUSTED_PROXY_HOPS=0, AUTH_RATE_LIMIT_LOGIN_LIMIT=3)
class SharedPasswordGuessBudgetTests(TestCase):
    def test_login_password_expired_and_otp_sync_share_one_budget(self) -> None:
        # Each of these checks the password against FreeIPA, whose lockout counts them all; separate
        # budgets would let one client make more guesses, and lock the account, by rotating endpoints.
        new_password = "N3w-Correct-Horse-Battery"
        attempts = {
            "login": (reverse("login"), {"username": "alice", "password": "guess"}),
            "password-expired": (
                reverse("password-expired"),
                {
                    "username": "alice",
                    "current_password": "guess",
                    "new_password": new_password,
                    "confirm_new_password": new_password,
                },
            ),
            "otp-sync": (
                reverse("otp-sync"),
                {"username": "alice", "password": "guess", "first_code": "123456", "second_code": "654321"},
            ),
        }

        with (
            patch("django.contrib.auth.forms.authenticate", autospec=True, return_value=None),
            patch("core.views_auth._build_freeipa_client", autospec=True) as build_client,
            patch("core.views_auth.requests.Session", autospec=True) as session_class,
        ):
            build_client.return_value.change_password.side_effect = exceptions.PWChangeInvalidPassword("bad", 400)
            session_class.return_value.post.return_value = SimpleNamespace(ok=False, text="Token sync rejected")
            first_round = {name: Client().post(url, data=data).status_code for name, (url, data) in attempts.items()}
            second_round = {name: Client().post(url, data=data).status_code for name, (url, data) in attempts.items()}

        self.assertEqual(first_round, {"login": 200, "password-expired": 200, "otp-sync": 200})
        self.assertEqual(second_round, {"login": 429, "password-expired": 429, "otp-sync": 429})


@override_settings(TRUSTED_PROXY_HOPS=0, AUTH_RATE_LIMIT_LOGIN_LIMIT=5)
class PasswordGuessAliasTests(TestCase):
    """One account must have one budget however its identifier is spelled."""

    def setUp(self) -> None:
        super().setUp()
        cache.clear()

    def _login(self, username: str, password: str = "guess", otp: str = "") -> int:
        return Client().post(
            reverse("login"), data={"username": username, "password": password, "otp": otp}
        ).status_code

    def test_every_spelling_of_one_account_shares_one_budget(self) -> None:
        spellings = ["alice", "alice@example.org", "Alice", "\uff41lice", "ALICE@example.org", "alice"]

        with (
            patch(
                "core.auth_throttle.FreeIPAUser.find_by_email",
                autospec=True,
                return_value=SimpleNamespace(username="alice"),
            ),
            patch(
                "core.freeipa.auth_backend._get_freeipa_client",
                autospec=True,
                side_effect=exceptions.InvalidSessionPassword("bad", 401),
            ) as freeipa_login,
        ):
            statuses = [self._login(spelling) for spelling in spellings]

        self.assertEqual(statuses[-1], 429)
        self.assertEqual(freeipa_login.call_count, 5)

    def test_unresolvable_principal_is_rejected_without_a_freeipa_check(self) -> None:
        # FreeIPA would kinit "alice@REALM" as alice, outside any bucket we can name.
        with (
            patch("core.auth_throttle.FreeIPAUser.find_by_email", autospec=True, return_value=None),
            patch("core.freeipa.auth_backend._get_freeipa_client", autospec=True) as freeipa_login,
        ):
            response = Client().post(reverse("login"), data={"username": "alice@EXAMPLE.TEST", "password": "guess"})

        self.assertEqual(response.status_code, 200)
        freeipa_login.assert_not_called()

    def test_email_lookup_failure_is_rejected_without_a_freeipa_check_or_a_crash(self) -> None:
        new_password = "N3w-Correct-Horse-Battery"
        with (
            patch("core.auth_throttle.FreeIPAUser.find_by_email", autospec=True, side_effect=RuntimeError("ipa down")),
            patch("core.freeipa.auth_backend._get_freeipa_client", autospec=True) as freeipa_login,
            patch("core.views_auth._build_freeipa_client", autospec=True) as build_client,
            patch("core.views_auth.requests.Session", autospec=True) as session_class,
        ):
            login = Client().post(reverse("login"), data={"username": "alice@example.org", "password": "guess"})
            expired = Client().post(
                reverse("password-expired"),
                data={
                    "username": "alice@example.org",
                    "current_password": "guess",
                    "new_password": new_password,
                    "confirm_new_password": new_password,
                },
            )
            sync = Client().post(
                reverse("otp-sync"),
                data={"username": "alice@example.org", "password": "g", "first_code": "1", "second_code": "2"},
            )

        self.assertEqual([login.status_code, expired.status_code, sync.status_code], [200, 200, 200])
        freeipa_login.assert_not_called()
        build_client.return_value.change_password.assert_not_called()
        session_class.return_value.post.assert_not_called()

    def test_username_outside_freeipa_uid_charset_is_rejected_without_a_freeipa_check(self) -> None:
        with patch("core.freeipa.auth_backend._get_freeipa_client", autospec=True) as freeipa_login:
            response = Client().post(reverse("login"), data={"username": "ali ce/../x", "password": "guess"})

        self.assertEqual(response.status_code, 200)
        freeipa_login.assert_not_called()

    def test_otp_on_an_account_without_tokens_costs_one_freeipa_check_per_request(self) -> None:
        with (
            patch("core.forms_auth.FreeIPAUser.otp_tokens", autospec=True, return_value=[]),
            patch(
                "core.freeipa.auth_backend._get_freeipa_client",
                autospec=True,
                side_effect=exceptions.InvalidSessionPassword("bad", 401),
            ) as freeipa_login,
        ):
            statuses = [self._login("alice", otp="123456") for _ in range(6)]

        self.assertEqual(statuses[-1], 429)
        self.assertEqual(freeipa_login.call_count, 5)
        self.assertEqual({call.args for call in freeipa_login.call_args_list}, {("alice", "guess")})

    def test_password_expired_and_otp_sync_charge_the_canonical_uid(self) -> None:
        new_password = "N3w-Correct-Horse-Battery"
        expired = {
            "username": "alice@example.org",
            "current_password": "guess",
            "new_password": new_password,
            "confirm_new_password": new_password,
        }
        sync = {"username": "ALICE", "password": "guess", "first_code": "123456", "second_code": "654321"}

        with (
            override_settings(AUTH_RATE_LIMIT_LOGIN_LIMIT=2),
            patch(
                "core.auth_throttle.FreeIPAUser.find_by_email",
                autospec=True,
                return_value=SimpleNamespace(username="alice"),
            ),
            patch("core.views_auth._build_freeipa_client", autospec=True) as build_client,
            patch("core.views_auth.requests.Session", autospec=True) as session_class,
        ):
            build_client.return_value.change_password.side_effect = exceptions.PWChangeInvalidPassword("bad", 400)
            session_class.return_value.post.return_value = SimpleNamespace(ok=False, text="Token sync rejected")
            first = Client().post(reverse("password-expired"), data=expired).status_code
            second = Client().post(reverse("otp-sync"), data=sync).status_code
            third = Client().post(reverse("password-expired"), data=expired).status_code

        self.assertEqual((first, second, third), (200, 200, 429))
        self.assertEqual(build_client.return_value.change_password.call_args.args[0], "alice")
        self.assertEqual(session_class.return_value.post.call_args.kwargs["data"]["user"], "alice")

    def test_unresolvable_principal_is_rejected_by_password_expired_and_otp_sync(self) -> None:
        new_password = "N3w-Correct-Horse-Battery"
        with (
            patch("core.auth_throttle.FreeIPAUser.find_by_email", autospec=True, return_value=None),
            patch("core.views_auth._build_freeipa_client", autospec=True) as build_client,
            patch("core.views_auth.requests.Session", autospec=True) as session_class,
        ):
            Client().post(
                reverse("password-expired"),
                data={
                    "username": "alice@EXAMPLE.TEST",
                    "current_password": "guess",
                    "new_password": new_password,
                    "confirm_new_password": new_password,
                },
            )
            Client().post(
                reverse("otp-sync"),
                data={"username": "alice@EXAMPLE.TEST", "password": "g", "first_code": "1", "second_code": "2"},
            )

        build_client.return_value.change_password.assert_not_called()
        session_class.return_value.post.assert_not_called()


class AdminLoginTests(TestCase):
    def test_admin_login_hands_off_to_the_throttled_login_page(self) -> None:
        # Django's own admin login form authenticates against FreeIPA outside the login throttle.
        with patch("django.contrib.auth.forms.authenticate", autospec=True, return_value=None) as authenticate_mock:
            get_response = Client().get("/admin/login/?next=/admin/")
            post_response = Client().post("/admin/login/?next=/admin/", data={"username": "alice", "password": "guess"})

        self.assertRedirects(get_response, "/login/?next=/admin/", fetch_redirect_response=False)
        self.assertRedirects(post_response, "/login/?next=/admin/", fetch_redirect_response=False)
        authenticate_mock.assert_not_called()


class AuthRateLimitEndpointTests(TestCase):

    def test_login_denial_returns_error_and_emits_structured_log(self) -> None:
        client = Client()

        with (
            patch("core.auth_throttle.allow_request", return_value=False) as allow_mock,
            patch("core.auth_throttle.logger.warning") as warning_mock,
            patch("django.contrib.auth.forms.authenticate", autospec=True, return_value=None),
        ):
            response = client.post(
                reverse("login"),
                data={"username": "Alice", "password": "bad-password"},
                REMOTE_ADDR="198.51.100.20",
            )

        self.assertEqual(response.status_code, 429)
        self.assertContains(response, "Too many login attempts", status_code=429)
        allow_mock.assert_called_once()
        warning_mock.assert_called_once()

        allow_kwargs = allow_mock.call_args.kwargs
        self.assertEqual(allow_kwargs["scope"], "auth.login")
        self.assertEqual(allow_kwargs["key_parts"], ["198.51.100.20", "alice"])

        log_extra = warning_mock.call_args.kwargs["extra"]
        self.assertEqual(log_extra["event"], "astra.security.rate_limit.denied")
        self.assertEqual(log_extra["component"], "auth")
        self.assertEqual(log_extra["outcome"], "denied")
        self.assertEqual(log_extra["http_method"], "POST")
        self.assertIn("ip_hash", log_extra)
        self.assertIn("subject_hash", log_extra)
        self.assertNotIn("198.51.100.20", str(log_extra))
        self.assertNotIn("alice", str(log_extra).lower())

    def test_password_reset_denial_returns_error_and_does_not_send_email(self) -> None:
        client = Client()

        with (
            patch("core.views_auth.allow_request", return_value=False, create=True) as allow_mock,
            patch("core.auth_throttle.logger.warning") as warning_mock,
            patch("core.password_reset.queue_templated_email", autospec=True) as queue_email_mock,
        ):
            response = client.post(
                reverse("password-reset"),
                data={"username_or_email": "alice@example.com"},
                REMOTE_ADDR="198.51.100.21",
            )

        self.assertEqual(response.status_code, 429)
        self.assertContains(response, "Too many password reset attempts", status_code=429)
        queue_email_mock.assert_not_called()
        allow_mock.assert_called_once()
        warning_mock.assert_called_once()

        allow_kwargs = allow_mock.call_args.kwargs
        self.assertEqual(allow_kwargs["scope"], "auth.password_reset_request")
        self.assertEqual(allow_kwargs["key_parts"], ["198.51.100.21", "alice@example.com"])

        log_extra = warning_mock.call_args.kwargs["extra"]
        self.assertEqual(log_extra["event"], "astra.security.rate_limit.denied")
        self.assertEqual(log_extra["component"], "auth")
        self.assertEqual(log_extra["outcome"], "denied")
        self.assertEqual(log_extra["http_method"], "POST")
        self.assertIn("ip_hash", log_extra)
        self.assertIn("subject_hash", log_extra)
        self.assertNotIn("198.51.100.21", str(log_extra))
        self.assertNotIn("alice@example.com", str(log_extra).lower())

    def test_registration_denial_returns_error_and_does_not_stage_user(self) -> None:
        client = Client()

        with (
            patch("core.views_registration.allow_request", return_value=False, create=True) as allow_mock,
            patch("core.auth_throttle.logger.warning") as warning_mock,
            patch("core.views_registration.FreeIPAUser.get_client", autospec=True) as get_client_mock,
        ):
            response = client.post(
                reverse("register"),
                data={
                    "username": "alice",
                    "first_name": "Alice",
                    "last_name": "User",
                    "email": "alice@example.com",
                    "over_16": "on",
                },
                REMOTE_ADDR="198.51.100.22",
            )

        self.assertEqual(response.status_code, 429)
        self.assertContains(response, "Too many registration attempts", status_code=429)
        self.assertNotContains(
            response,
            "An error occurred while creating the account, please try again.",
            status_code=429,
        )
        get_client_mock.assert_not_called()
        allow_mock.assert_called_once()
        warning_mock.assert_called_once()

        allow_kwargs = allow_mock.call_args.kwargs
        self.assertEqual(allow_kwargs["scope"], "auth.registration_initiation")
        self.assertEqual(allow_kwargs["key_parts"], ["198.51.100.22"])

        log_extra = warning_mock.call_args.kwargs["extra"]
        self.assertEqual(log_extra["event"], "astra.security.rate_limit.denied")
        self.assertEqual(log_extra["component"], "auth")
        self.assertEqual(log_extra["outcome"], "denied")
        self.assertEqual(log_extra["http_method"], "POST")
        self.assertIn("ip_hash", log_extra)
        self.assertIn("subject_hash", log_extra)
        self.assertNotIn("198.51.100.22", str(log_extra))
        self.assertNotIn("alice@example.com", str(log_extra).lower())

    @override_settings(
        REGISTRATION_OPEN=True,
        DEBUG=False,
        AUTH_RATE_LIMIT_REGISTRATION_LIMIT=2,
        AUTH_RATE_LIMIT_REGISTRATION_WINDOW_SECONDS=900,
    )
    def test_registration_is_limited_per_client_whatever_the_username(self) -> None:
        # A fresh username/email per attempt must not buy a fresh throttle bucket.
        cache.clear()
        staging_client = SimpleNamespace(stageuser_add=Mock(return_value={"result": {}}))

        with (
            patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=staging_client),
            patch("core.views_registration._send_registration_email", autospec=True),
        ):
            statuses = [
                Client().post(
                    reverse("register"),
                    data={
                        "username": f"probe{index}",
                        "first_name": "Probe",
                        "last_name": "User",
                        "email": f"probe{index}@example.com",
                        "over_16": "on",
                    },
                    REMOTE_ADDR="198.51.100.24",
                ).status_code
                for index in range(3)
            ]

        self.assertEqual(statuses[-1], 429)
        self.assertEqual(staging_client.stageuser_add.call_count, 2)

    @override_settings(
        REGISTRATION_OPEN=True,
        DEBUG=False,
        AUTH_RATE_LIMIT_REGISTRATION_LIMIT=2,
        AUTH_RATE_LIMIT_REGISTRATION_WINDOW_SECONDS=900,
    )
    def test_registration_repeated_backend_failures_then_denial_shows_429_message(self) -> None:
        client = Client()
        cache.clear()

        failing_client = SimpleNamespace(stageuser_add=Mock(side_effect=exceptions.FreeIPAError("backend down")))

        with patch(
            "core.views_registration.FreeIPAUser.get_client",
            autospec=True,
            return_value=failing_client,
        ) as get_client_mock:
            first_response = client.post(
                reverse("register"),
                data={
                    "username": "alice",
                    "first_name": "Alice",
                    "last_name": "User",
                    "email": "alice@example.com",
                    "over_16": "on",
                },
                REMOTE_ADDR="198.51.100.23",
            )
            second_response = client.post(
                reverse("register"),
                data={
                    "username": "alice",
                    "first_name": "Alice",
                    "last_name": "User",
                    "email": "alice@example.com",
                    "over_16": "on",
                },
                REMOTE_ADDR="198.51.100.23",
            )
            third_response = client.post(
                reverse("register"),
                data={
                    "username": "alice",
                    "first_name": "Alice",
                    "last_name": "User",
                    "email": "alice@example.com",
                    "over_16": "on",
                },
                REMOTE_ADDR="198.51.100.23",
            )

        self.assertEqual(first_response.status_code, 200)
        self.assertContains(first_response, "An error occurred while creating the account, please try again.")
        self.assertEqual(second_response.status_code, 200)
        self.assertContains(second_response, "An error occurred while creating the account, please try again.")
        self.assertEqual(third_response.status_code, 429)
        self.assertContains(third_response, "Too many registration attempts. Please try again later.", status_code=429)
        self.assertNotContains(
            third_response,
            "An error occurred while creating the account, please try again.",
            status_code=429,
        )
        self.assertEqual(get_client_mock.call_count, 2)

        cache.clear()