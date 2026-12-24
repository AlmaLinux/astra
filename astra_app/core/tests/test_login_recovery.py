"""After wrong passwords, the owner's own ways back in (a reset link, the right password, a known browser) work."""

from typing import override
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.http import HttpResponse
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from python_freeipa import exceptions

from core.auth_throttle import device_cookie_name
from core.freeipa.user import FreeIPAUser
from core.tests.test_password_guess_budgets import _device_cookie
from core.tests.test_password_reset_flow import _post_confirm, _ResetBackend
from core.tests.utils_test_data import login_as_freeipa

_ADDRESS = "198.51.100.1"
_OLD_CHANGE = "20260101000000Z"
_NEW_CHANGE = "20260601000000Z"
_NEW_PASSWORD = "N3w-Correct-Horse-Battery"


@override_settings(TRUSTED_PROXY_HOPS=0)
class _RecoveryTestCase(TestCase):
    """alice's right password is "right"; `password_change` is the date of her current password."""

    @override
    def setUp(self) -> None:
        super().setUp()
        self.password_change = _OLD_CHANGE
        self._patch("core.freeipa.user.FreeIPAUser.get", side_effect=self._get_user)
        self._patch("core.freeipa.user.FreeIPAUser._fetch_full_user", side_effect=lambda *_args: self._user_data())
        self._patch("core.freeipa.auth_backend.get_freeipa_client", side_effect=self._kinit)
        self._patch("core.forms_security.password_min_length", return_value=None)
        for target in (
            "core.views_auth.send_password_reset_success_email",
            "core.views_auth.send_account_security_notice",
            "core.views_settings.password.send_account_security_notice",
        ):
            self._patch(target)

    def _patch(self, target: str, **kwargs: object) -> MagicMock:
        patcher = patch(target, **kwargs)
        mock = patcher.start()
        self.addCleanup(patcher.stop)
        return mock

    def _user_data(self) -> dict[str, list[str]]:
        return {"uid": ["alice"], "krblastpwdchange": [self.password_change], "fasstatusnote": ["US"]}

    def _get_user(self, username: str, **_kwargs: object) -> FreeIPAUser | None:
        return FreeIPAUser("alice", self._user_data()) if username == "alice" else None

    def _kinit(self, _username: str, password: str) -> MagicMock:
        if password == "right":
            return MagicMock()
        raise exceptions.InvalidSessionPassword("bad", 401)

    def _login(
        self,
        username: str = "alice",
        password: str = "guess",
        *,
        ip: str = _ADDRESS,
        cookie: str | None = None,
    ) -> HttpResponse:
        client = Client()
        if cookie is not None:
            client.cookies[device_cookie_name("alice")] = cookie
        return client.post(reverse("login"), data={"username": username, "password": password}, REMOTE_ADDR=ip)

    def _reset_backend(self, *, has_otp: bool) -> _ResetBackend:
        backend = _ResetBackend("alice", has_otp=has_otp)
        for reset_patch in backend.patches():
            reset_patch.start()
            self.addCleanup(reset_patch.stop)
        return backend

    def _reset(self, backend: _ResetBackend, *, has_otp: bool, succeeds: bool = True) -> HttpResponse:
        backend.change_password.side_effect = [True] if succeeds else exceptions.PWChangeInvalidPassword("bad", 400)
        return _post_confirm(Client(), backend.token("alice"), otp="123456" if has_otp else "", ip=_ADDRESS)


# Out of the way: the budget under test is this client's attempts at alice.
@override_settings(AUTH_RATE_LIMIT_ACCOUNT_FAILURE_LIMIT=100)
class ClientAttemptBudgetTests(_RecoveryTestCase):
    def _spend_attempts(self) -> None:
        for _ in range(settings.AUTH_RATE_LIMIT_LOGIN_LIMIT):
            self._login()
        self.assertEqual(self._login(password="right").status_code, 429)

    def _assert_a_reset_lets_the_same_client_log_in(self, *, has_otp: bool) -> None:
        backend = self._reset_backend(has_otp=has_otp)
        self._spend_attempts()

        self.assertEqual(self._reset(backend, has_otp=has_otp).status_code, 200)
        self.assertEqual(self._login(password="right").status_code, 302)

    def test_a_completed_reset_lets_the_same_client_log_in(self) -> None:
        self._assert_a_reset_lets_the_same_client_log_in(has_otp=False)

    def test_a_completed_reset_lets_the_same_client_log_in_to_an_otp_account(self) -> None:
        self._assert_a_reset_lets_the_same_client_log_in(has_otp=True)

    def test_correct_logins_are_not_counted_against_the_next(self) -> None:
        statuses = [
            self._login(password="right").status_code for _ in range(settings.AUTH_RATE_LIMIT_LOGIN_LIMIT + 1)
        ]

        self.assertEqual(statuses, [302] * len(statuses))

    @override_settings(AUTH_RATE_LIMIT_LOGIN_LIMIT=3, AUTH_RATE_LIMIT_NETWORK_MULTIPLIER=1)
    def test_a_login_does_not_reset_the_ipv6_site_counter(self) -> None:
        statuses = [self._login(password="right", ip=f"2001:db8:1:{index}::1").status_code for index in range(4)]

        self.assertEqual(statuses, [302] * 3 + [429])


class ResetConfirmWithOTPTests(_RecoveryTestCase):
    """The link proves the mailbox, so strangers' failures don't stop a reset, but its own still count."""

    @override_settings(AUTH_RATE_LIMIT_CLIENT_FAILURE_LIMIT=2)
    def test_a_spent_client_budget_does_not_refuse_a_reset(self) -> None:
        backend = self._reset_backend(has_otp=True)
        for index in range(2):
            self._login(f"user{index}")

        self.assertEqual(self._reset(backend, has_otp=True).status_code, 200)

    @override_settings(AUTH_RATE_LIMIT_CLIENT_FAILURE_LIMIT=2)
    def test_its_wrong_otps_count_against_the_client(self) -> None:
        backend = self._reset_backend(has_otp=True)
        for _ in range(2):
            self.assertEqual(self._reset(backend, has_otp=True, succeeds=False).status_code, 400)

        self.assertEqual(self._login("user0").status_code, 429)

    @override_settings(AUTH_RATE_LIMIT_LOGIN_LIMIT=2)
    def test_its_wrong_otps_count_against_this_clients_attempts_which_do_not_stop_it(self) -> None:
        backend = self._reset_backend(has_otp=True)
        for _ in range(2):
            self._reset(backend, has_otp=True, succeeds=False)

        self.assertEqual(self._login().status_code, 429)
        self.assertEqual(self._reset(backend, has_otp=True).status_code, 200)

    def test_the_short_account_block_still_refuses_it(self) -> None:
        # What keeps FreeIPA's own lockout from being reached holds for the owner's mailbox too.
        backend = self._reset_backend(has_otp=True)
        for index in range(settings.AUTH_RATE_LIMIT_ACCOUNT_FAILURE_LIMIT):
            self._login(ip=f"203.0.113.{index}")

        self.assertEqual(self._reset(backend, has_otp=True).status_code, 429)
        backend.change_password.assert_not_called()


@override_settings(AUTH_RATE_LIMIT_ACCOUNT_FAILURE_LIMIT=100, AUTH_RATE_LIMIT_ACCOUNT_DAILY_FAILURE_LIMIT=3)
class CompletedLoginDailyCountTests(_RecoveryTestCase):
    def _block_for_the_day(self) -> None:
        for index in range(3):
            self._login(ip=f"203.0.113.{index}")
        self.assertEqual(self._login(password="right", ip="203.0.113.50").status_code, 429)

    def test_a_login_on_a_known_browser_lets_a_new_one_in(self) -> None:
        self._block_for_the_day()

        self.assertEqual(self._login(password="right", cookie=_device_cookie("alice", _OLD_CHANGE)).status_code, 302)

        # The count started over too: one more wrong password does not bring the block back.
        self._login(ip="203.0.113.60")
        self.assertEqual(self._login(password="right", ip="203.0.113.61").status_code, 302)

    def test_a_refused_login_clears_nothing(self) -> None:
        self._block_for_the_day()

        # What FreeIPA answers to the right password with a missing or wrong OTP.
        self._login(password="guess", cookie=_device_cookie("alice", _OLD_CHANGE))

        self.assertEqual(self._login(password="right", ip="203.0.113.61").status_code, 429)


class PasswordChangeKeepsTheBrowserKnownTests(_RecoveryTestCase):
    def _change_password(self, *_args: object, **_kwargs: object) -> None:
        self.password_change = _NEW_CHANGE

    def _assert_passes_the_account_block(self, response: HttpResponse) -> None:
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn(device_cookie_name("alice"), response.cookies)
        cookie = response.cookies[device_cookie_name("alice")].value
        for index in range(settings.AUTH_RATE_LIMIT_ACCOUNT_FAILURE_LIMIT):
            self._login(ip=f"203.0.113.{index}")

        self.assertEqual(self._login(password="right", ip="203.0.113.50").status_code, 429)
        self.assertEqual(self._login(password="right", ip="203.0.113.51", cookie=cookie).status_code, 302)

    def test_after_a_change_in_settings(self) -> None:
        self._patch("core.views_settings.password.build_freeipa_client").return_value.change_password.side_effect = (
            self._change_password
        )
        client = Client()
        login_as_freeipa(client, "alice", fingerprint=_OLD_CHANGE)

        response = client.post(
            reverse("api-settings-password"),
            data={"current_password": "right", "new_password": _NEW_PASSWORD, "confirm_new_password": _NEW_PASSWORD},
        )

        self._assert_passes_the_account_block(response)

    def test_after_an_expired_password_change(self) -> None:
        self._patch("core.views_auth.build_freeipa_client").return_value.change_password.side_effect = (
            self._change_password
        )

        response = Client().post(
            reverse("api-password-expired"),
            data={
                "username": "alice",
                "current_password": "right",
                "new_password": _NEW_PASSWORD,
                "confirm_new_password": _NEW_PASSWORD,
            },
        )

        self._assert_passes_the_account_block(response)


class SharedAddressResetTests(_RecoveryTestCase):
    def test_reset_requests_allow_more_than_confirms(self) -> None:
        self._patch("core.views_auth.find_user_for_password_reset", return_value=None)
        requests = [
            Client()
            .post(reverse("api-password-reset-request"), data={"username_or_email": f"user{index}"})
            .status_code
            for index in range(6)
        ]
        patch.stopall()

        usernames = [f"user{index}" for index in range(6)]
        backend = _ResetBackend(*usernames)
        for reset_patch in backend.patches():
            reset_patch.start()
            self.addCleanup(reset_patch.stop)
        self._patch("core.views_auth.send_account_security_notice")
        self._patch("core.forms_security.password_min_length", return_value=None)
        confirms = [_post_confirm(Client(), backend.token(username)).status_code for username in usernames]

        self.assertEqual(requests, [200] * 6)
        self.assertEqual(confirms, [400] * 5 + [429])


class ThrottleMessageTests(_RecoveryTestCase):
    @override_settings(AUTH_RATE_LIMIT_CLIENT_FAILURE_LIMIT=2, AUTH_RATE_LIMIT_ACCOUNT_FAILURE_LIMIT=100)
    def test_every_refusal_says_how_to_get_back_in(self) -> None:
        for index in range(2):
            self._login(f"user{index}")
        spent_client = self._login()
        with override_settings(AUTH_RATE_LIMIT_LOGIN_LIMIT=1):
            self._login(ip="203.0.113.1")
            spent_attempts = self._login(ip="203.0.113.1")

        messages = [response.context["form"].non_field_errors() for response in (spent_client, spent_attempts)]
        self.assertEqual(messages[0], messages[1])
        self.assertIn("reset your password", messages[0][0])
