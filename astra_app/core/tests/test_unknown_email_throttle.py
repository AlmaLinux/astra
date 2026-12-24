from collections.abc import Callable
from types import SimpleNamespace
from typing import override
from unittest.mock import patch

from django.conf import settings
from django.http import HttpResponse
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from python_freeipa import exceptions

from core.models import RateLimitCounter

_KNOWN_EMAIL = "alice@example.com"
_UNKNOWN_EMAIL = "nobody@example.invalid"
_NEW_PASSWORD = "N3w-Correct-Horse-Battery"


def _find_by_email(email: str, *, known: bool):
    return patch(
        "core.auth_throttle.FreeIPAUser.find_by_email",
        autospec=True,
        return_value=SimpleNamespace(username="alice") if known else None,
    )


def _login(ip: str, email: str) -> HttpResponse:
    return Client().post("/login/", data={"username": email, "password": "guess"}, REMOTE_ADDR=ip)


def _password_expired(ip: str, email: str) -> HttpResponse:
    return Client().post(
        reverse("api-password-expired"),
        data={
            "username": email,
            "current_password": "guess",
            "new_password": _NEW_PASSWORD,
            "confirm_new_password": _NEW_PASSWORD,
        },
        REMOTE_ADDR=ip,
    )


def _otp_sync(ip: str, email: str) -> HttpResponse:
    return Client().post(
        reverse("api-otp-sync"),
        data={"username": email, "password": "guess", "first_code": "111111", "second_code": "222222"},
        REMOTE_ADDR=ip,
    )


def _rejecting_freeipa():
    """FreeIPA refusing the password on every endpoint that sends one."""
    return (
        patch(
            "core.freeipa.auth_backend.get_freeipa_client",
            autospec=True,
            side_effect=exceptions.InvalidSessionPassword("bad", 401),
        ),
        patch(
            "core.views_auth.build_freeipa_client",
            autospec=True,
            **{"return_value.change_password.side_effect": exceptions.PWChangeInvalidPassword("bad", 400)},
        ),
        patch(
            "core.views_auth.try_freeipa_hosts",
            autospec=True,
            return_value=SimpleNamespace(ok=False, text="Token sync rejected"),
        ),
    )


def _outcome(response: HttpResponse) -> tuple[int, str]:
    """The status and the error text a client sees, whichever shape the endpoint answers in."""
    if "text/html" in response["Content-Type"]:
        return response.status_code, " ".join(response.context["form"].non_field_errors())
    return response.status_code, str(response.json()["errors"])


class _PasswordEndpointTestCase(TestCase):
    """The password-expired form reads FreeIPA's password policy before any password is checked."""

    @override
    def setUp(self) -> None:
        super().setUp()
        self.enterContext(patch("core.forms_security.password_min_length", autospec=True, return_value=None))


@override_settings(
    TRUSTED_PROXY_HOPS=0,
    AUTH_UNKNOWN_LOGIN_MIN_SECONDS=0,
    AUTH_RATE_LIMIT_LOGIN_LIMIT=5,
    AUTH_RATE_LIMIT_CLIENT_FAILURE_LIMIT=1000,
    AUTH_RATE_LIMIT_FREEIPA_CLIENT_LIMIT=1000,
)
class UnknownEmailIsChargedLikeAKnownOneTests(_PasswordEndpointTestCase):
    """Whether an address has an account must not show in when a client is throttled."""

    endpoints: tuple[tuple[str, Callable[[str, str], HttpResponse]], ...] = (
        ("login", _login),
        ("password-expired", _password_expired),
        ("otp-sync", _otp_sync),
    )

    def _attempts(self, send: Callable[[str, str], HttpResponse], email: str, ips: list[str], *, known: bool):
        login_patch, change_patch, sync_patch = _rejecting_freeipa()
        with login_patch, change_patch, sync_patch, _find_by_email(email, known=known):
            return [_outcome(send(ip, email)) for ip in ips]

    def test_six_tries_from_one_client_look_the_same_for_a_known_and_an_unknown_email(self) -> None:
        for name, send in self.endpoints:
            with self.subTest(name):
                ips = ["198.51.100.1"] * 6
                known = self._attempts(send, _KNOWN_EMAIL, ips, known=True)
                self.clear_budgets()
                unknown = self._attempts(send, _UNKNOWN_EMAIL, ips, known=False)

                self.assertEqual(known, unknown)
                refused = len(ips) - settings.AUTH_RATE_LIMIT_ACCOUNT_FAILURE_LIMIT
                self.assertEqual([status for status, _text in known].count(429), refused)
                self.clear_budgets()

    def test_five_tries_from_one_client_then_one_from_another_look_the_same(self) -> None:
        for name, send in self.endpoints:
            with self.subTest(name):
                ips = [f"198.51.100.{index}" for index in range(1, 6)] + ["203.0.113.9"]
                known = self._attempts(send, _KNOWN_EMAIL, ips, known=True)
                self.clear_budgets()
                unknown = self._attempts(send, _UNKNOWN_EMAIL, ips, known=False)

                self.assertEqual(known, unknown)
                self.clear_budgets()

    def clear_budgets(self) -> None:
        RateLimitCounter.objects.all().delete()


@override_settings(
    TRUSTED_PROXY_HOPS=0,
    AUTH_UNKNOWN_LOGIN_MIN_SECONDS=0,
    AUTH_RATE_LIMIT_LOGIN_LIMIT=100,
    AUTH_RATE_LIMIT_CLIENT_FAILURE_LIMIT=1000,
    AUTH_RATE_LIMIT_ACCOUNT_FAILURE_LIMIT=3,
)
class RefusedBeforeThePasswordCheckTests(TestCase):
    """FreeIPA answers a locked, disabled or expired-principal account before it looks at the password."""

    def test_those_outcomes_trip_the_account_budget_like_a_wrong_password(self) -> None:
        for error in (
            exceptions.UserLocked("locked", 401),
            exceptions.Denied("disabled", 401),
            exceptions.KrbPrincipalExpired("expired", 401),
        ):
            with self.subTest(error=type(error).__name__):
                RateLimitCounter.objects.all().delete()
                with patch("core.freeipa.auth_backend.get_freeipa_client", autospec=True, side_effect=error):
                    statuses = [_login(f"198.51.100.{index}", "alice").status_code for index in range(1, 6)]

                self.assertEqual(statuses, [200, 200, 200, 429, 429])


@override_settings(TRUSTED_PROXY_HOPS=0, AUTH_UNKNOWN_LOGIN_MIN_SECONDS=0.25)
class UnknownIdentifierPaddingTests(_PasswordEndpointTestCase):
    def test_every_endpoint_holds_an_unknown_identifier_for_the_minimum_time(self) -> None:
        for name, send in (("login", _login), ("password-expired", _password_expired), ("otp-sync", _otp_sync)):
            with self.subTest(name):
                # Entering the helper and leaving it are the two clock reads.
                with (
                    patch("core.auth_throttle.time", **{"monotonic.side_effect": [100.0, 100.05]}) as clock,
                    _find_by_email(_UNKNOWN_EMAIL, known=False),
                ):
                    send("198.51.100.77", _UNKNOWN_EMAIL)

                clock.sleep.assert_called_once()
                self.assertAlmostEqual(clock.sleep.call_args.args[0], 0.2)
