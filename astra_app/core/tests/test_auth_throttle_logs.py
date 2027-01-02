"""Throttle messages say which account they are about, whichever route the request came by."""

from django.core.management import call_command
from django.test import override_settings

from core.rate_limit import count_request
from core.tests.test_security_log import _IP, _NEW_PASSWORD, AccountLogTestCase
from core.tokens import make_registration_activation_token


@override_settings(REGISTRATION_OPEN=True)
class AuthThrottleLogTests(AccountLogTestCase):
    def _lines_of(self, message: str) -> list[str]:
        return [line for line in self.security_lines() if f": {message} " in line]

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
                count_request(scope="freeipa.anonymous", key_parts=[_IP], window_seconds=300)
                self.post(route, data, query=query, status=429)
                group = "registration" if endpoint.startswith("register") else "auth"
                self.assertEqual(
                    self._lines_of("Rate limit denied"),
                    [
                        f"WARNING core.rate_limit: Rate limit denied event=astra.security.{group}.denied "
                        f"endpoint={endpoint} counter=freeipa_client count=2 limit=1 window=300 ip={_IP} username=alice"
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
