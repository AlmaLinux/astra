"""Many people share one address (offices, conferences, mobile carriers): one of them must not shut out the rest."""

from typing import override
from unittest.mock import patch

from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponse
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from python_freeipa import exceptions

from core.auth_throttle import device_cookie_name
from core.freeipa.user import FreeIPAUser
from core.tests.test_password_guess_budgets import _CURRENT_PASSWORD_CHANGE, _device_cookie, _wrong_password
from core.tests.utils_test_data import login_as_freeipa, make_freeipa_user, patch_freeipa_users

_ADDRESS = "198.51.100.1"


def _alice_data() -> dict[str, list[str]]:
    return {"uid": ["alice"], "krblastpwdchange": [_CURRENT_PASSWORD_CHANGE], "fasstatusnote": ["US"]}


@override_settings(TRUSTED_PROXY_HOPS=0)
class SpentClientBudgetTests(TestCase):
    """Wrong passwords from an address refuse strangers there, not the owners of known accounts."""

    @override
    def setUp(self) -> None:
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)
        self.enterContext(patch_freeipa_users(FreeIPAUser("alice", _alice_data())))

    def _spend_client_budget(self) -> None:
        with _wrong_password():
            for index in range(settings.AUTH_RATE_LIMIT_CLIENT_FAILURE_LIMIT):
                self._post_login(f"user{index}")

    def _post_login(
        self, username: str, *, cookies: dict[str, str] | None = None, password: str = "guess"
    ) -> HttpResponse:
        client = Client()
        for name, value in (cookies or {}).items():
            client.cookies[name] = value
        return client.post(reverse("login"), data={"username": username, "password": password}, REMOTE_ADDR=_ADDRESS)

    def _right_password(self, username: str, *, cookies: dict[str, str] | None = None) -> int:
        with (
            patch("core.freeipa.auth_backend.get_freeipa_client", autospec=True),
            patch("core.freeipa.user.FreeIPAUser._fetch_full_user", autospec=True, return_value=_alice_data()),
        ):
            return self._post_login(username, cookies=cookies, password="right").status_code

    def _alices_browser(self) -> dict[str, str]:
        return {device_cookie_name("alice"): _device_cookie("alice")}

    def test_a_trusted_device_can_still_log_in(self) -> None:
        self._spend_client_budget()

        self.assertEqual(self._right_password("alice"), 429)
        self.assertEqual(self._right_password("alice", cookies=self._alices_browser()), 302)

    def test_a_trusted_device_can_still_log_in_with_its_email(self) -> None:
        self._spend_client_budget()

        with patch(
            "core.auth_throttle.FreeIPAUser.find_by_email", autospec=True, return_value=make_freeipa_user("alice")
        ):
            status = self._right_password("alice@example.org", cookies=self._alices_browser())

        self.assertEqual(status, 302)

    def test_only_a_current_cookie_for_that_account_passes(self) -> None:
        self._spend_client_budget()
        cases = {
            "another account's cookie": {device_cookie_name("bob"): _device_cookie("bob")},
            "another account's token under this name": {device_cookie_name("alice"): _device_cookie("bob")},
            "forged": {device_cookie_name("alice"): "forged"},
            "issued before a password change": {
                device_cookie_name("alice"): _device_cookie("alice", "20250101000000Z")
            },
        }

        for label, cookies in cases.items():
            with self.subTest(label), patch("core.freeipa.auth_backend.get_freeipa_client", autospec=True) as ipa:
                response = self._post_login("alice", cookies=cookies, password="right")

                self.assertEqual(response.status_code, 429)
                ipa.assert_not_called()

    def test_an_email_without_a_signed_device_cookie_costs_no_lookup(self) -> None:
        self._spend_client_budget()

        with patch("core.auth_throttle.FreeIPAUser.find_by_email", autospec=True) as find_by_email:
            for cookies in ({}, {device_cookie_name("alice"): "forged"}):
                self.assertEqual(self._post_login("alice@example.org", cookies=cookies).status_code, 429)

        find_by_email.assert_not_called()

    def test_refusals_do_not_tell_whether_an_email_is_registered(self) -> None:
        self._spend_client_budget()
        owners = {"registered@example.org": make_freeipa_user("alice")}

        for cookies in ({}, {device_cookie_name("bob"): _device_cookie("bob")}):
            with patch("core.auth_throttle.FreeIPAUser.find_by_email", side_effect=owners.get):
                responses = [
                    self._post_login(email, cookies=cookies)
                    for email in ("registered@example.org", "nobody@example.org")
                ]

            self.assertEqual([response.status_code for response in responses], [429, 429])
            self.assertEqual(*[response.context["form"].non_field_errors() for response in responses])

    def test_a_trusted_device_is_still_bound_by_the_account_and_device_budgets(self) -> None:
        self._spend_client_budget()
        limit = settings.AUTH_RATE_LIMIT_ACCOUNT_FAILURE_LIMIT

        with (
            override_settings(AUTH_RATE_LIMIT_LOGIN_LIMIT=100),
            _wrong_password() as freeipa_login,
        ):
            # The account budget fills first; the device's own then carries the owner until it is spent too.
            statuses = [
                self._post_login("alice", cookies=self._alices_browser()).status_code for _ in range(limit + 2)
            ]

        self.assertEqual(statuses, [200] * limit + [429, 429])
        self.assertEqual(freeipa_login.call_count, limit)

    def test_a_signed_in_user_can_still_reauthenticate(self) -> None:
        self._spend_client_budget()
        client = Client()
        login_as_freeipa(client, "alice", fingerprint=_CURRENT_PASSWORD_CHANGE)

        with patch(
            "core.views_settings._helpers.get_freeipa_client",
            autospec=True,
            side_effect=exceptions.InvalidSessionPassword("bad", 401),
        ) as reauth:
            response = client.post(
                reverse("api-settings-otp-add"),
                data={"add-description": "phone", "add-password": "guess"},
                REMOTE_ADDR=_ADDRESS,
            )

        # The password was checked, and the answer is about the password, not the address.
        self.assertEqual(response.status_code, 400, response.content)
        reauth.assert_called_once()


@override_settings(TRUSTED_PROXY_HOPS=0, AUTH_RATE_LIMIT_FREEIPA_CLIENT_LIMIT=3)
class SeparateFreeIPACostBudgetTests(TestCase):
    """Page views that cost FreeIPA lookups must not use up what login and account recovery need."""

    @override
    def setUp(self) -> None:
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)
        self.enterContext(patch_freeipa_users(make_freeipa_user("alice"), make_freeipa_user("bob")))

    def _login_status(self) -> int:
        with _wrong_password():
            return Client().post(
                reverse("login"), data={"username": "carol", "password": "guess"}, REMOTE_ADDR=_ADDRESS
            ).status_code

    def test_agreement_pages_do_not_spend_the_login_budget(self) -> None:
        with (
            patch("core.freeipa.agreement.FreeIPAFASAgreement.get_client", return_value=object()),
            patch(
                "core.freeipa.agreement.FreeIPAFASAgreement._rpc",
                autospec=True,
                side_effect=exceptions.NotFound("no such agreement", 404),
            ),
        ):
            statuses = [
                Client().get(reverse("agreement-detail", args=[f"made-up-{index}"]), REMOTE_ADDR=_ADDRESS).status_code
                for index in range(4)
            ]

        self.assertEqual(statuses, [404, 404, 404, 429])
        self.assertEqual(self._login_status(), 200)

    def test_group_pages_are_budgeted_per_user(self) -> None:
        def group_status(username: str, name: str) -> int:
            client = Client()
            login_as_freeipa(client, username)
            return client.get(reverse("api-group-detail-info", args=[name]), REMOTE_ADDR=_ADDRESS).status_code

        with patch(
            "core.freeipa.group.with_freeipa_service_client_retry", return_value={"count": 0, "result": []}
        ):
            alice = [group_status("alice", f"made-up-{index}") for index in range(4)]
            bob = group_status("bob", "another")

        self.assertEqual(alice, [404, 404, 404, 429])
        self.assertEqual(bob, 404)
        self.assertEqual(self._login_status(), 200)


@override_settings(TRUSTED_PROXY_HOPS=0, ELECTION_RATE_LIMIT_BALLOT_VERIFY_LIMIT=1)
class BallotVerifyThrottleKeyTests(TestCase):
    @override
    def setUp(self) -> None:
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)
        self.enterContext(patch_freeipa_users(make_freeipa_user("alice"), make_freeipa_user("bob")))

    def test_signed_in_users_are_counted_apart_from_others_on_their_address(self) -> None:
        def client_for(username: str) -> Client:
            client = Client()
            login_as_freeipa(client, username)
            return client

        def verify(client: Client) -> int:
            return client.post(
                reverse("api-ballot-verify"),
                {"receipt": "0" * 64},
                content_type="application/json",
                REMOTE_ADDR=_ADDRESS,
            ).status_code

        alice = client_for("alice")
        self.assertEqual([verify(alice), verify(alice)], [200, 429])
        self.assertEqual(verify(client_for("bob")), 200)
        self.assertEqual([verify(Client()), verify(Client())], [200, 429])
