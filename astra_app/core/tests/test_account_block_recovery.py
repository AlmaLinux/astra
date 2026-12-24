from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.core.management import call_command
from django.http import HttpResponse
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from python_freeipa import exceptions

from core.auth_throttle import device_cookie_name
from core.freeipa.user import FreeIPAUser
from core.tests.test_password_reset_flow import _post_confirm, _ResetBackend, _user
from core.tests.utils_test_data import patch_freeipa_users

_WINDOW = 20 * 60
_DAY = 24 * 60 * 60


def _wrong_password():
    return patch(
        "core.freeipa.auth_backend.get_freeipa_client",
        autospec=True,
        side_effect=exceptions.InvalidSessionPassword("bad", 401),
    )


@override_settings(
    TRUSTED_PROXY_HOPS=0,
    AUTH_RATE_LIMIT_LOGIN_LIMIT=1000,
    AUTH_RATE_LIMIT_CLIENT_FAILURE_LIMIT=1000,
    AUTH_RATE_LIMIT_ACCOUNT_FAILURE_LIMIT=1000,
    AUTH_RATE_LIMIT_ACCOUNT_DAILY_FAILURE_LIMIT=3,
    AUTH_RATE_LIMIT_PASSWORD_RESET_LIMIT=1000,
    AUTH_RATE_LIMIT_ACCOUNT_FAILURE_WINDOW_SECONDS=60,
)
class AccountBlockRecoveryTests(TestCase):
    """An account whose daily failure budget strangers spent must be recoverable by its owner."""

    def _login(self, ip: str, *, cookies: dict[str, str] | None = None, password: str = "guess"):
        client = Client()
        for name, value in (cookies or {}).items():
            client.cookies[name] = value
        return client.post(reverse("login"), data={"username": "alice", "password": password}, REMOTE_ADDR=ip)

    def _block_alice(self) -> None:
        with _wrong_password():
            for index in range(1, 4):
                self._login(f"203.0.113.{index}")
        self.assertEqual(self._login("203.0.113.50").status_code, 429)

    def _login_succeeds(self, ip: str) -> bool:
        user_data = {"uid": ["alice"], "krblastpwdchange": ["20260101000000Z"]}
        with (
            patch("core.freeipa.auth_backend.get_freeipa_client", autospec=True),
            patch("core.freeipa.user.FreeIPAUser._fetch_full_user", autospec=True, return_value=user_data),
            patch_freeipa_users(FreeIPAUser("alice", user_data)),
        ):
            return self._login(ip, password="right").status_code == 302

    def _reset(self, *, has_otp: bool = False, client: Client | None = None) -> tuple[HttpResponse, _ResetBackend]:
        backend = _ResetBackend("alice", has_otp=has_otp)
        backend.change_password.side_effect = [True]
        find_patch, svc_patch, pw_patch = backend.patches()
        with find_patch, svc_patch, pw_patch, patch("core.views_auth.send_password_reset_success_email"):
            response = _post_confirm(client or Client(), backend.token("alice"), otp="123456" if has_otp else "")
        return response, backend

    def test_a_completed_reset_ends_the_block(self) -> None:
        self._block_alice()

        response, _backend = self._reset()

        self.assertEqual(response.status_code, 200)
        self.assertTrue(self._login_succeeds("198.51.100.7"))

    def test_a_reset_is_not_refused_by_the_block_for_an_otp_account(self) -> None:
        self._block_alice()

        response, backend = self._reset(has_otp=True)

        self.assertEqual(response.status_code, 200)
        backend.change_password.assert_called_once()
        self.assertTrue(self._login_succeeds("198.51.100.8"))

    def test_a_wrong_otp_during_a_block_still_counts_against_the_shared_budget(self) -> None:
        self._block_alice()
        backend = _ResetBackend("alice", has_otp=True)
        find_patch, svc_patch, pw_patch = backend.patches()
        with find_patch, svc_patch, pw_patch, patch("core.views_auth.record_password_failure") as record:
            response = _post_confirm(Client(), backend.token("alice"), otp="000000")

        self.assertEqual(response.status_code, 400)
        record.assert_called_once()

    def test_the_browser_that_reset_keeps_working_after_the_block_is_renewed(self) -> None:
        self._block_alice()
        client = Client()

        response, backend = self._reset(client=client)
        self.assertIn(device_cookie_name("alice"), response.cookies)
        self._block_alice_again()

        refreshed = SimpleNamespace(last_password_change=backend.lpc["alice"])
        with _wrong_password(), patch("core.auth_throttle.FreeIPAUser.get", autospec=True, return_value=refreshed):
            owner = self._login("198.51.100.60", cookies={device_cookie_name("alice"): client.cookies[device_cookie_name("alice")].value})
            stranger = self._login("198.51.100.61")

        self.assertEqual((owner.status_code, stranger.status_code), (200, 429))

    def _block_alice_again(self) -> None:
        with _wrong_password():
            for index in range(10, 13):
                self._login(f"203.0.113.{index}")

    def test_a_failed_reset_issues_no_device_cookie_and_keeps_the_block(self) -> None:
        self._block_alice()
        backend = _ResetBackend("alice")
        find_patch, svc_patch, pw_patch = backend.patches()
        with find_patch, svc_patch, pw_patch, patch("core.views_auth.send_account_security_notice"):
            response = _post_confirm(Client(), backend.token("alice"))

        self.assertEqual(response.status_code, 400)
        self.assertNotIn(device_cookie_name("alice"), response.cookies)
        self.assertEqual(self._login("203.0.113.70").status_code, 429)

    def test_the_management_command_clears_the_block_and_logs_it(self) -> None:
        self._block_alice()

        with self.assertLogs("core.auth_throttle", level="WARNING") as logs:
            call_command("clear_login_block", "Alice")

        self.assertTrue(self._login_succeeds("198.51.100.9"))
        record = next(r for r in logs.records if getattr(r, "event", "") == "astra.security.auth.account_block_cleared")
        self.assertEqual(record.reason, "admin")
        self.assertNotIn("alice", record.subject_hash)


@override_settings(
    TRUSTED_PROXY_HOPS=0,
    AUTH_RATE_LIMIT_PASSWORD_RESET_REQUEST_LIMIT=1000,
    AUTH_RATE_LIMIT_PASSWORD_RESET_TARGET_WINDOW_SECONDS=_WINDOW,
    DEFAULT_FROM_EMAIL="noreply@example.com",
)
class PasswordResetMailCooldownTests(TestCase):
    """Two mails in an account's first 20 minutes, then one per 20 minutes, so a live link is always in the inbox."""

    def setUp(self) -> None:
        super().setUp()
        self.start = timezone.now()
        self.requests_made = 0
        self.now_patch = patch("core.rate_limit.timezone.now", return_value=self.start)
        self.now = self.now_patch.start()
        self.addCleanup(self.now_patch.stop)
        find_patch = patch("core.views_auth.find_user_for_password_reset", autospec=True, return_value=_user("alice"))
        send_patch = patch("core.views_auth.send_password_reset_email", autospec=True)
        find_patch.start()
        self.send = send_patch.start()
        self.addCleanup(find_patch.stop)
        self.addCleanup(send_patch.stop)

    def _request(self, after_seconds: int) -> HttpResponse:
        self.now.return_value = self.start + timedelta(seconds=after_seconds)
        self.requests_made += 1
        # A new client each time, so only the per-account scope can refuse.
        return self.client.post(
            reverse("api-password-reset-request"),
            data={"username_or_email": "alice"},
            REMOTE_ADDR=f"198.51.100.{self.requests_made}",
        )

    def _mails_sent_by(self, offsets: list[int]) -> list[bool]:
        sent = []
        for offset in offsets:
            before = self.send.call_count
            response = self._request(offset)
            self.assertEqual((response.status_code, response.json()), (200, {"ok": True}))
            sent.append(self.send.call_count > before)
        return sent

    def test_first_window_allows_two_mails_and_no_third(self) -> None:
        self.assertEqual(self._mails_sent_by([0, 5, 600]), [True, True, False])

    def test_later_windows_allow_one_mail_each(self) -> None:
        sent = self._mails_sent_by([0, 5, 600, _WINDOW + 1, _WINDOW + 60, 2 * _WINDOW + 1])

        self.assertEqual(sent, [True, True, False, True, False, True])

    def test_the_first_window_returns_after_a_day(self) -> None:
        sent = self._mails_sent_by([0, 5, _DAY + _WINDOW, _DAY + _WINDOW + 5])

        self.assertEqual(sent, [True, True, True, True])

    def test_requests_spread_over_the_first_hour_do_not_silence_the_account_for_the_day(self) -> None:
        self._mails_sent_by([minute * 6 * 60 for minute in range(10)])

        self.assertEqual(self._mails_sent_by([3 * 60 * 60]), [True])
