"""Throttle messages say which account and which address they are about.

The journal prints only the message, so both have to be in its text.
"""

from collections.abc import Callable
from types import SimpleNamespace
from typing import override
from unittest.mock import patch

from django.core.cache import cache
from django.core.management import call_command
from django.http import HttpResponse
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from python_freeipa import exceptions

from core.freeipa.user import FreeIPAUser
from core.tests.test_password_guess_budgets import _wrong_password
from core.tests.test_password_reset_flow import _post_confirm, _ResetBackend
from core.tests.utils_test_data import login_as_freeipa, patch_freeipa_users
from core.tokens import (
    make_browser_approval_token,
    make_password_reset_token,
    make_registration_activation_token,
)

_IP = "198.51.100.7"
_NEW_PASSWORD = "N3w-Correct-Horse-Battery"


@override_settings(
    TRUSTED_PROXY_HOPS=0,
    REGISTRATION_OPEN=True,
    AUTH_RATE_LIMIT_LOGIN_LIMIT=100,
    AUTH_RATE_LIMIT_CLIENT_FAILURE_LIMIT=4,
    AUTH_RATE_LIMIT_CLIENT_NETWORK_FAILURE_LIMIT=4,
    AUTH_RATE_LIMIT_ACCOUNT_FAILURE_LIMIT=3,
    AUTH_UNKNOWN_LOGIN_MIN_SECONDS=0,
)
class AuthThrottleLogTests(TestCase):
    @override
    def setUp(self) -> None:
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)

    def _login(self, username: str, *, ip: str = _IP) -> HttpResponse:
        return Client().post(reverse("login"), data={"username": username, "password": "guess"}, REMOTE_ADDR=ip)

    def _messages_of(self, event: str, records: list) -> list[str]:
        return [record.getMessage() for record in records if f"event={event} " in record.getMessage()]

    def test_a_spent_account_budget_names_the_account_and_the_address_that_spent_it(self) -> None:
        with _wrong_password(), self.assertLogs("core.auth_throttle", "WARNING") as logs:
            for index in range(1, 4):
                self._login("Alice", ip=f"198.51.100.{index}")

        self.assertEqual(
            self._messages_of("astra.security.auth.account_budget_exhausted", logs.records),
            [
                "Password-guess budget exhausted event=astra.security.auth.account_budget_exhausted "
                "blocked=alice ip=198.51.100.3 username=alice"
            ],
        )
        self.assertEqual((logs.records[0].client_ip, logs.records[0].username), ("198.51.100.3", "alice"))

    def test_a_spent_network_budget_names_the_network_it_blocks(self) -> None:
        with _wrong_password(), self.assertLogs("core.auth_throttle", "WARNING") as logs:
            for index in range(1, 5):
                self._login(f"user{index}", ip=f"2001:db8:1:{index}::1")

        # The address alone would not tell that everyone in the /48 is refused.
        self.assertEqual(
            self._messages_of("astra.security.auth.client_budget_exhausted", logs.records),
            [
                "Password-guess budget exhausted event=astra.security.auth.client_budget_exhausted "
                "blocked=2001:db8:1::/48 ip=2001:db8:1:4::1 username=user4"
            ],
        )

    def test_a_refused_client_is_logged_with_the_name_it_typed(self) -> None:
        with _wrong_password():
            for index in range(4):
                self._login(f"user{index}")
            with self.assertLogs("core.auth_throttle", "WARNING") as logs:
                self._login("Alice")

        self.assertEqual(
            [record.getMessage() for record in logs.records],
            [f"Rate limit denied event=astra.security.rate_limit.denied endpoint=login ip={_IP} username=alice"],
        )

    def test_a_name_without_an_account_is_logged_as_typed(self) -> None:
        with (
            patch("core.auth_throttle.FreeIPAUser.find_by_email", autospec=True, return_value=None),
            self.assertLogs("core.auth_throttle", "WARNING") as logs,
        ):
            for index in range(1, 5):
                self._login("Nobody@example.org", ip=f"198.51.100.{index}")

        self.assertEqual(
            [record.getMessage().partition(" ip=")[2] for record in logs.records],
            [
                "198.51.100.3 username=unknown:nobody@example.org",
                "198.51.100.4 username=unknown:nobody@example.org",
            ],
        )

    def _wrong_password_messages(self, post: Callable[[], HttpResponse]) -> list[str]:
        with self.assertLogs("core.auth_throttle", "INFO") as logs:
            response = post()
        self.assertEqual(response.status_code, 400)
        return [record.getMessage() for record in logs.records]

    def _wrong_password_line(self, endpoint: str) -> str:
        return (
            f"Wrong password counted event=astra.security.auth.wrong_password endpoint={endpoint} ip={_IP} username=alice"
        )

    def test_a_wrong_password_on_the_expired_password_page_is_logged(self) -> None:
        with (
            patch("core.views_auth.build_freeipa_client", autospec=True) as build_client,
            patch("core.forms_security.password_min_length", autospec=True, return_value=None),
        ):
            build_client.return_value.change_password.side_effect = exceptions.PWChangeInvalidPassword("bad", 400)
            messages = self._wrong_password_messages(
                lambda: Client().post(
                    reverse("api-password-expired"),
                    data={
                        "username": "Alice",
                        "current_password": "guess",
                        "new_password": _NEW_PASSWORD,
                        "confirm_new_password": _NEW_PASSWORD,
                    },
                    REMOTE_ADDR=_IP,
                )
            )

        self.assertEqual(messages, [self._wrong_password_line("api-password-expired")])

    @override_settings(FREEIPA_HOST="ipa.test")
    def test_a_wrong_password_on_the_otp_sync_page_is_logged(self) -> None:
        with patch("core.views_auth.requests.Session", autospec=True) as session_class:
            session_class.return_value.post.return_value = SimpleNamespace(ok=True, text="Token sync rejected")
            messages = self._wrong_password_messages(
                lambda: Client().post(
                    reverse("api-otp-sync"),
                    data={"username": "Alice", "password": "guess", "first_code": "123456", "second_code": "654321"},
                    REMOTE_ADDR=_IP,
                )
            )

        self.assertEqual(messages, [self._wrong_password_line("api-otp-sync")])

    def test_a_wrong_otp_in_a_password_reset_is_logged(self) -> None:
        backend = _ResetBackend("alice", has_otp=True)
        find_patch, svc_patch, pw_patch = backend.patches()
        with find_patch, svc_patch, pw_patch, patch("core.views_auth.send_account_security_notice"):
            messages = self._wrong_password_messages(
                lambda: _post_confirm(Client(), backend.token("alice"), otp="123456", ip=_IP)
            )

        self.assertEqual(messages, [self._wrong_password_line("api-password-reset-confirm")])

    def test_a_wrong_password_in_settings_is_logged(self) -> None:
        with (
            patch_freeipa_users(FreeIPAUser("alice", {"uid": ["alice"], "fasstatusnote": ["US"]})),
            patch("core.views_settings._helpers.get_freeipa_client", autospec=True) as sign_in,
        ):
            login_as_freeipa(self.client, "alice")
            sign_in.side_effect = exceptions.InvalidSessionPassword("bad", 401)
            messages = self._wrong_password_messages(
                lambda: self.client.post(
                    reverse("api-settings-otp-add"),
                    data={"add-description": "Phone", "add-password": "guess"},
                    REMOTE_ADDR=_IP,
                )
            )

        self.assertEqual(messages, [self._wrong_password_line("api-settings-otp-add")])

    def test_every_refused_freeipa_lookup_names_the_account_it_was_for(self) -> None:
        sign_in = {"username": "Alice", "password": "guess"}
        requests = {
            "login": (reverse("login"), sign_in),
            "password-expired": (
                reverse("api-password-expired"),
                {
                    "username": "Alice",
                    "current_password": "guess",
                    "new_password": _NEW_PASSWORD,
                    "confirm_new_password": _NEW_PASSWORD,
                },
            ),
            "otp-sync": (reverse("api-otp-sync"), {**sign_in, "first_code": "123456", "second_code": "654321"}),
            "password-reset": (reverse("api-password-reset-request"), {"username_or_email": "Alice"}),
            "register": (reverse("api-register"), {"username": "Alice", "email": "alice@example.org"}),
            "register-confirm": (f"{reverse('api-register-confirm')}?username=alice", {"username": "alice"}),
            "register-activate": (
                f"{reverse('api-register-activate')}?token="
                + make_registration_activation_token({"u": "alice", "e": "alice@example.org"}),
                {},
            ),
        }
        for endpoint, (url, data) in requests.items():
            with (
                self.subTest(endpoint),
                patch(
                    "core.auth_throttle.allow_request",
                    side_effect=lambda **kwargs: not kwargs["scope"].startswith("freeipa."),
                ),
                patch("core.forms_security.password_min_length", autospec=True, return_value=None),
                self.assertLogs("core.auth_throttle", "WARNING") as logs,
            ):
                response = Client().post(url, data=data, REMOTE_ADDR=_IP)

                self.assertEqual(response.status_code, 429)
                (record,) = logs.records
                self.assertTrue(record.getMessage().endswith(f" ip={_IP} username=alice"), record.getMessage())

    def test_a_signed_in_users_refused_lookup_names_them(self) -> None:
        with (
            patch_freeipa_users(FreeIPAUser("alice", {"uid": ["alice"], "fasstatusnote": ["US"]})),
            patch("core.views_groups.FreeIPAGroup.is_cached", autospec=True, return_value=False),
            patch("core.auth_throttle.allow_request", autospec=True, return_value=False),
            self.assertLogs("core.auth_throttle", "WARNING") as logs,
        ):
            login_as_freeipa(self.client, "alice")
            response = self.client.get(reverse("api-group-detail-info", args=["packagers"]), REMOTE_ADDR=_IP)

        self.assertEqual(response.status_code, 429)
        self.assertIn(f"endpoint=group ip={_IP} username=alice", logs.records[0].getMessage())

    def test_a_refused_link_names_its_account_and_never_shows_the_link(self) -> None:
        # Whoever reads a link's token in a log can use the link.
        links = {
            "password reset": ("api-password-reset-confirm", make_password_reset_token({"u": "alice"})),
            "browser approval": ("api-browser-approval-confirm", make_browser_approval_token({"u": "alice"})),
        }
        for label, (route, token) in links.items():
            with (
                self.subTest(label),
                patch("core.views_auth.allow_request", autospec=True, return_value=False),
                self.assertLogs("core.auth_throttle", "WARNING") as logs,
            ):
                response = Client().get(reverse(route), data={"token": token}, REMOTE_ADDR=_IP)

                self.assertEqual(response.status_code, 429)
                (record,) = logs.records
                self.assertTrue(record.getMessage().endswith(f" ip={_IP} username=alice"), record.getMessage())
                self.assertNotIn(token.lower(), str(vars(record)).lower())

    def test_a_client_out_of_password_resets_is_logged_with_the_links_account(self) -> None:
        backend = _ResetBackend("alice")
        find_patch, svc_patch, pw_patch = backend.patches()
        with (
            find_patch,
            svc_patch,
            pw_patch,
            patch(
                "core.views_auth.allow_request",
                side_effect=lambda **kwargs: kwargs["scope"] != "auth.password_reset_confirm_client",
            ),
            self.assertLogs("core.auth_throttle", "WARNING") as logs,
        ):
            response = _post_confirm(Client(), backend.token("alice"), ip=_IP)

        self.assertEqual(response.status_code, 429)
        self.assertTrue(logs.records[0].getMessage().endswith(f" ip={_IP} username=alice"))

    def test_a_typed_name_cannot_forge_a_log_line(self) -> None:
        typed = "alice\n[2027-01-01] ERROR core: forged" + "x" * 5000
        with (
            patch("core.views_auth.allow_request", autospec=True, return_value=False),
            self.assertLogs("core.auth_throttle", "WARNING") as logs,
        ):
            Client().post(reverse("api-password-reset-request"), data={"username_or_email": typed}, REMOTE_ADDR=_IP)

        message = logs.records[0].getMessage()
        self.assertIn(f"ip={_IP} username=", message)
        self.assertNotIn("\n", message)
        self.assertLess(len(message), 500)

    def test_a_failed_email_lookup_names_the_email_and_the_address(self) -> None:
        with (
            patch("core.auth_throttle.FreeIPAUser.find_by_email", autospec=True, side_effect=RuntimeError("down")),
            self.assertLogs("core.auth_throttle", "ERROR") as logs,
        ):
            self._login("Alice@example.org")

        self.assertEqual(
            logs.records[0].getMessage(), f"Login identifier email lookup failed ip={_IP} username=alice@example.org"
        )

    def test_a_block_lifted_by_an_administrator_names_the_account(self) -> None:
        with self.assertLogs("core.auth_throttle", "WARNING") as logs:
            call_command("clear_login_block", "Alice")

        # A command has no client address.
        self.assertEqual(
            logs.records[0].getMessage(),
            "Account login block cleared event=astra.security.auth.account_block_cleared "
            "reason=admin ip=- username=alice",
        )
