"""A mailed link approves a browser, so a blocked owner can sign in without changing the password."""

import re
from typing import override
from urllib.parse import unquote

from django.conf import settings
from django.http import HttpResponse
from django.test import Client, override_settings
from django.urls import reverse
from post_office.models import Email

from core.auth_throttle import device_cookie_name
from core.models import RateLimitCounter
from core.tests.test_login_recovery import _ADDRESS, _NEW_CHANGE, _OLD_CHANGE, _RecoveryTestCase
from core.tests.test_password_guess_budgets import _device_cookie
from core.tests.utils_test_data import login_as_freeipa
from core.tokens import make_password_reset_token

_EMAIL = "alice@example.com"
_OTHER_ADDRESS = "198.51.100.2"


@override_settings(AUTH_RATE_LIMIT_ACCOUNT_DAILY_FAILURE_LIMIT=3, AUTH_RATE_LIMIT_ACCOUNT_FAILURE_LIMIT=5)
class _ApprovalTestCase(_RecoveryTestCase):
    @override
    def setUp(self) -> None:
        super().setUp()
        self.email = _EMAIL
        self.notice = self._patch("core.views_auth.send_account_security_notice")

    @override
    def _user_data(self) -> dict[str, list[str]]:
        return {**super()._user_data(), "mail": [self.email]}

    def _request(self, identifier: str = "alice", *, client: Client | None = None, ip: str = _ADDRESS) -> HttpResponse:
        return (client or Client()).post(
            reverse("api-browser-approval-request"), data={"username_or_email": identifier}, REMOTE_ADDR=ip
        )

    def _mails(self, url_name: str = "browser-approval-confirm") -> list[str]:
        """The tokens of the links to `url_name` mailed so far, oldest first."""
        pattern = re.compile(re.escape(reverse(url_name)) + r"\?token=([^\s\"<]+)")
        return [
            unquote(match[1])
            for mail in Email.objects.filter(to=_EMAIL).order_by("pk")
            if (match := pattern.search(mail.message))
        ]

    def _mailed_token(self) -> str:
        self.assertEqual(self._request().status_code, 200)
        return self._mails()[-1]

    def _confirm(self, client: Client, token: str, *, method: str = "post", ip: str = _ADDRESS) -> HttpResponse:
        url = f"{reverse('api-browser-approval-confirm')}?token={token}"
        return client.get(url, REMOTE_ADDR=ip) if method == "get" else client.post(url, REMOTE_ADDR=ip)

    def _spend_daily_budget(self) -> None:
        for index in range(3):
            self._login(ip=f"203.0.113.{index + 1}")

    def _login_with(self, client: Client, password: str) -> int:
        return client.post(
            reverse("login"), data={"username": "alice", "password": password}, REMOTE_ADDR=_ADDRESS
        ).status_code


class ApprovedBrowserTests(_ApprovalTestCase):
    def test_the_approved_browser_gets_past_the_daily_block_and_no_other_does(self) -> None:
        self._spend_daily_budget()
        browser = Client()
        refused = browser.post(reverse("login"), data={"username": "alice", "password": "right"}, REMOTE_ADDR=_ADDRESS)
        self.assertEqual(refused.status_code, 429)
        token = self._mailed_token()

        opened = self._confirm(browser, token, method="get")
        self.assertEqual((opened.status_code, opened.json()), (200, {"username": "alice"}))
        self.assertNotIn(device_cookie_name("alice"), opened.cookies)
        self.notice.assert_not_called()

        approved = self._confirm(browser, token)

        self.assertEqual((approved.status_code, approved.json()), (200, {"ok": True}))
        self.notice.assert_called_once_with(
            username="alice", change="A browser was approved to sign in to your account."
        )
        self.assertEqual(self._login(password="right", ip=_OTHER_ADDRESS).status_code, 429)
        self.assertEqual(self._login_with(browser, "right"), 302)

    def test_approving_clears_nothing_and_leaves_other_browsers_and_sessions_alone(self) -> None:
        signed_in = Client()
        login_as_freeipa(signed_in, "alice", fingerprint=_OLD_CHANGE)
        other_browser = _device_cookie("alice", _OLD_CHANGE)
        self._spend_daily_budget()
        token = self._mailed_token()
        account_rows = RateLimitCounter.objects.filter(key__contains="auth.account_failures")
        before = sorted(account_rows.values_list("key", "count"))
        self.assertTrue(before)

        self.assertEqual(self._confirm(Client(), token).status_code, 200)

        self.assertEqual(sorted(account_rows.values_list("key", "count")), before)
        self.assertEqual(self.password_change, _OLD_CHANGE)
        self.assertEqual(self._login(password="right", cookie=other_browser).status_code, 302)
        self.assertEqual(signed_in.get(reverse("login")).status_code, 302)

    @override_settings(AUTH_RATE_LIMIT_ACCOUNT_DAILY_FAILURE_LIMIT=100, AUTH_RATE_LIMIT_ACCOUNT_FAILURE_LIMIT=100)
    def test_approving_lets_a_client_that_used_up_its_attempts_try_again(self) -> None:
        browser = Client()
        for _ in range(settings.AUTH_RATE_LIMIT_LOGIN_LIMIT):
            self._login_with(browser, "guess")
        self.assertEqual(self._login_with(browser, "right"), 429)

        self.assertEqual(self._confirm(browser, self._mailed_token()).status_code, 200)

        self.assertEqual(self._login_with(browser, "right"), 302)

    def test_wrong_passwords_from_the_approved_browser_are_still_counted(self) -> None:
        self._spend_daily_budget()
        browser = Client()
        self._confirm(browser, self._mailed_token())

        statuses = [self._login_with(browser, "guess") for _ in range(4)]

        # Two more fill the short budget, then a known device has one failure left per window.
        self.assertEqual(statuses, [200, 200, 200, 429])

    def test_a_link_issued_under_a_password_the_cache_still_shows_is_refused(self) -> None:
        token = self._mailed_token()

        def refresh(_username: str) -> None:
            self.password_change = _NEW_CHANGE

        self._patch("core.views_auth.invalidate_user_cache", side_effect=refresh)

        response = self._confirm(Client(), token)

        self.assertEqual(response.status_code, 400)
        self.assertNotIn(device_cookie_name("alice"), response.cookies)


class RefusedApprovalLinkTests(_ApprovalTestCase):
    def _assert_refused(self, token: str) -> None:
        for method in ("get", "post"):
            response = self._confirm(Client(), token, method=method)
            self.assertEqual(response.status_code, 400, method)
            self.assertIn("error", response.json())
            self.assertNotIn(device_cookie_name("alice"), response.cookies)
        self.notice.assert_not_called()

    def test_tampered_missing_and_reset_tokens_are_refused(self) -> None:
        reset_token = make_password_reset_token({"u": "alice", "e": _EMAIL, "lpc": _OLD_CHANGE})
        for token in ("", self._mailed_token()[:-2] + "xx", reset_token):
            with self.subTest(token=token):
                self._assert_refused(token)

    def test_an_approval_token_does_not_reset_the_password(self) -> None:
        token = self._mailed_token()

        response = Client().get(f"{reverse('api-password-reset-confirm')}?token={token}")

        self.assertEqual(response.status_code, 400)

    def test_an_expired_link_is_refused(self) -> None:
        token = self._mailed_token()

        with override_settings(PASSWORD_RESET_TOKEN_TTL_SECONDS=-1):
            self._assert_refused(token)

    def test_a_changed_password_invalidates_the_link(self) -> None:
        token = self._mailed_token()
        self.password_change = _NEW_CHANGE

        self._assert_refused(token)

    def test_a_changed_email_invalidates_the_link(self) -> None:
        token = self._mailed_token()
        self.email = "elsewhere@example.com"

        self._assert_refused(token)

    @override_settings(AUTH_RATE_LIMIT_PASSWORD_RESET_LIMIT=1)
    def test_one_link_cannot_be_used_to_provoke_lookups_without_end(self) -> None:
        token = self._mailed_token()

        statuses = [self._confirm(Client(), token).status_code for _ in range(2)]

        self.assertEqual(statuses, [200, 429])


class ApprovalRequestTests(_ApprovalTestCase):
    def test_known_and_unknown_identifiers_get_the_same_answer(self) -> None:
        self._patch("core.password_reset.FreeIPAUser.find_by_email", return_value=None)

        answers = [self._request(identifier) for identifier in ("alice", "mallory", "mallory@example.com")]

        self.assertEqual([(a.status_code, a.json()) for a in answers], [(200, {"ok": True})] * 3)
        self.assertEqual(Email.objects.count(), 1)

    def test_the_mail_cooldown_is_separate_from_the_reset_mail(self) -> None:
        for _ in range(3):
            self.assertEqual(self._request().status_code, 200)
        self.assertEqual(len(self._mails()), 2)

        Client().post(reverse("api-password-reset-request"), data={"username_or_email": "alice"})

        self.assertEqual(len(self._mails("password-reset-confirm")), 1)

    @override_settings(AUTH_RATE_LIMIT_PASSWORD_RESET_REQUEST_LIMIT=2)
    def test_requests_are_limited_per_client_apart_from_reset_requests(self) -> None:
        statuses = [self._request().status_code for _ in range(3)]
        reset = Client().post(
            reverse("api-password-reset-request"), data={"username_or_email": "alice"}, REMOTE_ADDR=_ADDRESS
        )

        self.assertEqual(statuses, [200, 200, 429])
        self.assertEqual(reset.status_code, 200)

    @override_settings(MAIL_UNTRUSTED_VOLUME_ALERT_THRESHOLD=1)
    def test_the_mail_counts_as_caused_by_an_untrusted_visitor(self) -> None:
        with self.assertLogs("core.rate_limit", level="WARNING") as logs:
            self._request()

        self.assertIn("High volume of mail", logs.output[0])


class LoginPageOfferTests(_ApprovalTestCase):
    def test_every_throttled_login_offers_the_approval_link_and_a_wrong_password_does_not(self) -> None:
        link = f'href="{reverse("browser-approval")}"'

        wrong = self._login()
        self._spend_daily_budget()
        blocked = self._login()

        self.assertNotIn(link, wrong.content.decode())
        self.assertEqual(blocked.status_code, 429)
        self.assertIn(link, blocked.content.decode())
        self.assertEqual(self.client.get(reverse("browser-approval")).status_code, 200)
        self.assertEqual(self.client.get(reverse("browser-approval-confirm")).status_code, 200)
