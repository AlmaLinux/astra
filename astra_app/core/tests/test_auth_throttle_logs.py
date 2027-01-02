"""Throttle messages say which account and which address they are about, and who is refused."""

from typing import override

from django.conf import settings
from django.core.management import call_command
from django.test import override_settings
from django.urls import reverse

from core.rate_limit import count_request
from core.tests.test_security_log import _IP, _NEW_PASSWORD, AccountLogTestCase
from core.tests.utils_test_data import patch_freeipa_groups
from core.tokens import (
    make_browser_approval_token,
    make_password_reset_token,
    make_registration_activation_token,
)


@override_settings(
    REGISTRATION_OPEN=True,
    AUTH_RATE_LIMIT_LOGIN_LIMIT=100,
    AUTH_RATE_LIMIT_CLIENT_FAILURE_LIMIT=4,
    AUTH_RATE_LIMIT_CLIENT_NETWORK_FAILURE_LIMIT=4,
    AUTH_RATE_LIMIT_ACCOUNT_FAILURE_LIMIT=3,
)
class AuthThrottleLogTests(AccountLogTestCase):
    @override
    def setUp(self) -> None:
        super().setUp()
        self.attributes |= {f"user{index}": {"uid": [f"user{index}"]} for index in range(5)}

    def _lines_of(self, message: str) -> list[str]:
        return [line for line in self.security_lines() if f": {message} " in line]

    def test_a_spent_account_budget_names_the_account_and_the_address_that_spent_it(self) -> None:
        for index in range(1, 4):
            self.log_in("Alice", ip=f"198.51.100.{index}")

        self.assertEqual(
            self._lines_of("Block started"),
            [
                "WARNING core.auth_throttle: Block started event=astra.security.auth.block_started block=account "
                "blocked=alice endpoint=login ip=198.51.100.3 username=alice"
            ],
        )

    def test_a_spent_network_budget_names_the_network_it_blocks(self) -> None:
        for index in range(1, 5):
            self.log_in(f"user{index}", ip=f"2001:db8:1:{index}::1")

        # The address alone would not tell that everyone in the /48 is refused.
        self.assertEqual(
            self._lines_of("Block started"),
            [
                "WARNING core.auth_throttle: Block started event=astra.security.auth.block_started block=client_network "
                "blocked=2001:db8:1::/48 endpoint=login ip=2001:db8:1:4::1 username=user4"
            ],
        )

    def test_a_refused_client_is_logged_with_the_name_it_typed(self) -> None:
        for index in range(4):
            self.log_in(f"user{index}")
        self.security_lines()
        self.log_in("Alice", status=429)

        self.assertEqual(
            self._lines_of("Rate limit denied"),
            [
                "WARNING core.auth_throttle: Rate limit denied event=astra.security.rate_limit.denied endpoint=login "
                f"limit=4 window=900 ip={_IP} username=alice"
            ],
        )

    def _spend(self, scope: str, *, key_parts: list[str], limit: int, window_seconds: int = 300) -> None:
        for _ in range(limit):
            count_request(scope=scope, key_parts=key_parts, window_seconds=window_seconds)

    @override_settings(AUTH_RATE_LIMIT_FREEIPA_CLIENT_LIMIT=1)
    def test_every_refused_freeipa_lookup_names_the_account_it_was_for(self) -> None:
        sign_in = {"username": "Alice", "password": "guess-Passw0rd"}
        activation = make_registration_activation_token({"u": "alice", "e": "alice@example.org"})
        requests = {
            "login": ("login", {}, sign_in),
            "password-expired": (
                "api-password-expired",
                {},
                {
                    "username": "Alice",
                    "current_password": "guess-Passw0rd",
                    "new_password": _NEW_PASSWORD,
                    "confirm_new_password": _NEW_PASSWORD,
                },
            ),
            "otp-sync": ("api-otp-sync", {}, {**sign_in, "first_code": "412341", "second_code": "523452"}),
            "password-reset": ("api-password-reset-request", {}, {"username_or_email": "Alice"}),
            "browser-approval": ("api-browser-approval-request", {}, {"username_or_email": "Alice"}),
            "register": ("api-register", {}, {"username": "Alice", "email": "alice@example.org"}),
            "register-confirm": ("api-register-confirm", {"username": "alice"}, {"username": "alice"}),
            "register-activate": ("api-register-activate", {"token": activation}, {}),
        }
        for endpoint, (route, query, data) in requests.items():
            with self.subTest(endpoint):
                self.start_over()
                self._spend("freeipa.anonymous", key_parts=[_IP], limit=1)
                self.post(route, data, query=query, status=429)
                self.assertEqual(
                    self._lines_of("Rate limit denied"),
                    [
                        "WARNING core.auth_throttle: Rate limit denied event=astra.security.rate_limit.denied "
                        f"endpoint={endpoint} limit=1 window=300 ip={_IP} username=alice"
                    ],
                )

    @override_settings(AUTH_RATE_LIMIT_FREEIPA_CLIENT_LIMIT=1)
    def test_a_signed_in_users_refused_lookup_names_them(self) -> None:
        self._spend("freeipa.user", key_parts=["alice"], limit=1)
        with patch_freeipa_groups():
            self.signed_in().get(reverse("api-group-detail-info", args=["packagers"]), REMOTE_ADDR=_IP)

        self.assertEqual(
            self._lines_of("Rate limit denied"),
            [
                "WARNING core.auth_throttle: Rate limit denied event=astra.security.rate_limit.denied "
                f"endpoint=group limit=1 window=300 ip={_IP} username=alice"
            ],
        )

    @override_settings(AUTH_RATE_LIMIT_PASSWORD_RESET_LIMIT=1)
    def test_a_refused_link_names_its_account_and_never_shows_the_link(self) -> None:
        account = {"u": "alice", "e": "alice@example.org", "lpc": "1"}
        for route, token in (
            ("api-password-reset-confirm", make_password_reset_token(account)),
            ("api-browser-approval-confirm", make_browser_approval_token(account)),
        ):
            with self.subTest(route):
                self.post(route, query={"token": token})
                # The base class looks for the token in every record.
                self.post(route, query={"token": token}, status=429)
                self.assertEqual(
                    self._lines_of("Rate limit denied"),
                    [
                        "WARNING core.auth_throttle: Rate limit denied event=astra.security.rate_limit.denied "
                        f"endpoint={route} limit=1 window=300 ip={_IP} username=alice"
                    ],
                )

    def test_a_client_out_of_password_resets_is_logged_with_the_links_account(self) -> None:
        limit = settings.AUTH_RATE_LIMIT_PASSWORD_RESET_LIMIT
        self._spend("auth.password_reset_confirm_client", key_parts=[_IP], limit=limit)
        token = make_password_reset_token({"u": "alice", "e": "alice@example.org", "lpc": "1"})
        self.post(
            "api-password-reset-confirm",
            {"password": _NEW_PASSWORD, "password_confirm": _NEW_PASSWORD, "otp": ""},
            query={"token": token},
            status=429,
        )

        self.assertEqual(
            self._lines_of("Rate limit denied"),
            [
                "WARNING core.auth_throttle: Rate limit denied event=astra.security.rate_limit.denied "
                f"endpoint=api-password-reset-confirm limit={limit} window=300 ip={_IP} username=alice"
            ],
        )

    def test_a_block_lifted_by_an_administrator_names_the_account(self) -> None:
        call_command("clear_login_block", "Alice")

        # A command has no client address.
        self.assertEqual(
            self._lines_of("Block cleared"),
            [
                "WARNING core.auth_throttle: Block cleared event=astra.security.auth.block_cleared block=account "
                "blocked=alice reason=admin ip=- username=alice"
            ],
        )
