"""How close each attempt is to a block, who is refused, and when a block starts, as the journal shows it."""

import dataclasses
import datetime
import json
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from types import SimpleNamespace
from typing import Any, override
from unittest.mock import DEFAULT, Mock, patch

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.http import HttpResponse
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import (
    AccountInvitation,
    Election,
    Membership,
    MembershipRequest,
    MembershipType,
    Organization,
    RateLimitCounter,
    ThrottleBlock,
)
from core.permissions import ASTRA_ADD_ELECTION, ASTRA_ADD_MEMBERSHIP, ASTRA_ADD_SEND_MAIL
from core.rate_limit import count_request
from core.tests.test_registration_address_change import _ADDRESS, _NEW_ADDRESS, _RegistrationTestCase
from core.tests.test_security_log import _IP, _NEW_PASSWORD, _OTP, AccountLogTestCase, SecurityJournalMixin
from core.tests.utils_test_data import ensure_core_categories, grant_permission, patch_freeipa_groups
from core.tokens import (
    make_browser_approval_token,
    make_password_reset_token,
    make_settings_email_validation_token,
)


class FrozenClockMixin:
    """Time stands still at a whole second until `advance`."""

    @override
    def setUp(self) -> None:
        super().setUp()
        self.now = timezone.now().replace(microsecond=0)
        self.enterContext(patch("django.utils.timezone.now", lambda: self.now))

    def advance(self, seconds: int) -> None:
        self.now += datetime.timedelta(seconds=seconds)

    def until(self, seconds: int) -> str:
        """How the log writes the time `seconds` from now."""
        return f"{self.now + datetime.timedelta(seconds=seconds):%Y-%m-%dT%H:%M:%SZ}"


@override_settings(AUTH_RATE_LIMIT_LOGIN_LIMIT=100)
class WrongPasswordCountTests(FrozenClockMixin, AccountLogTestCase):
    def _wrong(self, counts: str, *, username: str = "alice", ip: str = _IP) -> str:
        return (
            "INFO core.auth_throttle: Wrong password counted event=astra.security.auth.wrong_password endpoint=login "
            f"{counts} client_ip={ip} username={username}"
        )

    def _started(
        self, block: str, blocked: str, count: str, seconds: int, *, level: str = "WARNING", username: str = "alice", ip: str = _IP
    ) -> str:
        return (
            f"{level} core.rate_limit: Block started event=astra.security.auth.block_started block={block} "
            f"blocked={blocked} {count} until={self.until(seconds)} endpoint=login client_ip={ip} username={username}"
        )

    def _denied(self, fields: str, *, username: str = "alice", ip: str = _IP) -> str:
        return (
            "WARNING core.rate_limit: Rate limit denied event=astra.security.auth.denied endpoint=login "
            f"{fields} client_ip={ip} username={username}"
        )

    def _guess(self, username: str = "alice", **kwargs: Any) -> list[str]:
        self.log_in(username, **kwargs)
        # Every guess also ends in "Login failed".
        return [line for line in self.security_lines() if "Login failed" not in line]

    def test_each_wrong_password_counts_up_to_the_block_it_starts(self) -> None:
        for count in range(1, 4):
            self.assertEqual(
                self._guess(), [self._wrong(f"account={count}/4 account_day={count}/30 client={count}/20")]
            )

        self.assertEqual(
            self._guess(),
            [
                self._wrong("account=4/4 account_day=4/30 client=4/20"),
                self._started("account", "alice", "count=4 limit=4", 75),
            ],
        )
        # Refused before anything is charged, so there is no count.
        self.log_in("alice", status=429)
        self.assertEqual(
            self.security_lines(),
            [
                self._denied("counter=account limit=4 window=75"),
                "INFO core.views_auth: Login failed event=astra.security.auth.login_failed endpoint=login "
                f"reason=rate_limited freeipa_client=5/300 client_ip={_IP} username=alice",
            ],
        )

    @override_settings(AUTH_RATE_LIMIT_ACCOUNT_DAILY_FAILURE_LIMIT=2)
    def test_the_daily_block_is_an_error(self) -> None:
        self._guess()
        self.assertEqual(
            self._guess(),
            [
                self._wrong("account=2/4 account_day=2/2 client=2/20"),
                self._started("account_day", "alice", "count=2 limit=2", 86400, level="ERROR"),
            ],
        )
        self.assertEqual(self._guess(status=429), [self._denied("counter=account_day limit=2 window=86400")])

    @override_settings(AUTH_RATE_LIMIT_CLIENT_FAILURE_LIMIT=2)
    def test_a_client_is_counted_over_all_the_accounts_it_tries(self) -> None:
        self._guess("alice")
        self.assertEqual(
            self._guess("bob"),
            [
                self._wrong("account=1/4 account_day=1/30 client=2/2", username="bob"),
                self._started("client", _IP, "count=2 limit=2", 900, username="bob"),
            ],
        )
        self.assertEqual(
            self._guess("carol", status=429), [self._denied("counter=client limit=2 window=900", username="carol")]
        )

    @override_settings(AUTH_RATE_LIMIT_CLIENT_NETWORK_FAILURE_LIMIT=2)
    def test_an_ipv6_site_is_counted_over_all_its_addresses(self) -> None:
        self._guess("alice", ip="2001:db8:1:1::1")
        self.assertEqual(
            self._guess("bob", ip="2001:db8:1:2::1"),
            [
                self._wrong(
                    "account=1/4 account_day=1/30 client=1/20 client_network=2/2", username="bob", ip="2001:db8:1:2::1"
                ),
                # The address alone would not tell that everyone in the /48 is refused.
                self._started("client_network", "2001:db8:1::/48", "count=2 limit=2", 900, username="bob", ip="2001:db8:1:2::1"),
            ],
        )
        self.assertEqual(
            self._guess("carol", ip="2001:db8:1:3::1", status=429),
            [self._denied("counter=client_network limit=2 window=900", username="carol", ip="2001:db8:1:3::1")],
        )

    def test_a_trusted_browser_gets_one_guess_past_the_block(self) -> None:
        owner = Client()
        self.log_in("alice", self.PASSWORD, client=owner, status=302)
        # Signed out, but still known: `logout` would drop every cookie.
        del owner.cookies[settings.SESSION_COOKIE_NAME]
        for _ in range(4):
            self.log_in("alice", ip="203.0.113.9")
        self.security_lines()

        # The account's own block was already on, and only goes on longer.
        self.assertEqual(
            self._guess(client=owner),
            [
                self._wrong("account=5/4 account_day=5/30 device=1/1 client=1/20"),
                self._started("device", "alice", "count=1 limit=1", 75),
            ],
        )
        self.assertEqual(self._guess(client=owner, status=429), [self._denied("counter=device limit=1 window=75")])

    def test_guesses_in_flight_together_are_refused_with_their_count(self) -> None:
        for _ in range(3):
            self._guess()
        # What a fourth one, still on its way to FreeIPA, has reserved.
        count_request(scope="auth.account_failures", key_parts=["alice"], window_seconds=75, sliding=True)

        self.assertEqual(self._guess(status=429), [self._denied("counter=account count=5 limit=4 window=75")])

    def test_an_address_of_nobody_is_blocked_under_the_address(self) -> None:
        for _ in range(3):
            self._guess("Nobody@example.org")
        lines = self._guess("Nobody@example.org") + self._guess("Nobody@example.org", status=429)

        who = f"resolved=no client_ip={_IP} username=nobody@example.org"
        self.assertEqual(
            lines,
            [
                "INFO core.auth_throttle: Wrong password counted event=astra.security.auth.wrong_password endpoint=login "
                f"account=4/4 account_day=4/30 client=4/20 {who}",
                "WARNING core.rate_limit: Block started event=astra.security.auth.block_started block=account "
                f"blocked=nobody@example.org count=4 limit=4 until={self.until(75)} endpoint=login {who}",
                "WARNING core.rate_limit: Rate limit denied event=astra.security.auth.denied endpoint=login "
                f"counter=account limit=4 window=75 {who}",
            ],
        )

    @override_settings(AUTH_RATE_LIMIT_LOGIN_LIMIT=1)
    def test_a_reset_goes_past_the_login_limit_and_is_not_called_refused(self) -> None:
        self._guess()
        self.tokens = [{"ipatokenuniqueid": ["phone"]}]
        link = make_password_reset_token({"u": "alice", "e": "alice@example.org", "lpc": "1"})
        self.change_password.side_effect = RuntimeError("boom")
        self.post(
            "api-password-reset-confirm",
            {"password": _NEW_PASSWORD, "password_confirm": _NEW_PASSWORD, "otp": _OTP},
            query={"token": link},
            status=400,
        )

        # From now on this address can't log in to this account, which the next guess finds out.
        throttle_lines = [line for line in self.security_lines() if "core.rate_limit" in line]
        self.assertEqual(
            throttle_lines,
            [
                "WARNING core.rate_limit: Block started event=astra.security.auth.block_started block=login "
                f"blocked={_IP},alice count=2 limit=1 until={self.until(300)} endpoint=password-reset-confirm "
                f"client_ip={_IP} username=alice"
            ],
        )
        self.assertEqual(self._guess(status=429), [self._denied("counter=login count=3 limit=1 window=300")])


@dataclasses.dataclass(frozen=True)
class _Counter:
    """One named counter, and how to hit it through its view; `limits` are the settings that leave it one hit."""

    name: str
    group: str
    limits: dict[str, int]
    send: Callable[[], HttpResponse]
    window: int
    endpoint: str
    blocked: str = "alice"
    username: str = "alice"
    level: str = "WARNING"
    # Registration resends answer a spent inbox as usual, so that nobody learns of it.
    refused_status: int = 429
    condition: Callable[[], AbstractContextManager[object]] = nullcontext
    hits_allowed: int = 1


class _CounterTestMixin(FrozenClockMixin):
    def _check(self, counter: _Counter) -> None:
        """One hit is let through, every other is refused, the first of them starts a block; it ends, and all starts over."""
        with self.subTest(counter.name), override_settings(**counter.limits), counter.condition():
            RateLimitCounter.objects.all().delete()
            ThrottleBlock.objects.all().delete()
            self.security_lines()
            for _window in range(2):
                self.assertEqual(self._throttle_lines(counter, status=None), [])
                limit = counter.hits_allowed
                who = f"client_ip={_IP} username={counter.username}"
                started = (
                    f"{counter.level} core.rate_limit: Block started event=astra.security.{counter.group}.block_started "
                    f"block={counter.name} blocked={counter.blocked} count={limit + 1} limit={limit} "
                    f"until={self.until(counter.window)} endpoint={counter.endpoint} {who}"
                )
                denied = (
                    f"WARNING core.rate_limit: Rate limit denied event=astra.security.{counter.group}.denied "
                    f"endpoint={counter.endpoint} counter={counter.name} count={{}} limit={limit} window={counter.window} {who}"
                )
                for _ in range(limit - 1):
                    self.assertEqual(self._throttle_lines(counter, status=None), [])
                self.assertEqual(
                    self._throttle_lines(counter, status=counter.refused_status), [started, denied.format(limit + 1)]
                )
                self.assertEqual(self._throttle_lines(counter, status=counter.refused_status), [denied.format(limit + 2)])
                cleared = (
                    f"INFO core.rate_limit: Block cleared event=astra.security.{counter.group}.block_cleared "
                    f"block={counter.name} blocked={counter.blocked} reason=expired started={self.until(0)} "
                    f"ended={self.until(counter.window)} {who}"
                )
                self.advance(counter.window)
                call_command("purge_rate_limit_counters")
                self.assertEqual(self.security_lines(), [cleared])

    def _throttle_lines(self, counter: _Counter, *, status: int | None) -> list[str]:
        response = counter.send()
        if status is None:
            self.assertNotEqual(response.status_code, 429)
        else:
            self.assertEqual(response.status_code, status, response.content[:500])
        return [line for line in self.security_lines() if "core.rate_limit" in line]


class AccountCounterTests(_CounterTestMixin, AccountLogTestCase):
    def _reset_link(self, **changes: object) -> str:
        password_date = self.attributes["alice"]["krblastpwdchange"][0]
        token = make_password_reset_token({"u": "alice", "e": "alice@example.org", "lpc": password_date, **changes})
        self.secrets.add(token)
        return token

    def _confirm(self, token: str, *, ip: str = _IP, post: bool = True) -> HttpResponse:
        url = f"{reverse('api-password-reset-confirm')}?token={token}"
        data = {"password": _NEW_PASSWORD, "password_confirm": _NEW_PASSWORD}
        return Client().post(url, data, REMOTE_ADDR=ip) if post else Client().get(url, REMOTE_ADDR=ip)

    def _approve(self, token: str, *, post: bool) -> HttpResponse:
        url = f"{reverse('api-browser-approval-confirm')}?token={token}"
        return Client().post(url, REMOTE_ADDR=_IP) if post else Client().get(url, REMOTE_ADDR=_IP)

    def _post(self, route: str, data: dict[str, Any], *, client: Client | None = None) -> HttpResponse:
        return (client or Client()).post(reverse(route), data, REMOTE_ADDR=_IP)

    def test_signing_in_and_recovery(self) -> None:
        confirm = {"AUTH_RATE_LIMIT_PASSWORD_RESET_LIMIT": 1}
        reset_link = self._reset_link(n=0)
        approval_link = make_browser_approval_token({"u": "alice", "e": "alice@example.org", "lpc": "1"})
        self.secrets.add(approval_link)
        # A link of its own for every request, or the link's budget would refuse first.
        serial = iter(range(1000))
        # alice's password is right, so nothing but the attempts counts.
        sign_in = {"username": "Alice", "password": self.PASSWORD}
        self.sign_in_error = RuntimeError("down")
        for counter in (
            _Counter(
                "login", "auth", {"AUTH_RATE_LIMIT_LOGIN_LIMIT": 1}, lambda: self._post("login", sign_in),
                300, "login", f"{_IP},alice",
            ),
            _Counter(
                "freeipa_client", "auth", {"AUTH_RATE_LIMIT_FREEIPA_CLIENT_LIMIT": 1}, lambda: self._post("login", sign_in),
                300, "login", _IP,
            ),
            _Counter(
                "password_reset_request", "auth", {"AUTH_RATE_LIMIT_PASSWORD_RESET_REQUEST_LIMIT": 1},
                lambda: self._post("api-password-reset-request", {"username_or_email": "Bob"}),
                300, "api-password-reset-request", _IP, "bob",
            ),
            _Counter(
                "browser_approval_request", "auth", {"AUTH_RATE_LIMIT_PASSWORD_RESET_REQUEST_LIMIT": 1},
                lambda: self._post("api-browser-approval-request", {"username_or_email": "Bob"}),
                300, "api-browser-approval-request", _IP, "bob",
            ),
            _Counter(
                "password_reset_confirm_get", "auth", confirm, lambda: self._confirm(reset_link, post=False),
                300, "api-password-reset-confirm", f"{_IP},alice",
            ),
            _Counter(
                "browser_approval_confirm_get", "auth", confirm, lambda: self._approve(approval_link, post=False),
                300, "api-browser-approval-confirm", f"{_IP},alice",
            ),
            _Counter(
                "browser_approval_confirm_post", "auth", confirm, lambda: self._approve(approval_link, post=True),
                300, "api-browser-approval-confirm", f"{_IP},alice",
            ),
            _Counter(
                "password_reset_confirm_post", "auth", confirm, lambda: self._confirm(reset_link),
                300, "api-password-reset-confirm", f"{_IP},alice",
            ),
            _Counter(
                "password_reset_confirm_client", "auth", confirm,
                lambda: self._confirm(self._reset_link(serial=next(serial))),
                300, "api-password-reset-confirm", _IP,
            ),
        ):
            self._check(counter)

    @override_settings(AUTH_RATE_LIMIT_PASSWORD_RESET_LIMIT=1)
    def test_resets_of_one_account_are_counted_over_all_clients(self) -> None:
        for attempt in range(3):
            self._confirm(self._reset_link(serial=attempt), ip=f"203.0.113.{attempt}")

        self.assertEqual(
            [line for line in self.security_lines() if "core.rate_limit" in line],
            [
                "WARNING core.rate_limit: Block started event=astra.security.auth.block_started "
                f"block=password_reset_confirm_user blocked=alice count=2 limit=1 until={self.until(300)} "
                "endpoint=api-password-reset-confirm client_ip=203.0.113.1 username=alice",
                "WARNING core.rate_limit: Rate limit denied event=astra.security.auth.denied "
                "endpoint=api-password-reset-confirm counter=password_reset_confirm_user count=2 limit=1 window=300 "
                "client_ip=203.0.113.1 username=alice",
                "WARNING core.rate_limit: Rate limit denied event=astra.security.auth.denied "
                "endpoint=api-password-reset-confirm counter=password_reset_confirm_user count=3 limit=1 window=300 "
                "client_ip=203.0.113.2 username=alice",
            ],
        )

    def test_mailed_links_to_one_account(self) -> None:
        for route, name, endpoint, group in (
            ("api-password-reset-request", "password_reset", "password-reset", "Password reset"),
            ("api-browser-approval-request", "browser_approval", "browser-approval", "Browser approval"),
        ):
            with self.subTest(route):
                who = f"client_ip={_IP} username=alice typed=alice@example.org"
                # Two mails in the first window, and then one in each for a day.
                for window, limit in enumerate((2, 1, 1)):
                    requested = (
                        f"INFO core.views_auth: {group} requested event=astra.security.auth.{name}.requested "
                        f"endpoint={endpoint} outcome={{}} {name}_request={{}}/30 freeipa_client={{}}/300 "
                        f"{name}_target={{}}/{limit} {who}"
                    )
                    lines: list[str] = []
                    for _ in range(limit + 2):
                        self._post(route, {"username_or_email": "Alice@example.org"})
                        lines += self.security_lines()
                    refused = (
                        f"WARNING core.rate_limit: Rate limit denied event=astra.security.auth.denied endpoint={endpoint} "
                        f"counter={name}_target count={{}} limit={limit} window=1200 {who}"
                    )
                    self.assertEqual(
                        lines,
                        [
                            *(requested.format("mailed", n, n, n) for n in range(1, limit + 1)),
                            f"WARNING core.rate_limit: Block started event=astra.security.auth.block_started block={name}_target "
                            f"blocked=alice count={limit + 1} limit={limit} until={self.until(1200)} endpoint={endpoint} {who}",
                            refused.format(limit + 1),
                            requested.format("cooldown", limit + 1, limit + 1, limit + 1),
                            refused.format(limit + 2),
                            requested.format("cooldown", limit + 2, limit + 2, limit + 2),
                        ],
                        f"window {window}",
                    )
                    self.advance(1200)
                RateLimitCounter.objects.all().delete()

    @override_settings(AUTH_RATE_LIMIT_PASSWORD_RESET_REQUEST_LIMIT=1, AUTH_RATE_LIMIT_NETWORK_MULTIPLIER=2)
    def test_a_spent_ipv6_site_is_named(self) -> None:
        for network in (1, 1, 2, 3, 4):
            Client().post(
                reverse("api-password-reset-request"), {"username_or_email": "bob"}, REMOTE_ADDR=f"2001:db8:1:{network}::1"
            )

        refused = "event=astra.security.auth.denied endpoint=api-password-reset-request counter=password_reset_request"
        self.assertEqual(
            [line for line in self.security_lines() if "core.rate_limit" in line],
            [
                "WARNING core.rate_limit: Block started event=astra.security.auth.block_started block=password_reset_request "
                f"blocked=2001:db8:1:1::/64 count=2 limit=1 until={self.until(300)} endpoint=api-password-reset-request "
                "client_ip=2001:db8:1:1::1 username=bob",
                f"WARNING core.rate_limit: Rate limit denied {refused} count=2 limit=1 window=300 client_ip=2001:db8:1:1::1 username=bob",
                "WARNING core.rate_limit: Block started event=astra.security.auth.block_started "
                f"block=password_reset_request_network blocked=2001:db8:1::/48 count=3 limit=2 until={self.until(300)} "
                "endpoint=api-password-reset-request client_ip=2001:db8:1:3::1 username=bob",
                f"WARNING core.rate_limit: Rate limit denied {refused}_network count=3 limit=2 window=300 client_ip=2001:db8:1:3::1 username=bob",
                f"WARNING core.rate_limit: Rate limit denied {refused}_network count=4 limit=2 window=300 client_ip=2001:db8:1:4::1 username=bob",
            ],
        )

    def test_everything_a_signed_in_user_can_do_too_often(self) -> None:
        ensure_core_categories()
        for permission in (ASTRA_ADD_MEMBERSHIP, ASTRA_ADD_SEND_MAIL):
            grant_permission("alice", permission)
        client = self.signed_in()
        member = self.signed_in("nomail")
        organization = Organization.objects.create(name="Acme", business_contact_email="contact@example.org")
        sponsorship = MembershipType.objects.create(
            code="test-sponsor", name="Test", group_cn="test", category_id="sponsorship", enabled=True
        )
        Membership.objects.create(
            target_organization=organization, membership_type=sponsorship, expires_at=self.now + datetime.timedelta(days=30)
        )
        invitation = AccountInvitation.objects.create(
            email="friend@example.org", invited_by_username="alice", email_template_name="account-invite"
        )
        membership_request = MembershipRequest.objects.create(
            requested_username="alice", membership_type=sponsorship, status=MembershipRequest.Status.pending
        )

        def post(route: str, data: dict[str, Any] | None = None, *args: object) -> Callable[[], HttpResponse]:
            return lambda: client.post(reverse(route, args=args), data or {}, REMOTE_ADDR=_IP)

        def get(route: str, *args: object) -> Callable[[], HttpResponse]:
            return lambda: client.get(reverse(route, args=args), REMOTE_ADDR=_IP)

        def upload() -> HttpResponse:
            return post("api-settings-avatar-upload", {"avatar": SimpleUploadedFile("a.png", b"no image")})()

        def bulk_resend() -> HttpResponse:
            return client.post(
                reverse("api-account-invitations-bulk"),
                json.dumps({"bulk_action": "resend", "bulk_scope": "pending", "selected": [invitation.pk]}),
                content_type="application/json",
                REMOTE_ADDR=_IP,
            )

        group = "rate_limit"
        write_error = lambda: patch("core.views_settings.profile._update_user_attrs", side_effect=RuntimeError("down"))  # noqa: E731
        new_address = {"mail": "new@example.org", "fasRHBZEmail": ""}
        mail_limit = {"AUTH_RATE_LIMIT_VALIDATION_MAIL_LIMIT": 1}
        send_mail = {
            "recipient_mode": "manual",
            "manual_to": "contact@example.org",
            "subject": "Hello",
            "text_content": "Hello",
            "html_content": "<p>Hello</p>",
        }
        claim = send_mail | {"invitation_action": "org_claim", "invitation_org_id": str(organization.pk)}
        submits = {"MEMBERSHIP_REQUEST_SUBMIT_RATE_LIMIT_LIMIT": 1}
        for counter in (
            _Counter(
                "settings_view", group, {"SETTINGS_VIEW_RATE_LIMIT_LIMIT": 1}, get("api-settings-detail"),
                600, "api-settings-detail",
                condition=lambda: patch("core.views_settings.shell.has_enabled_agreements", return_value=False),
            ),
            _Counter(
                "settings_freeipa_write", group, {"AUTH_RATE_LIMIT_SETTINGS_FREEIPA_WRITE_LIMIT": 1},
                # Removes the second address, which needs no validation.
                post("api-settings-emails", {"mail": "alice@example.org", "fasRHBZEmail": ""}),
                3600, "api-settings-emails", condition=write_error,
            ),
            _Counter(
                "settings_membership_terminate", group, {}, post("api-settings-membership-terminate", {}, "none"),
                3600, "api-settings-membership-terminate", f"alice,{_IP}", hits_allowed=5,
            ),
            _Counter(
                "settings_account_deletion_request", group, {}, post("api-settings-account-deletion-request"),
                3600, "api-settings-account-deletion-request", f"alice,{_IP}", hits_allowed=3,
            ),
            _Counter(
                "settings_avatar_upload", group, {"AVATAR_UPLOAD_RATE_LIMIT_LIMIT": 1}, upload,
                3600, "api-settings-avatar-upload",
            ),
            _Counter(
                "settings_email_validation", "auth", mail_limit, post("api-settings-emails", new_address),
                3600, "api-settings-emails",
            ),
            _Counter(
                "organization_change", group, submits, post("api-organization-create"), 3600, "api-organization-create",
                condition=lambda: patch("core.views_organizations.block_action_without_coc", return_value=None),
            ),
            _Counter(
                "sponsorship_invoice_regenerate", group, {"SPONSORSHIP_INVOICE_REGENERATE_LIMIT": 1},
                post("api-organization-sponsorship-invoice-regenerate", {}, organization.pk, sponsorship.code),
                settings.SPONSORSHIP_INVOICE_REGENERATE_WINDOW_SECONDS,
                "api-organization-sponsorship-invoice-regenerate", f"{organization.pk},alice",
                # Refused before any of the work that needs a real term.
                condition=lambda: patch.multiple(
                    "core.views_organizations", _organization_page_invoice_term=DEFAULT, get_or_create_invoice_pdf=DEFAULT
                ),
            ),
            _Counter(
                "account_invitation_bulk_send", group, {"ACCOUNT_INVITATION_BULK_SEND_LIMIT": 1},
                post("api-account-invitations-send"),
                settings.ACCOUNT_INVITATION_BULK_SEND_WINDOW_SECONDS, "api-account-invitations-send",
            ),
            _Counter(
                "account_invitation_resend", group, {"ACCOUNT_INVITATION_RESEND_LIMIT": 1},
                post("api-account-invitations-resend", {}, invitation.pk),
                settings.ACCOUNT_INVITATION_RESEND_WINDOW_SECONDS, "api-account-invitations-resend", f"alice,{invitation.pk}",
                condition=lambda: patch.multiple(
                    "core.views_invitations_api",
                    find_account_invitation_matches=Mock(return_value=[]),
                    _send_account_invitation_email=Mock(return_value="queued"),
                ),
            ),
            _Counter(
                "account_invitation_bulk_resend", group, {"ACCOUNT_INVITATION_RESEND_LIMIT": 1}, bulk_resend,
                settings.ACCOUNT_INVITATION_BULK_SEND_WINDOW_SECONDS, "api-account-invitations-bulk",
                condition=lambda: patch(
                    "core.views_invitations_api.mail_runs.start", return_value=SimpleNamespace(pk=1, total=1)
                ),
            ),
            _Counter(
                "membership_request_submit", group, submits,
                post("api-membership-request-rescind", {}, membership_request.pk),
                3600, "api-membership-request-rescind",
            ),
            _Counter(
                "send_mail_run", group, {"SEND_MAIL_RUN_LIMIT": 1}, post("api-send-mail-send", send_mail),
                settings.SEND_MAIL_RUN_WINDOW_SECONDS, "api-send-mail-send",
                condition=lambda: patch("core.views_send_mail.mail_runs.start", return_value=SimpleNamespace(pk=1, total=1)),
            ),
            _Counter(
                "send_mail_account_invitation_org_claim", group, {"ACCOUNT_INVITATION_RESEND_LIMIT": 1},
                post("api-send-mail-send", claim),
                settings.ACCOUNT_INVITATION_RESEND_WINDOW_SECONDS, "api-send-mail-send", f"alice,{organization.pk}",
                refused_status=400,
                condition=lambda: patch("core.views_send_mail.send_organization_claim_invitation", return_value=("failed", None)),
            ),
            _Counter(
                "email_preview", group, {"EMAIL_PREVIEW_RATE_LIMIT_LIMIT": 1}, post("api-email-template-render-preview"),
                60, "api-email-template-render-preview",
            ),
            _Counter(
                "freeipa_user", group, {"AUTH_RATE_LIMIT_FREEIPA_CLIENT_LIMIT": 1}, get("api-group-detail-info", "no-such-group"),
                300, "group", condition=patch_freeipa_groups,
            ),
            _Counter(
                "users_profile_detail", group, {"USER_PROFILE_RATE_LIMIT_LIMIT": 1},
                # Not as alice, who may see every profile with these permissions.
                lambda: member.get(reverse("api-user-profile-detail", args=["nobody"]), REMOTE_ADDR=_IP),
                settings.USER_PROFILE_RATE_LIMIT_WINDOW_SECONDS, "api-user-profile-detail", "nomail", "nomail",
            ),
        ):
            # Only what was there before removing it is removed.
            self.attributes["alice"]["fasRHBZEmail"] = [] if counter.name == "settings_email_validation" else ["b@example.org"]
            self._check(counter)

    def test_mail_to_one_address_is_counted_over_all_accounts(self) -> None:
        client = self.signed_in()

        def ask() -> HttpResponse:
            # The user's own budget would refuse first.
            RateLimitCounter.objects.filter(key__contains="settings.email_validation").delete()
            return client.post(
                reverse("api-settings-emails"), {"mail": "New+tag@example.org", "fasRHBZEmail": ""}, REMOTE_ADDR=_IP
            )

        self._check(
            _Counter(
                "mail_validation_to", "auth", {"AUTH_RATE_LIMIT_VALIDATION_MAIL_LIMIT": 1}, ask,
                3600, "api-settings-emails", "new@example.org",
            )
        )

    def test_agreement_pages_have_a_limit_for_each_client_and_one_for_all(self) -> None:
        def read() -> HttpResponse:
            return Client().get(reverse("agreement-detail", args=["no-such-agreement"]), REMOTE_ADDR=_IP)

        for name, setting, blocked in (
            ("freeipa_client_agreement_detail", "AUTH_RATE_LIMIT_FREEIPA_CLIENT_LIMIT", _IP),
            ("freeipa_global_agreement_detail", "AUTH_RATE_LIMIT_FREEIPA_GLOBAL_LIMIT", "everyone"),
        ):
            self._check(
                _Counter(
                    name, "rate_limit", {setting: 1}, read, 300, "agreement-detail", blocked, "-",
                    # An answer FreeIPA never gives, so that it isn't remembered: then it would cost nothing.
                    condition=lambda: patch("core.freeipa.agreement.with_freeipa_service_client_retry", return_value={}),
                )
            )


@override_settings(TRUSTED_PROXY_HOPS=0)
class RegistrationCounterTests(_CounterTestMixin, SecurityJournalMixin, _RegistrationTestCase):
    NAME = "maxi-hohenstein"

    @override
    def setUp(self) -> None:
        super().setUp()
        self.client = Client(REMOTE_ADDR=_IP)

    def _sign_up(self) -> HttpResponse:
        # As if the name were new each time.
        self.ipa.stage.clear()
        return self.client.post(
            reverse("api-register"),
            {"username": self.NAME, "first_name": "Maxi", "last_name": "Hohenstein", "email": _ADDRESS, "over_16": "on"},
        )

    def test_signing_up(self) -> None:
        group = "registration"
        name = {"username": self.NAME}
        resends = {"AUTH_RATE_LIMIT_REGISTRATION_LIMIT": 50, "AUTH_RATE_LIMIT_REGISTRATION_RESEND_LIMIT": 50}
        for counter in (
            _Counter(
                "registration_initiation", group, {"AUTH_RATE_LIMIT_REGISTRATION_LIMIT": 1}, self._sign_up,
                900, "register", _IP, **name,
            ),
            _Counter(
                "freeipa_client", group, {"AUTH_RATE_LIMIT_FREEIPA_CLIENT_LIMIT": 1}, self._sign_up,
                300, "register", _IP, **name,
            ),
            _Counter(
                "mail_validation_to", group, {"AUTH_RATE_LIMIT_VALIDATION_MAIL_LIMIT": 1}, self._sign_up,
                3600, "register", _ADDRESS, **name,
            ),
            _Counter(
                "registration_global", group, {"AUTH_RATE_LIMIT_REGISTRATION_GLOBAL_LIMIT": 1}, self._sign_up,
                3600, "register", "everyone", level="ERROR", **name,
            ),
            _Counter(
                "registration_resend", group, resends | {"AUTH_RATE_LIMIT_REGISTRATION_LIMIT": 1},
                lambda: self._resend(self.client), 900, "register-confirm", self.NAME, **name,
            ),
            _Counter(
                "registration_resend_long", group,
                resends | {"AUTH_RATE_LIMIT_REGISTRATION_RESEND_LIMIT": 1, "AUTH_RATE_LIMIT_REGISTRATION_RESEND_WINDOW_SECONDS": 1200},
                lambda: self._resend(self.client), 1200, "register-confirm", self.NAME, **name,
            ),
            _Counter(
                "mail_validation_to", group, {"AUTH_RATE_LIMIT_VALIDATION_MAIL_LIMIT": 1},
                lambda: self._resend(self.client), 3600, "register-confirm", _ADDRESS, refused_status=200, **name,
            ),
            _Counter(
                "freeipa_global_register_confirm", group, {"AUTH_RATE_LIMIT_FREEIPA_GLOBAL_LIMIT": 1},
                lambda: self._resend(self.client), 300, "register-confirm", "everyone", **name,
            ),
            _Counter(
                "registration_address", group,
                {"AUTH_RATE_LIMIT_REGISTRATION_ADDRESS_LIMIT": 1, "AUTH_RATE_LIMIT_REGISTRATION_ADDRESS_WINDOW_SECONDS": 1200},
                lambda: self._change(self.client), 1200, "register-address",
                f"{self.NAME},{{created}}", **name,
            ),
            _Counter(
                "freeipa_client_register_confirm_status", group, {"AUTH_RATE_LIMIT_FREEIPA_CLIENT_LIMIT": 1},
                # The page still opens, without the address.
                lambda: self._status(self.client), 300, "register-confirm-status", _IP, refused_status=200, **name,
            ),
        ):
            self._register(self.client) if not self.ipa.stage else self._sign_up()
            created = self.client.session["_registration_marker"]["created"]
            self._check(dataclasses.replace(counter, blocked=counter.blocked.format(created=created.lower())))


class CountsOnTheLastLineTests(FrozenClockMixin, AccountLogTestCase):
    """The message that ends an attempt says what the attempt was charged."""

    _WHO = f"client_ip={_IP} username=alice"

    def _reset_link(self, **changes: object) -> str:
        return make_password_reset_token({"u": "alice", "e": "alice@example.org", "lpc": "1", **changes})

    def test_a_password_reset(self) -> None:
        self.tokens = [{"ipatokenuniqueid": ["phone"]}]
        link = {"token": self._reset_link()}
        self.post("api-password-reset-confirm", query=link)
        self.assertEqual(
            self.security_lines(),
            [
                "INFO core.views_auth: Password reset link accepted event=astra.security.auth.password_reset.accepted "
                f"method=GET token_email=alice@example.org password_reset_confirm_get=1/5 {self._WHO}"
            ],
        )

        data = {"password": _NEW_PASSWORD, "password_confirm": _NEW_PASSWORD, "otp": _OTP}
        self.post("api-password-reset-confirm", data, query=link)

        charged = (
            "password_reset_confirm_post=1/5 password_reset_confirm_client=1/5 password_reset_confirm_user=1/5 login=1/5"
        )
        self.assertEqual(
            self.security_lines()[:2],
            [
                "INFO core.views_auth: Password reset link accepted event=astra.security.auth.password_reset.accepted "
                f"method=POST token_email=alice@example.org password_reset_confirm_post=1/5 {self._WHO}",
                "INFO core.views_auth: Password reset completed event=astra.security.auth.password_reset.completed "
                f"email=alice@example.org {charged} {self._WHO}",
            ],
        )

    def test_a_browser_approval(self) -> None:
        link = {"token": make_browser_approval_token({"u": "alice", "e": "alice@example.org", "lpc": "1"})}
        self.post("api-browser-approval-confirm", {}, query=link)

        self.assertEqual(
            self.security_lines(),
            [
                "INFO core.views_auth: Browser approved event=astra.security.auth.browser_approval.approved "
                f"browser_approval_confirm_post=1/5 {self._WHO}",
                "INFO core.account_security: Account security change event=astra.security.auth.account_changed "
                f'change="A browser was approved to sign in to your account." browser_approval_confirm_post=1/5 {self._WHO}',
            ],
        )

    def test_the_forms_that_take_a_password(self) -> None:
        client = self.signed_in()
        new_password = {"new_password": _NEW_PASSWORD, "confirm_new_password": _NEW_PASSWORD}
        sync = {"username": "alice", "password": self.PASSWORD, "first_code": "412341", "second_code": "523452"}
        cases: list[tuple[str, dict[str, str], Client | None, str]] = [
            (
                "api-password-expired",
                {"username": "alice", "current_password": "old-Passw0rd", **new_password},
                None,
                "INFO core.views_auth: Expired password changed event=astra.security.auth.password_expired.changed "
                f"endpoint=password-expired freeipa_client=1/300 login=1/5 {self._WHO}",
            ),
            (
                "api-otp-sync",
                sync,
                None,
                "INFO core.views_auth: OTP token synced event=astra.security.auth.otp_sync.synced endpoint=otp-sync "
                f"freeipa_client=1/300 login=1/5 {self._WHO}",
            ),
            (
                "api-settings-password",
                {"current_password": self.PASSWORD, **new_password},
                client,
                "INFO core.views_settings.password: Password changed event=astra.security.auth.password_change.changed "
                f"login=1/5 {self._WHO}",
            ),
        ]
        for route, data, browser, expected in cases:
            with self.subTest(route), patch("core.views_auth.requests.Session") as session:
                self.start_over()
                session.return_value.post.return_value = SimpleNamespace(ok=True, text="Token sync succeeded")
                self.post(route, data, client=browser)
                self.assertEqual(self.security_lines()[0], expected)

        self.start_over()
        self.post(
            "api-settings-otp-add", {"add-description": "Phone", "add-password": self.PASSWORD}, client=self.signed_in()
        )
        self.assertEqual(
            self.security_lines(),
            [
                "INFO core.views_settings._helpers: Reauthentication succeeded "
                f"event=astra.security.auth.reauthentication.succeeded endpoint=api-settings-otp-add login=1/5 {self._WHO}"
            ],
        )

    def test_each_address_to_validate_has_its_own_count(self) -> None:
        requested = (
            "INFO core.views_settings.profile: Email validation requested "
            "event=astra.security.auth.email_validation.requested attr="
        )
        count_request(scope="mail.validation_to", key_parts=["bugs@example.org"], window_seconds=3600)
        self.post(
            "api-settings-emails", {"mail": "new@example.org", "fasRHBZEmail": "bugs@example.org"}, client=self.signed_in()
        )

        self.assertEqual(
            self.security_lines(),
            [
                f"{requested}mail new=new@example.org settings_email_validation=1/5 mail_validation_to=1/5 {self._WHO}",
                f"{requested}fasRHBZEmail new=bugs@example.org settings_email_validation=2/5 mail_validation_to=2/5 {self._WHO}",
            ],
        )

    def test_a_change_in_settings(self) -> None:
        self.attributes["alice"]["fasRHBZEmail"] = ["bugs@example.org"]
        with patch("core.views_settings.profile._update_user_attrs", return_value=([], True)):
            self.post(
                "api-settings-emails", {"mail": "alice@example.org", "fasRHBZEmail": ""}, client=self.signed_in()
            )

        self.assertEqual(
            self.security_lines(),
            [
                "INFO core.account_security: Account security change event=astra.security.auth.account_changed "
                'change="The Red Hat Bugzilla email address of your account was removed." '
                f"settings_freeipa_write=1/30 {self._WHO}"
            ],
        )

    def test_a_validation_link_is_not_counted(self) -> None:
        link = {"token": make_settings_email_validation_token({"u": "alice", "a": "mail", "v": "new@example.org"})}
        self.post("api-settings-email-validate", link, client=self.signed_in())

        self.assertEqual(
            self.security_lines()[0],
            "INFO core.views_settings.email_validation: Email address validated "
            f"event=astra.security.auth.email_validation.validated attr=mail old=alice@example.org new=new@example.org {self._WHO}",
        )


@override_settings(TRUSTED_PROXY_HOPS=0)
class RegistrationCountsTests(FrozenClockMixin, SecurityJournalMixin, _RegistrationTestCase):
    def _line(self, message: str, event: str, fields: str) -> str:
        return (
            f"INFO core.views_registration: {message} event=astra.security.registration.{event} {fields} "
            f"client_ip={_IP} username=maxi-hohenstein"
        )

    def test_a_signup(self) -> None:
        self.enterContext(patch("core.views_registration.build_freeipa_client"))
        client = Client(REMOTE_ADDR=_IP)
        self._register(client)
        self._resend(client)
        self._change(client)
        self._activate(self._last_token(), client, post=True)

        self.assertEqual(
            self.security_lines(),
            [
                self._line(
                    "Registration started",
                    "started",
                    f"email={_ADDRESS} registration_initiation=1/50 freeipa_client=1/300 mail_validation_to=1/50 "
                    "registration_global=1/50",
                ),
                self._line(
                    "Registration link resent",
                    "link_resent",
                    f"email={_ADDRESS} freeipa_client=2/300 freeipa_global_register_confirm=1/1000 registration_resend=1/50 "
                    "registration_resend_long=1/50 mail_validation_to=2/50",
                ),
                self._line(
                    "Registration address changed",
                    "address_changed",
                    f"old={_ADDRESS} new={_NEW_ADDRESS} registration_initiation=2/50 freeipa_client=3/300 "
                    "registration_address=1/50 mail_validation_to=1/50 registration_global=2/50",
                ),
                self._line("Account activated", "activated", f"email={_NEW_ADDRESS} freeipa_client=4/300"),
                self._line("Email address validated", "email_validated", f"attr=mail new={_NEW_ADDRESS} freeipa_client=4/300"),
            ],
        )

    def test_a_counted_attempt_that_changes_nothing_shows_its_counts_too(self) -> None:
        client = Client(REMOTE_ADDR=_IP)
        self._resend(client)
        self.ipa.active.add("maxi-hohenstein")
        client.post(
            reverse("api-register"),
            {
                "username": "maxi-hohenstein",
                "first_name": "Maxi",
                "last_name": "Hohenstein",
                "email": _ADDRESS,
                "over_16": "on",
            },
        )

        self.assertEqual(
            self.security_lines(),
            [
                self._line(
                    "Registration resend skipped (no pending registration)",
                    "resend_skipped",
                    "freeipa_client=1/300 freeipa_global_register_confirm=1/1000 registration_resend=1/50 "
                    "registration_resend_long=1/50",
                ),
                self._line(
                    "Registration username taken",
                    "username_taken",
                    f"email={_ADDRESS} registration_initiation=1/50 freeipa_client=2/300",
                ),
            ],
        )


@override_settings(
    ELECTION_RATE_LIMIT_VOTE_SUBMIT_LIMIT=1,
    ELECTION_RATE_LIMIT_BALLOT_VERIFY_LIMIT=1,
    ELECTION_RATE_LIMIT_CREDENTIAL_RESEND_LIMIT=1,
)
class ElectionCountersAreSilentTests(AccountLogTestCase):
    def test_a_refused_voter_is_not_logged(self) -> None:
        grant_permission("alice", ASTRA_ADD_ELECTION)
        now = timezone.now()
        election = Election.objects.create(
            name="Board",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )
        client = self.signed_in()
        for route, args, data in (
            ("api-election-vote-submit", [election.pk], {"credential_public_id": "no-such-credential", "ranking": [1]}),
            ("api-ballot-verify", [], {"receipt": "0" * 64}),
            ("api-election-send-mail-credentials", [election.pk], {"username": "alice"}),
        ):
            with self.subTest(route), patch("core.views_elections.vote._vote_blocked", return_value=None):
                statuses = [
                    client.post(
                        reverse(route, args=args), json.dumps(data), content_type="application/json", REMOTE_ADDR=_IP
                    ).status_code
                    for _ in range(3)
                ]
                self.assertNotEqual(statuses[0], 429)
                self.assertEqual(statuses[1:], [429, 429])
                # A line with a name and a time would tell who voted when.
                self.assertEqual(self.security_lines(), [])
                self.assertFalse(ThrottleBlock.objects.exists())
