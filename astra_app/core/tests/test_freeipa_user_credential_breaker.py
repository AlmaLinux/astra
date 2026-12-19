from types import SimpleNamespace
from unittest.mock import patch

import requests
from django.core.cache import cache
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from python_freeipa import exceptions

from core.cache_tools import state_cache
from core.freeipa.auth_backend import FreeIPAAuthBackend
from core.freeipa.circuit_breaker import freeipa_breaker

_LOGIN_UNAVAILABLE = (
    "We cannot sign you in right now because AlmaLinux Accounts is temporarily unavailable. "
    "Please try again in a few minutes."
)
_PASSWORD_EXPIRED_POST = {
    "username": "alice",
    "current_password": "oldpw",
    "new_password": "N3w-Correct-Horse-Battery",
    "confirm_new_password": "N3w-Correct-Horse-Battery",
}
_OTP_SYNC_POST = {"username": "alice", "password": "pw", "first_code": "123456", "second_code": "234567"}


class _BreakerTestCase(TestCase):
    def setUp(self) -> None:
        super().setUp()
        cache.clear()
        self._clear_breaker()
        self.addCleanup(self._clear_breaker)

    @staticmethod
    def _clear_breaker() -> None:
        state_cache.delete_many(
            [freeipa_breaker.failures_key, freeipa_breaker.open_key, f"{freeipa_breaker.open_key}:probe"]
        )

    def _failures(self) -> int:
        return state_cache.get(freeipa_breaker.failures_key) or 0


class LoginBreakerTests(_BreakerTestCase):
    def _authenticate(self) -> tuple[object, object]:
        request = RequestFactory().post("/login/")
        user = FreeIPAAuthBackend().authenticate(request, username="alice", password="pw")
        return user, request

    def test_open_breaker_fails_the_login_at_once_without_calling_freeipa(self) -> None:
        freeipa_breaker.open()

        with patch("core.freeipa.auth_backend._get_freeipa_client", autospec=True) as freeipa_login:
            user, request = self._authenticate()

        self.assertIsNone(user)
        freeipa_login.assert_not_called()
        self.assertEqual(request._freeipa_auth_error, _LOGIN_UNAVAILABLE)  # type: ignore[attr-defined]

    def test_read_timeout_feeds_the_breaker_and_is_not_logged_as_an_error(self) -> None:
        with patch(
            "core.freeipa.auth_backend._get_freeipa_client",
            autospec=True,
            side_effect=requests.exceptions.ReadTimeout("read timed out"),
        ):
            with self.assertNoLogs("core.backends", level="ERROR"):
                user, request = self._authenticate()

        self.assertIsNone(user)
        self.assertEqual(request._freeipa_auth_error, _LOGIN_UNAVAILABLE)  # type: ignore[attr-defined]
        self.assertEqual(self._failures(), 1)

    def test_repeated_timeouts_open_the_breaker_for_later_logins(self) -> None:
        with patch(
            "core.freeipa.auth_backend._get_freeipa_client",
            autospec=True,
            side_effect=requests.exceptions.ConnectTimeout("connect timed out"),
        ) as freeipa_login:
            for _ in range(5):
                self._authenticate()

        self.assertEqual(freeipa_login.call_count, 3)

    def test_wrong_password_is_not_an_availability_failure(self) -> None:
        with patch(
            "core.freeipa.auth_backend._get_freeipa_client",
            autospec=True,
            side_effect=exceptions.InvalidSessionPassword("bad", 401),
        ):
            self._authenticate()

        self.assertEqual(self._failures(), 0)


class PasswordExpiredBreakerTests(_BreakerTestCase):
    def setUp(self) -> None:
        super().setUp()
        patcher = patch("core.forms_security.password_min_length", autospec=True, return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_open_breaker_skips_the_outbound_call(self) -> None:
        freeipa_breaker.open()

        with patch("core.views_auth._build_freeipa_client", autospec=True) as build_client:
            response = self.client.post(reverse("api-password-expired"), data=_PASSWORD_EXPIRED_POST)

        self.assertEqual(response.status_code, 400)
        build_client.return_value.change_password.assert_not_called()
        self.assertContains(response, "temporarily unavailable", status_code=400)

    def test_timeout_feeds_the_breaker_and_is_not_logged_as_an_error(self) -> None:
        with patch("core.views_auth._build_freeipa_client", autospec=True) as build_client:
            build_client.return_value.change_password.side_effect = requests.exceptions.ReadTimeout("slow")
            with self.assertNoLogs("core.views_auth", level="ERROR"):
                response = self.client.post(reverse("api-password-expired"), data=_PASSWORD_EXPIRED_POST)

        self.assertContains(response, "temporarily unavailable", status_code=400)
        self.assertEqual(self._failures(), 1)


@override_settings(FREEIPA_HOST="ipa.test", FREEIPA_VERIFY_SSL=False)
class OtpSyncBreakerTests(_BreakerTestCase):
    def test_open_breaker_skips_the_outbound_call(self) -> None:
        freeipa_breaker.open()

        with patch("core.views_auth.requests.Session", autospec=True) as session_class:
            response = self.client.post(reverse("api-otp-sync"), data=_OTP_SYNC_POST)

        self.assertEqual(response.status_code, 400)
        session_class.return_value.post.assert_not_called()
        self.assertContains(response, "temporarily unavailable", status_code=400)

    def test_timeout_feeds_the_breaker_and_is_not_logged_as_an_error(self) -> None:
        with patch("core.views_auth.requests.Session", autospec=True) as session_class:
            session_class.return_value.post.side_effect = requests.exceptions.ReadTimeout("slow")
            with self.assertNoLogs("core.views_auth", level="ERROR"):
                response = self.client.post(reverse("api-otp-sync"), data=_OTP_SYNC_POST)

        self.assertContains(response, "temporarily unavailable", status_code=400)
        self.assertEqual(self._failures(), 1)

    def test_post_uses_a_connect_and_read_timeout(self) -> None:
        with (
            override_settings(FREEIPA_CONNECT_TIMEOUT_SECONDS=2, FREEIPA_REQUEST_TIMEOUT_SECONDS=7),
            patch("core.views_auth.requests.Session", autospec=True) as session_class,
        ):
            session_class.return_value.post.return_value = SimpleNamespace(ok=False, text="Token sync rejected")
            self.client.post(reverse("api-otp-sync"), data=_OTP_SYNC_POST)

        self.assertEqual(session_class.return_value.post.call_args.kwargs["timeout"], (2, 7))
