"""What the journal says about signing in, recovering an account, changing one and signing up.

Every test drives the real view and compares the whole lines that it prints. After each of them, nothing
secret that was sent may be in any log record, in the text or in the fields that Sentry gets.
"""

import logging
import re
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from types import SimpleNamespace
from typing import Any, override
from unittest.mock import MagicMock, Mock, patch
from urllib.parse import quote, unquote

import requests
from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.http import HttpResponse
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from python_freeipa import ClientMeta, exceptions

from core.auth_throttle import device_cookie_name
from core.freeipa.auth_backend import credential_fingerprint
from core.freeipa.user import FreeIPAUser
from core.models import IPAUser, RateLimitCounter, ThrottleBlock
from core.tests.test_registration_address_change import _ADDRESS, _NEW_ADDRESS, _RegistrationTestCase
from core.tests.utils_test_data import capture_journal, login_as_freeipa
from core.tokens import (
    make_browser_approval_token,
    make_password_reset_token,
    make_registration_activation_token,
    make_settings_email_validation_token,
)

_IP = "198.51.100.7"
_NEW_PASSWORD = "N3w-Correct-Horse-Battery"
_OTP = "918273"
# Names of posted fields and of query parameters whose value no log may hold.
_SECRET_FIELDS = re.compile(r"password|otp|_code$|^token$")


class SecurityJournalMixin:
    """Collects the security lines, and after each test looks for what was secret in every record and stored block."""

    @override
    def setUp(self) -> None:
        super().setUp()
        self._new_lines = capture_journal(self)
        self.secrets: set[str] = set()
        self.records: list[logging.LogRecord] = []
        original = logging.Logger.callHandlers

        def collect(logger: logging.Logger, record: logging.LogRecord) -> None:
            self.records.append(record)
            original(logger, record)

        # Where Sentry hooks in: most loggers don't reach the root.
        self.enterContext(patch.object(logging.Logger, "callHandlers", collect))
        self.addCleanup(self._assert_nothing_secret_was_logged)

    def _assert_nothing_secret_was_logged(self) -> None:
        kept = [str(row).lower() for row in ThrottleBlock.objects.values()]
        for record in self.records:
            # Django attaches the request, whose URL the Sentry settings redact.
            fields = {name: value for name, value in vars(record).items() if name != "request"}
            kept.append(f"{record.getMessage()} {fields}".lower())
        for text in kept:
            for secret in self.secrets:
                self.assertNotIn(secret.lower(), text)

    def security_lines(self) -> list[str]:
        """The security messages printed since the last call."""
        return [line for line in self._new_lines() if "event=astra.security." in line]

    def uncounted_lines(self) -> list[str]:
        """`security_lines` without the `name=3/30` fields, which `test_security_log_counts` compares for each route."""
        return [re.sub(r" \w+=\d+/\d+(?= )", "", line) for line in self.security_lines()]

    def post(
        self,
        route: str,
        data: dict[str, str] | None = None,
        *,
        query: dict[str, str] | None = None,
        client: Client | None = None,
        ip: str = _IP,
        status: int = 200,
    ) -> HttpResponse:
        """POST to a route, or GET it when there is no `data`."""
        sent = {**(data or {}), **(query or {})}
        self.secrets |= {value for name, value in sent.items() if value and _SECRET_FIELDS.search(name)}
        url = reverse(route) + ("?" + "&".join(f"{k}={quote(v)}" for k, v in query.items()) if query else "")
        client = client or Client()
        response = client.get(url, REMOTE_ADDR=ip) if data is None else client.post(url, data, REMOTE_ADDR=ip)
        self.secrets |= {cookie.value for cookie in response.cookies.values() if cookie.value}
        self.assertEqual(response.status_code, status, response.content[:500])
        return response


@override_settings(TRUSTED_PROXY_HOPS=0, AUTH_UNKNOWN_LOGIN_MIN_SECONDS=0, FREEIPA_HOST="ipa.test")
class AccountLogTestCase(SecurityJournalMixin, TestCase):
    """alice's password is "right-Passw0rd" and her address alice@example.org; `root` administers FreeIPA."""

    PASSWORD = "right-Passw0rd"

    @override
    def setUp(self) -> None:
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)
        self.attributes: dict[str, dict[str, list[str]]] = {
            "alice": {
                "uid": ["alice"],
                "mail": ["alice@example.org"],
                "krblastpwdchange": ["1"],
                "fasstatusnote": ["CH"],
            },
            "root": {"uid": ["root"], "mail": ["root@example.org"], "memberof_group": [settings.FREEIPA_ADMIN_GROUP]},
            "nomail": {"uid": ["nomail"]},
        }
        self.tokens: list[dict[str, list[str]]] = []
        # Raised by FreeIPA instead of answering a sign-in.
        self.sign_in_error: Exception | None = None
        # What `change_password` and `user_mod` do: an exception to raise, or None.
        self.change_password = Mock(return_value=None)
        self.user_mod = Mock(side_effect=self._user_mod)
        service = SimpleNamespace(current_host="ipa.test", user_mod=self.user_mod)
        self.mails: list[dict[str, Any]] = []
        for target, replacement in {
            "core.freeipa.user.FreeIPAUser.get": Mock(side_effect=self._user),
            "core.freeipa.user.FreeIPAUser.find_by_email": Mock(side_effect=self._find_by_email),
            "core.freeipa.user.FreeIPAUser.otp_tokens": Mock(side_effect=lambda _uid: self.tokens),
            "core.freeipa.user.FreeIPAUser.get_client": Mock(return_value=service),
            "core.freeipa.user.FreeIPAUser._fetch_full_user": Mock(side_effect=lambda _client, uid: self.attributes[uid]),
            "core.freeipa.auth_backend.get_freeipa_client": Mock(side_effect=self._sign_in),
            "core.views_settings._helpers.get_freeipa_client": Mock(side_effect=self._sign_in),
            "core.views_auth.build_freeipa_client": Mock(
                return_value=SimpleNamespace(change_password=self.change_password)
            ),
            "core.views_settings.password.build_freeipa_client": Mock(
                return_value=SimpleNamespace(change_password=self.change_password)
            ),
            "core.forms_security.password_min_length": Mock(return_value=None),
            "core.password_reset.queue_templated_email": Mock(side_effect=self._mail),
            "core.account_security.queue_templated_email": Mock(side_effect=self._mail),
            "core.views_settings.email_validation.queue_templated_email": Mock(side_effect=self._mail),
        }.items():
            self.enterContext(patch(target, replacement))

    def _user(self, username: str, **_kwargs: object) -> FreeIPAUser | None:
        attributes = self.attributes.get(username.lower())
        return None if attributes is None else FreeIPAUser(username.lower(), dict(attributes))

    def _find_by_email(self, address: str) -> FreeIPAUser | None:
        return next((self._user(uid) for uid, a in self.attributes.items() if a.get("mail") == [address.lower()]), None)

    def _sign_in(self, _username: str, password: str, **_kwargs: object) -> MagicMock:
        if self.sign_in_error is not None:
            raise self.sign_in_error
        if password != self.PASSWORD:
            raise exceptions.InvalidSessionPassword("bad", 401)
        return MagicMock()

    def _user_mod(self, username: str, **changes: object) -> dict[str, object]:
        if "o_userpassword" in changes:
            self._replace_password(username)
        return {}

    def _replace_password(self, username: str) -> None:
        self.attributes[username]["krblastpwdchange"] = [str(int(self.attributes[username]["krblastpwdchange"][0]) + 1)]

    def _mail(self, **kwargs: Any) -> None:
        self.mails.append(kwargs)
        self.secrets |= {
            unquote(value.partition("token=")[2])
            for value in kwargs["context"].values()
            if isinstance(value, str) and "token=" in value
        }

    def start_over(self) -> None:
        """Before another case of the same test: no counts or blocks left, and no lines."""
        RateLimitCounter.objects.all().delete()
        ThrottleBlock.objects.all().delete()
        cache.clear()
        self.uncounted_lines()

    def log_in(self, username: str, password: str = "guess-Passw0rd",*, status: int = 200, **kwargs: Any) -> HttpResponse:
        return self.post("login", {"username": username, "password": password}, status=status, **kwargs)

    def signed_in(self, username: str = "alice") -> Client:
        client = Client()
        login_as_freeipa(client, username, fingerprint=credential_fingerprint(self._user(username)))
        return client


class LoginLogTests(AccountLogTestCase):
    def test_a_login_says_how_many_wrong_passwords_came_before_it(self) -> None:
        for _ in range(2):
            self.log_in("alice", ip="203.0.113.9")
        self.uncounted_lines()

        self.log_in("Alice@example.org", self.PASSWORD, status=302)
        self.log_in("alice", self.PASSWORD, status=302)

        self.assertEqual(
            self.security_lines(),
            [
                "INFO core.views_auth: Login succeeded event=astra.security.auth.login_succeeded endpoint=login "
                f"account_day=2/30 freeipa_client=1/300 login=1/5 client_ip={_IP} username=alice typed=alice@example.org",
                # The first one cleared the daily count and this client's attempts.
                "INFO core.views_auth: Login succeeded event=astra.security.auth.login_succeeded endpoint=login "
                f"account_day=0/30 freeipa_client=2/300 login=1/5 client_ip={_IP} username=alice",
            ],
        )

    def test_every_refused_login_gives_its_reason(self) -> None:
        wrong = f"INFO core.auth_throttle: Wrong password counted event=astra.security.auth.wrong_password endpoint=login client_ip={_IP} username="
        failed = "core.views_auth: Login failed event=astra.security.auth.login_failed endpoint=login reason="
        backend = "core.backends: {} event=astra.security.auth.backend_error"
        cases: list[tuple[str, Exception | None, int, list[str]]] = [
            ("Alice", None, 200, [f"{wrong}alice", f"WARNING {failed}invalid_credentials client_ip={_IP} username=alice"]),
            (
                "alice",
                exceptions.UserLocked("locked", 401),
                200,
                [f"{wrong}alice", f"WARNING {failed}account_locked client_ip={_IP} username=alice"],
            ),
            (
                "alice",
                exceptions.Denied("disabled", 401),
                200,
                [f"{wrong}alice", f"WARNING {failed}account_disabled client_ip={_IP} username=alice"],
            ),
            (
                "alice@example.org",
                exceptions.PasswordExpired("old", 401),
                302,
                [f"INFO {failed}password_expired client_ip={_IP} username=alice typed=alice@example.org"],
            ),
            (
                "alice",
                requests.exceptions.ConnectionError("no route"),
                200,
                [
                    f"WARNING {backend.format('authenticate: FreeIPA unavailable')} client_ip={_IP} username=alice",
                    f"WARNING {failed}backend_auth_error client_ip={_IP} username=alice",
                ],
            ),
            (
                "alice",
                exceptions.BadRequest("odd name", 400),
                200,
                [
                    f"WARNING {backend.format('authenticate: bad request')} error=\"odd name\" client_ip={_IP} username=alice",
                    f"WARNING {failed}backend_auth_error client_ip={_IP} username=alice",
                ],
            ),
            (
                "alice",
                RuntimeError("boom"),
                200,
                [
                    f"ERROR {backend.format('FreeIPA authentication error')} client_ip={_IP} username=alice",
                    f"WARNING {failed}backend_auth_error client_ip={_IP} username=alice",
                ],
            ),
        ]
        for typed, error, status, expected in cases:
            with self.subTest(typed=typed, error=error):
                self.start_over()
                self.sign_in_error = error
                self.log_in(typed, status=status)
                self.assertEqual(self.uncounted_lines(), expected)

    def test_a_failed_lookup_is_logged_with_what_was_typed(self) -> None:
        with patch("core.freeipa.user.FreeIPAUser.find_by_email", side_effect=RuntimeError("down")):
            self.log_in("Alice@example.org")

        self.assertEqual(
            self.uncounted_lines()[0],
            "ERROR core.auth_throttle: Login identifier email lookup failed "
            f"event=astra.security.auth.identifier_lookup_failed client_ip={_IP} username=alice@example.org",
        )

        with patch("core.freeipa.user.FreeIPAUser.otp_tokens", side_effect=RuntimeError("down")):
            self.post("login", {"username": "alice@example.org", "password": self.PASSWORD, "otp": _OTP})

        self.assertEqual(
            self.uncounted_lines()[0],
            "WARNING core.forms_auth: Login: OTP token lookup failed event=astra.security.auth.otp_lookup_failed "
            f"client_ip={_IP} username=alice typed=alice@example.org",
        )


    def test_one_typed_address_has_one_username_in_every_line(self) -> None:
        for typed, who in (
            ("Alice@example.org", "username=alice typed=alice@example.org"),
            ("Nobody@example.org", "username=nobody@example.org"),
        ):
            with self.subTest(typed):
                self.start_over()
                for _ in range(settings.AUTH_RATE_LIMIT_ACCOUNT_FAILURE_LIMIT):
                    self.log_in(typed)
                self.log_in(typed, status=429)

                lines = self.uncounted_lines()
                for message in ("Login failed", "Wrong password counted", "Rate limit denied", "Block started"):
                    self.assertTrue([line for line in lines if f": {message} " in line], message)
                self.assertEqual({line.partition(f" client_ip={_IP} ")[2] for line in lines}, {who})
                # Only known for an address: nobody looks a plain name up before the password check.
                self.assertEqual({" resolved=no " in line for line in lines}, {typed.startswith("Nobody")})

    def test_what_is_typed_cannot_pass_for_another_field_or_line(self) -> None:
        # Searching for an address, as the runbook does, must not find a request it never sent.
        search = re.compile(r"client_ip=198\.51\.100\.1 ")
        for typed, logged in (
            ("x client_ip=198.51.100.1 username=bob", r"x\x20client_ip\x3d198.51.100.1\x20username\x3dbob"),
            ("x\n[2027-01-01] ERROR core: client_ip=198.51.100.1 y", r"x\n[2027-01-01]\x20error\x20core:\x20client_ip\x3d198.51.100.1\x20y"),
            ("x\u2028client_ip=198.51.100.1\u00a0y", r"x\u2028client_ip\x3d198.51.100.1\x20y"),
        ):
            with self.subTest(typed):
                self.log_in(typed)

                lines = self._new_lines()
                self.assertEqual([line for line in lines if search.search(line)], [])
                self.assertEqual(
                    [line.partition(f" client_ip={_IP} ")[2] for line in lines if "event=" in line], [f"username={logged}"] * 2
                )
                # Nothing else either: no line of its own, in whatever form.
                self.assertEqual(len(lines), 2)

    def test_a_very_long_name_does_not_flood_the_journal(self) -> None:
        self.log_in("x" * 5000)

        self.assertLess(max(map(len, self.uncounted_lines())), 500)

    def test_python_freeipa_reports_no_accepted_password(self) -> None:
        # The library's own line, for which it needs a real client and only the network faked.
        answer = Mock(status_code=200, ok=True, headers={})
        with patch("requests.Session.post", return_value=answer):
            ClientMeta("ipa.test").login("alice", self.PASSWORD)

        self.assertEqual(self._new_lines(), [])


class AccountLinkLogTests(AccountLogTestCase):
    """Reset and approval links: asked for, refused and used."""

    ENDPOINTS = (
        ("api-password-reset-request", "Password reset requested", "password_reset", "password-reset"),
        ("api-browser-approval-request", "Browser approval requested", "browser_approval", "browser-approval"),
    )

    def _request_lines(self, route: str, typed: str) -> list[str]:
        self.uncounted_lines()
        response = self.post(route, {"username_or_email": typed})
        # The visitor learns nothing of the outcome.
        self.assertEqual(response.json(), {"ok": True})
        return self.uncounted_lines()

    def test_a_request_says_for_whom_and_what_came_of_it(self) -> None:
        for route, message, group, endpoint in self.ENDPOINTS:
            requested = (
                f"INFO core.views_auth: {message} event=astra.security.auth.{group}.requested endpoint={endpoint} outcome="
            )
            alice = f"client_ip={_IP} username=alice typed=alice@example.org"
            cases = [
                ("Alice@example.org", [f"{requested}mailed {alice}"]),
                ("Alice@example.org", [f"{requested}mailed {alice}"]),
                ("Alice@example.org", [f"{requested}cooldown {alice}"]),
                ("nobody@example.org", [f"{requested}no_account resolved=no client_ip={_IP} username=nobody@example.org"]),
                ("nobody", [f"{requested}no_account resolved=no client_ip={_IP} username=nobody"]),
                ("Root@example.org", [f"{requested}ineligible client_ip={_IP} username=root typed=root@example.org"]),
                ("nomail", [f"{requested}ineligible client_ip={_IP} username=nomail"]),
            ]
            for typed, expected in cases:
                with self.subTest(route=route, typed=typed, expected=expected):
                    # The throttle's own lines are `test_security_log_counts`' to check.
                    self.assertEqual(self._request_lines(route, typed)[-1:], expected)

    def test_a_mail_that_cannot_be_queued_is_an_outcome(self) -> None:
        for route, message, group, endpoint in self.ENDPOINTS:
            with self.subTest(route), patch("core.password_reset.queue_templated_email", side_effect=RuntimeError("full")):
                self.assertEqual(
                    self._request_lines(route, "alice"),
                    [
                        "ERROR core.views_auth: Account link email send failed "
                        f"event=astra.security.auth.{group}.email_send_failed endpoint={endpoint} client_ip={_IP} username=alice",
                        f"INFO core.views_auth: {message} event=astra.security.auth.{group}.requested "
                        f"endpoint={endpoint} outcome=mail_failed client_ip={_IP} username=alice",
                    ],
                )

    def test_a_failed_lookup_is_an_outcome(self) -> None:
        with patch("core.freeipa.user.FreeIPAUser.find_by_email", side_effect=RuntimeError("down")):
            self.assertEqual(
                self._request_lines("api-password-reset-request", "Alice@example.org"),
                [
                    "ERROR core.password_reset: Password reset lookup by email failed "
                    f"event=astra.security.auth.password_reset.lookup_failed client_ip={_IP} username=alice@example.org",
                    "INFO core.views_auth: Password reset requested event=astra.security.auth.password_reset.requested "
                    f"endpoint=password-reset outcome=lookup_failed client_ip={_IP} username=alice@example.org",
                ],
            )

    def test_an_address_of_an_account_that_is_gone_is_logged_with_both_names(self) -> None:
        gone = FreeIPAUser("gone", {"uid": ["gone"], "mail": ["gone@example.org"]})
        with patch("core.freeipa.user.FreeIPAUser.find_by_email", return_value=gone):
            lines = self._request_lines("api-password-reset-request", "Gone@example.org")

        self.assertEqual(
            lines[0],
            "WARNING core.password_reset: Password reset lookup canonicalization failed "
            "event=astra.security.auth.password_reset.lookup_failed reason=canonical_user_missing "
            f"client_ip={_IP} username=gone typed=gone@example.org",
        )

    def test_a_refused_approval_link_gives_its_reason_and_a_used_one_its_account(self) -> None:
        link = {"u": "alice", "e": "alice@example.org", "lpc": "1"}
        refused = (
            "WARNING core.views_auth: Browser approval refused event=astra.security.auth.browser_approval.refused reason="
        )
        cases = [
            ("no-such-link", 400, [f"{refused}bad_link client_ip={_IP} username=-"]),
            (
                make_browser_approval_token({**link, "u": "gone"}),
                400,
                [f"{refused}no_account resolved=no client_ip={_IP} username=gone"],
            ),
            (
                make_browser_approval_token({**link, "u": "root"}),
                400,
                [f"{refused}ineligible client_ip={_IP} username=root"],
            ),
            (
                make_browser_approval_token({**link, "e": "old@example.org"}),
                400,
                [f"{refused}email_changed client_ip={_IP} username=alice"],
            ),
            (
                make_browser_approval_token({**link, "lpc": "0"}),
                400,
                [f"{refused}password_changed client_ip={_IP} username=alice"],
            ),
            (
                make_browser_approval_token(link),
                200,
                [
                    f"INFO core.views_auth: Browser approved event=astra.security.auth.browser_approval.approved client_ip={_IP} username=alice",
                    "INFO core.account_security: Account security change event=astra.security.auth.account_changed "
                    f'change="A browser was approved to sign in to your account." client_ip={_IP} username=alice',
                ],
            ),
        ]
        for token, status, expected in cases:
            with self.subTest(expected=expected):
                self.start_over()
                self.post("api-browser-approval-confirm", {}, query={"token": token}, status=status)
                self.assertEqual(self.uncounted_lines(), expected)

        # Mail scanners open links; that approves nothing.
        self.post("api-browser-approval-confirm", query={"token": make_browser_approval_token(link)})
        self.assertEqual(self.uncounted_lines(), [])

    def _link(self, **changes: object) -> str:
        return make_password_reset_token({"u": "alice", "e": "alice@example.org", "lpc": "1", **changes})

    def test_every_refused_reset_link_gives_its_reason(self) -> None:
        rejected = (
            "WARNING core.views_auth: Password reset confirm rejected event=astra.security.auth.password_reset.rejected reason="
        )
        cases: list[tuple[str, list[str]]] = [
            ("", [f"{rejected}missing_token client_ip={_IP} username=-"]),
            ("no-such-link", [f"{rejected}bad_link client_ip={_IP} username=-"]),
            (self._link(iat=1), [f"{rejected}expired client_ip={_IP} username=-"]),
            (
                self._link(n=settings.PASSWORD_RESET_MAX_ATTEMPTS),
                [f"{rejected}attempt_limit token_email=alice@example.org client_ip={_IP} username=alice"],
            ),
            (self._link(u=""), [f"{rejected}missing_username token_email=alice@example.org client_ip={_IP} username=-"]),
            (
                self._link(u="gone"),
                [f"{rejected}no_account token_email=alice@example.org resolved=no client_ip={_IP} username=gone"],
            ),
            (self._link(u="root"), [f"{rejected}ineligible token_email=alice@example.org client_ip={_IP} username=root"]),
            (
                self._link(e="old@example.org"),
                [
                    f"{rejected}email_changed token_email=old@example.org user_email=alice@example.org "
                    f"client_ip={_IP} username=alice"
                ],
            ),
            (
                self._link(lpc="0"),
                [
                    f"{rejected}password_changed token_email=alice@example.org user_email=alice@example.org "
                    f"token_lpc=0 user_lpc=1 client_ip={_IP} username=alice"
                ],
            ),
        ]
        for token, expected in cases:
            with self.subTest(expected=expected):
                self.start_over()
                self.post("api-password-reset-confirm", query={"token": token} if token else None, status=400)
                self.assertEqual(self.uncounted_lines(), expected)

    def _reset(self, token: str, *, otp: str = "", status: int = 200) -> list[str]:
        data = {"password": _NEW_PASSWORD, "password_confirm": _NEW_PASSWORD, "otp": otp}
        self.post("api-password-reset-confirm", data, query={"token": token}, status=status)
        return self.uncounted_lines()

    _ACCEPTED = (
        "INFO core.views_auth: Password reset link accepted event=astra.security.auth.password_reset.accepted "
        f"method=POST token_email=alice@example.org client_ip={_IP} username=alice"
    )
    _REPLACED = [
        "WARNING core.views_auth: Password replaced by a failed reset "
        f"event=astra.security.auth.password_reset.password_replaced client_ip={_IP} username=alice",
        "INFO core.account_security: Account security change event=astra.security.auth.account_changed "
        'change="A password reset link for your account was used unsuccessfully, and your password was replaced '
        "with a temporary one. If this was not you, request a new password reset link.\" "
        f"client_ip={_IP} username=alice",
    ]

    def test_a_reset_is_logged_from_the_link_to_the_new_password(self) -> None:
        token = self._link()
        self.post("api-password-reset-confirm", query={"token": token})
        self.assertEqual(self.uncounted_lines(), [self._ACCEPTED.replace("method=POST", "method=GET")])

        lines = self._reset(token)

        self.assertEqual(
            lines[:2],
            [
                self._ACCEPTED,
                "INFO core.views_auth: Password reset completed event=astra.security.auth.password_reset.completed "
                f"email=alice@example.org client_ip={_IP} username=alice",
            ],
        )

    def test_a_link_used_twice_at_once_is_refused_the_second_time(self) -> None:
        token = self._link()

        def use_it_again(*_args: object, **_kwargs: object) -> None:
            self.change_password.side_effect = None
            self.uncounted_lines()
            self.second = self._reset(token, status=400)

        # Before the new password date voids the link.
        self.user_mod.side_effect = use_it_again
        self._reset(token)

        self.assertEqual(
            self.second,
            [
                self._ACCEPTED,
                "WARNING core.views_auth: Password reset confirm rejected "
                "event=astra.security.auth.password_reset.rejected reason=already_used "
                f"token_email=alice@example.org client_ip={_IP} username=alice",
            ],
        )

    def test_a_failed_reset_says_why_and_that_it_replaced_the_password(self) -> None:
        failed = "ERROR core.views_auth: {} endpoint=password-reset-confirm" + f" client_ip={_IP} username=alice"
        cases: list[tuple[Exception, list[str]]] = [
            (exceptions.PWChangePolicyError("too short", 400), []),
            (
                exceptions.PWChangeInvalidPassword("bad otp", 400),
                [
                    "INFO core.auth_throttle: Wrong password counted event=astra.security.auth.wrong_password "
                    f"endpoint=api-password-reset-confirm client_ip={_IP} username=alice"
                ],
            ),
            (
                exceptions.FreeIPAError("odd", 1),
                [failed.format("Password reset failed event=astra.security.auth.password_reset.freeipa_error")],
            ),
            (
                RuntimeError("boom"),
                [
                    failed.format(
                        "Password reset failed (unexpected) event=astra.security.auth.password_reset.unexpected_error"
                    )
                ],
            ),
        ]
        self.tokens = [{"ipatokenuniqueid": ["phone"]}]
        for error, expected in cases:
            with self.subTest(error=error):
                self.start_over()
                self.attributes["alice"]["krblastpwdchange"] = ["1"]
                self.change_password.side_effect = error
                self.assertEqual(
                    self._reset(self._link(), otp=_OTP, status=400), [self._ACCEPTED, *expected, *self._REPLACED]
                )

    def test_a_reset_that_worked_reports_what_failed_after_it(self) -> None:
        failed = "ERROR core.views_auth: {} endpoint=password-reset-confirm" + f" client_ip={_IP} username=alice"
        with patch("core.views_auth.send_password_reset_success_email", side_effect=RuntimeError("full")):
            self.assertIn(
                failed.format(
                    "Password reset success email send failed "
                    "event=astra.security.auth.password_reset.success_email_send_failed"
                ),
                self._reset(self._link()),
            )


class SignedOutFormLogTests(AccountLogTestCase):
    """The expired-password and OTP-sync pages, which take a password like the login."""

    def _wrong(self, endpoint: str) -> str:
        return (
            "INFO core.auth_throttle: Wrong password counted event=astra.security.auth.wrong_password "
            f"endpoint={endpoint} client_ip={_IP} username=alice typed=alice@example.org"
        )

    def test_changing_an_expired_password(self) -> None:
        who = f"client_ip={_IP} username=alice typed=alice@example.org"
        failed = "core.views_auth: Expired password change failed event=astra.security.auth.password_expired.{} endpoint=password-expired reason="
        plain = failed.format("failed")
        cases: list[tuple[Exception | None, int, list[str]]] = [
            (
                None,
                200,
                [
                    "INFO core.views_auth: Expired password changed event=astra.security.auth.password_expired.changed "
                    f"endpoint=password-expired {who}",
                    "INFO core.account_security: Account security change event=astra.security.auth.account_changed "
                    f'change="Your password was changed." {who}',
                ],
            ),
            (exceptions.PWChangePolicyError("too short", 4), 400, [f'INFO {plain}policy error="too short" {who}']),
            (
                exceptions.PWChangeInvalidPassword("no", 4),
                400,
                [self._wrong("api-password-expired"), f'INFO {plain}invalid_credentials error="no" {who}'],
            ),
            (exceptions.PasswordExpired("old", 4), 400, [f'INFO {plain}password_expired error="old" {who}']),
            (exceptions.Unauthorized("no", 4), 400, [f'INFO {plain}unauthorized error="no" {who}']),
            (
                requests.exceptions.ConnectionError("no route"),
                400,
                [f'WARNING {plain}freeipa_unavailable error="no route" {who}'],
            ),
            (
                exceptions.FreeIPAError("odd", 4),
                400,
                [f'WARNING {failed.format("freeipa_error")}freeipa_error error="odd" {who}'],
            ),
            (RuntimeError("boom"), 400, [f"ERROR {failed.format('unexpected_error')}unexpected_error {who}"]),
        ]
        for error, status, expected in cases:
            with self.subTest(error=error):
                self.start_over()
                self.change_password.side_effect = error
                self._change_expired_password("Alice@example.org", status=status)
                self.assertEqual(self.uncounted_lines(), expected)

        self.start_over()
        self._change_expired_password("nobody@example.org", status=400)
        self.assertEqual(
            self.uncounted_lines()[-1],
            f"INFO {plain}invalid_credentials resolved=no client_ip={_IP} username=nobody@example.org",
        )

    def _change_expired_password(self, username: str, *, status: int) -> None:
        self.post(
            "api-password-expired",
            {
                "username": username,
                "current_password": "old-Passw0rd",
                "new_password": _NEW_PASSWORD,
                "confirm_new_password": _NEW_PASSWORD,
            },
            status=status,
        )

    def test_syncing_an_otp_token(self) -> None:
        who = f"client_ip={_IP} username=alice typed=alice@example.org"
        failed = "core.views_auth: OTP sync failed event=astra.security.auth.otp_sync.{} endpoint=otp-sync reason="
        plain = failed.format("failed")
        cases: list[tuple[object, int, list[str]]] = [
            (
                SimpleNamespace(ok=True, text="Token sync succeeded"),
                200,
                [
                    "INFO core.views_auth: OTP token synced event=astra.security.auth.otp_sync.synced "
                    f"endpoint=otp-sync {who}"
                ],
            ),
            (
                SimpleNamespace(ok=True, text="Token sync rejected"),
                400,
                [self._wrong("api-otp-sync"), f"INFO {plain}invalid_credentials {who}"],
            ),
            (
                requests.exceptions.ConnectionError("no route"),
                400,
                [f'WARNING {plain}freeipa_unavailable error="no route" {who}'],
            ),
            (
                requests.exceptions.TooManyRedirects("loop"),
                400,
                [f'WARNING {plain}request_failed error="loop" {who}'],
            ),
            (RuntimeError("boom"), 400, [f"ERROR {failed.format('unexpected_error')}unexpected_error {who}"]),
        ]
        for answer, status, expected in cases:
            with self.subTest(answer=answer), patch("core.views_auth.requests.Session") as session:
                self.start_over()
                session.return_value.post.side_effect = [answer] * 3
                self.post(
                    "api-otp-sync",
                    {
                        "username": "Alice@example.org",
                        "password": self.PASSWORD,
                        "first_code": "412341",
                        "second_code": "523452",
                    },
                    status=status,
                )
                self.assertEqual(self.uncounted_lines(), expected)


class SettingsLogTests(AccountLogTestCase):
    def test_a_password_check_in_settings(self) -> None:
        check = "core.views_settings._helpers: Reauthentication {} endpoint=api-settings-otp-add"
        who = f"client_ip={_IP} username=alice"
        wrong = f"INFO core.auth_throttle: Wrong password counted event=astra.security.auth.wrong_password endpoint=api-settings-otp-add {who}"
        cases: list[tuple[str, Exception | None, int, list[str]]] = [
            (
                self.PASSWORD,
                None,
                200,
                [f"INFO {check.format('succeeded event=astra.security.auth.reauthentication.succeeded')} {who}"],
            ),
            (
                "wrong-Passw0rd",
                None,
                400,
                [
                    wrong,
                    f"INFO {check.format('rejected event=astra.security.auth.reauthentication.rejected')} "
                    f'error="bad" {who}',
                ],
            ),
            (
                self.PASSWORD,
                RuntimeError("boom"),
                503,
                [f"ERROR {check.format('failed event=astra.security.auth.reauthentication.failed')} {who}"],
            ),
        ]
        for password, error, status, expected in cases:
            with self.subTest(status=status):
                self.start_over()
                self.sign_in_error = error
                self.post(
                    "api-settings-otp-add",
                    {"add-description": "Phone", "add-password": password},
                    client=self.signed_in(),
                    status=status,
                )
                self.assertEqual(self.uncounted_lines(), expected)

    def test_changing_the_password(self) -> None:
        who = f"client_ip={_IP} username=alice"
        failed = (
            "core.views_settings.password: Password change failed event=astra.security.auth.password_change.failed reason="
        )
        wrong = f"INFO core.auth_throttle: Wrong password counted event=astra.security.auth.wrong_password endpoint=api-settings-password {who}"
        cases: list[tuple[Exception | None, int, list[str]]] = [
            (
                None,
                200,
                [
                    f"INFO core.views_settings.password: Password changed event=astra.security.auth.password_change.changed {who}",
                    "INFO core.account_security: Account security change event=astra.security.auth.account_changed "
                    f'change="Your password was changed." {who}',
                ],
            ),
            (exceptions.PWChangePolicyError("short", 4), 400, [f'INFO {failed}policy error="short" {who}']),
            (
                exceptions.PWChangeInvalidPassword("no", 4),
                400,
                [wrong, f'INFO {failed}invalid_credentials error="no" {who}'],
            ),
            (exceptions.Unauthorized("no", 4), 400, [wrong, f'INFO {failed}unauthorized error="no" {who}']),
            (
                requests.exceptions.ConnectionError("no route"),
                503,
                [f'WARNING {failed}freeipa_unavailable error="no route" {who}'],
            ),
            (exceptions.FreeIPAError("odd", 4), 502, [f'WARNING {failed}freeipa_error error="odd" {who}']),
            (RuntimeError("boom"), 500, [f"ERROR {failed}unexpected_error {who}"]),
        ]
        for error, status, expected in cases:
            with self.subTest(error=error):
                self.start_over()
                self.change_password.side_effect = error
                self.post(
                    "api-settings-password",
                    {
                        "current_password": self.PASSWORD,
                        "new_password": _NEW_PASSWORD,
                        "confirm_new_password": _NEW_PASSWORD,
                    },
                    client=self.signed_in(),
                    status=status,
                )
                self.assertEqual(self.uncounted_lines(), expected)

    def test_a_new_address_is_logged_when_asked_for_and_when_validated(self) -> None:
        who = f"client_ip={_IP} username=alice"
        self.attributes["alice"]["fasRHBZEmail"] = ["bugs@example.org"]
        self.post(
            "api-settings-emails",
            {"mail": "New@example.org", "fasRHBZEmail": "new-bugs@example.org"},
            client=self.signed_in(),
        )

        requested = (
            "INFO core.views_settings.profile: Email validation requested "
            "event=astra.security.auth.email_validation.requested attr="
        )
        self.assertEqual(
            self.uncounted_lines(),
            [f"{requested}mail new=new@example.org {who}", f"{requested}fasRHBZEmail new=new-bugs@example.org {who}"],
        )

        for attr, old, new, change in (
            (
                "mail",
                "alice@example.org",
                "new@example.org",
                "The primary email address of your account was changed from alice@example.org to new@example.org.",
            ),
            (
                "fasRHBZEmail",
                "bugs@example.org",
                "new-bugs@example.org",
                "The Red Hat Bugzilla email address of your account was changed to new-bugs@example.org.",
            ),
        ):
            with self.subTest(attr):
                link = {"token": make_settings_email_validation_token({"u": "alice", "a": attr, "v": new})}
                # Opening the page applies nothing.
                self.post("api-settings-email-validate-detail", query=link, client=self.signed_in())
                self.assertEqual(self.uncounted_lines(), [])

                self.post("api-settings-email-validate", link, client=self.signed_in())
                self.assertEqual(
                    self.uncounted_lines(),
                    [
                        "INFO core.views_settings.email_validation: Email address validated "
                        f"event=astra.security.auth.email_validation.validated attr={attr} old={old} new={new} {who}",
                        "INFO core.account_security: Account security change event=astra.security.auth.account_changed "
                        f'change="{change}" {who}',
                    ],
                )

                self.post("api-settings-email-validate", link, client=self.signed_in(), status=400)
                self.assertEqual(
                    self.uncounted_lines(),
                    [
                        "WARNING core.views_settings.email_validation: Email validation rejected "
                        f"event=astra.security.auth.email_validation.rejected reason=already_used attr={attr} new={new} {who}"
                    ],
                )

    def _validate(self, token: str, *, status: int) -> list[str]:
        self.post("api-settings-email-validate", {"token": token}, client=self.signed_in(), status=status)
        return self.uncounted_lines()

    def test_a_validation_that_changes_nothing_is_never_called_validated(self) -> None:
        who = f"client_ip={_IP} username=alice"
        link = {"u": "alice", "a": "mail", "v": "new@example.org"}
        message = "core.views_settings.email_validation: Email validation {0} event=astra.security.auth.email_validation.{0} reason="
        rejected = f"WARNING {message.format('rejected')}"
        failed = message.format("failed")
        no_error = nullcontext()
        expired = override_settings(EMAIL_VALIDATION_TOKEN_TTL_SECONDS=-1)

        @contextmanager
        def freeipa_answers(error: Exception) -> Iterator[None]:
            self.user_mod.side_effect = error
            yield
            self.user_mod.side_effect = self._user_mod

        cases: list[tuple[str, AbstractContextManager[object], int, str]] = [
            ("", no_error, 400, f"{rejected}missing_token {who}"),
            ("no-such-link", no_error, 400, f"{rejected}bad_link {who}"),
            (make_settings_email_validation_token(link), expired, 400, f"{rejected}expired {who}"),
            (
                make_settings_email_validation_token({**link, "u": "root"}),
                no_error,
                403,
                f"{rejected}other_account attr=mail new=new@example.org link_username=root {who}",
            ),
            (
                make_settings_email_validation_token({**link, "v": "a@example.org"}),
                freeipa_answers(requests.exceptions.ConnectionError("no route")),
                503,
                f'WARNING {failed}freeipa_unavailable attr=mail new=a@example.org error="no route" {who}',
            ),
            (
                make_settings_email_validation_token({**link, "v": "b@example.org"}),
                freeipa_answers(RuntimeError("boom")),
                500,
                f"ERROR {failed}unexpected_error attr=mail new=b@example.org {who}",
            ),
        ]
        for token, condition, status, expected in cases:
            with self.subTest(expected=expected), condition:
                self.assertEqual(self._validate(token, status=status), [expected])

    def test_an_address_freeipa_does_not_let_us_write_is_not_called_validated_or_changed(self) -> None:
        link = make_settings_email_validation_token({"u": "alice", "a": "fasRHBZEmail", "v": "new@example.org"})
        with patch("core.views_settings.email_validation._update_user_attrs", return_value=(["fasRHBZEmail"], False)):
            # On a 200 the page says "validated".
            lines = self._validate(link, status=400)

        self.assertEqual(
            lines,
            [
                "WARNING core.views_settings.email_validation: Email validation failed "
                "event=astra.security.auth.email_validation.failed reason=not_allowed attr=fasRHBZEmail "
                f"new=new@example.org client_ip={_IP} username=alice"
            ],
        )
        self.assertEqual(self.mails, [])

    def test_an_address_that_forges_a_field_is_escaped(self) -> None:
        # A quoted local part may hold spaces.
        forged = '"x client_ip=198.51.100.1 y"@example.org'
        link = make_settings_email_validation_token({"u": "alice", "a": "mail", "v": forged})

        lines = self._validate(link, status=200)

        self.assertEqual([line for line in lines if re.search(r"(?<!\S)client_ip=198\.51\.100\.1\b", line)], [])
        self.assertIn(r'new="x\x20client_ip\x3d198.51.100.1\x20y"@example.org ', lines[0])
        # A sentence keeps its spaces, and ends where its quotes do.
        self.assertIn(r"\x22x client_ip\x3d198.51.100.1 y\x22@example.org.", lines[1])

    def test_a_change_is_logged_again_when_its_notice_is_held_back(self) -> None:
        for _ in range(2):
            self.post(
                "api-settings-password",
                {
                    "current_password": self.PASSWORD,
                    "new_password": _NEW_PASSWORD,
                    "confirm_new_password": _NEW_PASSWORD,
                },
                client=self.signed_in(),
            )

        self.assertEqual(len([line for line in self.uncounted_lines() if "account_changed" in line]), 2)
        self.assertEqual(len(self.mails), 1)


class RegistrationLogTests(SecurityJournalMixin, _RegistrationTestCase):
    NAME = "maxi-hohenstein"

    @override
    def setUp(self) -> None:
        super().setUp()
        self.enterContext(override_settings(TRUSTED_PROXY_HOPS=0))
        self.own_sign_in = self.enterContext(patch("core.views_registration.build_freeipa_client"))
        self.client = Client(REMOTE_ADDR=_IP)

    def _line(self, level: str, message: str, event: str, fields: str = "", *, username: str = NAME) -> str:
        fields = f"{fields} " if fields else ""
        return (
            f"{level} core.views_registration: {message} event=astra.security.registration.{event} "
            f"{fields}client_ip={_IP} username={username}"
        )

    def _open(self, token: str, *, post: bool = False) -> HttpResponse:
        self.secrets.add(token)
        return self._activate(token, self.client, post=post)

    def test_a_signup_from_the_form_to_the_account(self) -> None:
        self._register(self.client)
        self._resend(self.client)
        self._change(self.client)
        self._change(self.client)
        token = self._last_token()
        self._open(token)
        self.assertEqual(
            self.uncounted_lines(),
            [
                self._line("INFO", "Registration started", "started", f"email={_ADDRESS}"),
                self._line("INFO", "Registration link resent", "link_resent", f"email={_ADDRESS}"),
                self._line("INFO", "Registration address changed", "address_changed", f"old={_ADDRESS} new={_NEW_ADDRESS}"),
                # Already the address: only the link is sent again.
                self._line("INFO", "Registration link resent", "link_resent", f"email={_NEW_ADDRESS}"),
            ],
        )

        self._open(token, post=True)

        self.assertEqual(
            self.uncounted_lines(),
            [
                self._line("INFO", "Account activated", "activated", f"email={_NEW_ADDRESS}"),
                self._line("INFO", "Email address validated", "email_validated", f"attr=mail new={_NEW_ADDRESS}"),
            ],
        )

        self._open(token)
        self.assertEqual(
            self.uncounted_lines(),
            [
                self._line(
                    "WARNING", "Registration link rejected", "link_rejected", f"reason=no_registration email={_NEW_ADDRESS}"
                )
            ],
        )

    def test_a_link_that_cannot_be_used_gives_its_reason(self) -> None:
        self._register(self.client)
        first_link = self._last_token()
        self._change(self.client)
        self.uncounted_lines()
        cases = [
            ("", "WARNING", "reason=missing_token", "-"),
            ("no-such-link", "WARNING", "reason=bad_link", "-"),
            (make_registration_activation_token({"u": self.NAME, "e": _ADDRESS, "exp": 1}), "WARNING", "reason=expired", "-"),
            # Ordinary: the first link, opened after the address was corrected.
            (first_link, "INFO", f"reason=email_changed token_email={_ADDRESS} user_email={_NEW_ADDRESS}", self.NAME),
        ]
        for token, level, fields, username in cases:
            with self.subTest(fields):
                if token:
                    self.assertEqual(self._open(token).status_code, 400)
                else:
                    self.client.get(reverse("api-register-activate"))
                self.assertEqual(
                    self.uncounted_lines(),
                    [self._line(level, "Registration link rejected", "link_rejected", fields, username=username)],
                )

    def test_what_goes_wrong_in_an_activation_says_what_became_of_the_address(self) -> None:
        refused = exceptions.FreeIPAError("refused", 1)
        activated = self._line("INFO", "Account activated", "activated", f"email={_ADDRESS}")
        validated = self._line("INFO", "Email address validated", "email_validated", f"attr=mail new={_ADDRESS}")
        no_password = self._line(
            "ERROR",
            "Activation succeeded but the password could not be set",
            "password_not_set",
            f'email={_ADDRESS} error="refused"',
        )
        cases: list[tuple[dict[str, Exception], Exception | None, list[str]]] = [
            ({"o_userpassword": refused}, None, [activated, no_password, validated]),
            (
                {"o_userpassword": refused, "o_mail": refused},
                None,
                [
                    activated,
                    no_password,
                    self._line(
                        "ERROR",
                        "Activated account's address could not be written, disabling",
                        "address_not_written",
                        f'email={_ADDRESS} error="refused"',
                    ),
                ],
            ),
            (
                {},
                exceptions.PWChangePolicyError("too short", 4),
                [
                    activated,
                    validated,
                    self._line(
                        "INFO",
                        "Activation succeeded but password policy rejected",
                        "password_rejected",
                        f'email={_ADDRESS} error="too short"',
                    ),
                ],
            ),
            (
                {},
                RuntimeError("boom"),
                [
                    activated,
                    validated,
                    self._line(
                        "WARNING",
                        "Activation password unexpire step failed",
                        "password_unexpire_failed",
                        f'email={_ADDRESS} error="boom"',
                    ),
                ],
            ),
        ]
        for user_mod_errors, password_error, expected in cases:
            with self.subTest(expected=expected):
                self.own_sign_in.return_value.change_password.side_effect = password_error
                RateLimitCounter.objects.all().delete()
                self.ipa.active.clear()
                self.ipa.user_mod_errors = {}
                self._register(self.client)
                self.uncounted_lines()
                self.ipa.user_mod_errors = user_mod_errors
                self.assertEqual(self._open(self._last_token(), post=True).status_code, 200)
                self.assertEqual(self.uncounted_lines(), expected)

    def test_an_activation_freeipa_refuses_validates_nothing(self) -> None:
        for error, line in (
            (
                exceptions.FreeIPAError("refused", 1),
                self._line(
                    "ERROR", "Activation failed", "activation_failed", f'email={_ADDRESS} error="refused"'
                ),
            ),
            (
                RuntimeError("boom"),
                self._line("ERROR", "Activation failed (unexpected)", "activation_failed", f"email={_ADDRESS}"),
            ),
        ):
            with self.subTest(error=error), patch.object(self.ipa, "stageuser_activate", side_effect=error):
                self.ipa.stage.clear()
                self._register(self.client)
                self.uncounted_lines()
                self.assertEqual(self._open(self._last_token(), post=True).status_code, 400)
                self.assertEqual(self.uncounted_lines(), [line])

    def test_a_refused_address_change_names_both_addresses(self) -> None:
        self._register(self.client)
        self.uncounted_lines()
        both = f"old={_ADDRESS} new={_NEW_ADDRESS}"
        refused = exceptions.BadRequest(f"cannot write {_NEW_ADDRESS}", 3000)
        cases: list[tuple[Callable[[], AbstractContextManager[object]], int, str]] = [
            (
                lambda: patch.object(self.ipa, "stageuser_show", side_effect=RuntimeError("boom")),
                503,
                self._line(
                    "WARNING",
                    "Registration address lookup failed",
                    "address_lookup_failed",
                    f'email={_NEW_ADDRESS} error="boom"',
                ),
            ),
            (
                lambda: patch.object(self.ipa, "stageuser_mod", side_effect=RuntimeError("boom")),
                400,
                self._line(
                    "WARNING", "Registration address change failed", "address_change_failed", f'{both} error="boom"'
                ),
            ),
            (
                lambda: patch.object(self.ipa, "stageuser_mod", side_effect=refused),
                400,
                self._line(
                    "WARNING",
                    "Registration address change refused",
                    "address_change_refused",
                    f'{both} error="cannot write {_NEW_ADDRESS}"',
                ),
            ),
        ]
        for condition, status, expected in cases:
            with self.subTest(expected), condition():
                self.assertEqual(self._change(self.client).status_code, status)
                self.assertEqual(self.uncounted_lines(), [expected])

        self.mail.side_effect = RuntimeError("full")
        self.assertEqual(self._change(self.client).status_code, 502)
        self.assertEqual(
            self.uncounted_lines()[-1],
            self._line(
                "WARNING",
                "Registration address change email failed",
                "email_send_failed",
                f'email={_NEW_ADDRESS} error="full"',
            ),
        )

    def test_a_signup_freeipa_refuses_names_its_address(self) -> None:
        cases: list[tuple[Exception, str, str, str]] = [
            (exceptions.DuplicateEntry("exists", 4002), "INFO", "Registration duplicate entry", "duplicate_entry"),
            (exceptions.ValidationError("odd", 3009), "INFO", "Registration validation error", "validation_error"),
            (exceptions.FreeIPAError("odd", 1), "WARNING", "Registration FreeIPA error", "freeipa_error"),
            (RuntimeError("boom"), "ERROR", "Registration unexpected error", "unexpected_error"),
        ]
        for error, level, message, event in cases:
            with self.subTest(message), patch.object(self.ipa, "stageuser_add", side_effect=error):
                self.client.post(
                    reverse("api-register"),
                    {
                        "username": self.NAME,
                        "first_name": "Maxi",
                        "last_name": "Hohenstein",
                        "email": _ADDRESS,
                        "over_16": "on",
                    },
                )
                # The unexpected one prints its traceback instead.
                text = "" if level == "ERROR" else f' error="{error}"'
                self.assertEqual(
                    self.uncounted_lines(), [self._line(level, message, event, f"email={_ADDRESS}{text}")]
                )


class AdministratorLogTests(AccountLogTestCase):
    def test_a_change_of_somebody_elses_account_names_who_made_it(self) -> None:
        ContentType.objects.get_for_model(IPAUser)
        with (
            patch("core.freeipa.group.FreeIPAGroup.get", return_value=None),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
        ):
            self.signed_in("root").post(
                reverse("admin:core_ipauser_change", args=["alice"]),
                {"username": "alice", "first_name": "Alice", "last_name": "User", "email": "new@example.org", "is_active": "on"},
                REMOTE_ADDR=_IP,
            )

        self.assertEqual(
            self.uncounted_lines(),
            [
                "INFO core.account_security: Account security change event=astra.security.auth.account_changed "
                'change="The primary email address of your account was changed from alice@example.org to new@example.org." '
                f"user=root client_ip={_IP} username=alice"
            ],
        )


class DeviceCookieLogTests(AccountLogTestCase):
    def test_a_known_browser_shows_no_cookie_in_the_log(self) -> None:
        client = Client()
        self.log_in("alice", self.PASSWORD, status=302, client=client)
        # The base class compares every record with it.
        self.assertIn(client.cookies[device_cookie_name("alice")].value, self.secrets)
        # Signed out, but still known: `logout` would drop every cookie.
        del client.cookies[settings.SESSION_COOKIE_NAME]
        self.log_in("alice", client=client)
