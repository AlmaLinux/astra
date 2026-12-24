"""No sequence of wrong passwords sent through Astra may set FreeIPA's own lockout, which no device gets past."""

import random
import time
from datetime import UTC, datetime, timedelta
from typing import override
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from python_freeipa import exceptions

import core.auth_throttle
from core.auth_throttle import device_cookie_name
from core.freeipa.user import FreeIPAUser
from core.models import RateLimitCounter
from core.rate_limit import claim_once
from core.tests.test_password_guess_budgets import _CURRENT_PASSWORD_CHANGE, _device_cookie
from core.tests.test_password_reset_flow import _post_confirm, _ResetBackend
from core.tests.utils_test_data import patch_freeipa_users

# The FreeIPA password policy Astra is configured against.
_MAX_FAILURES = 6
_FAILURE_INTERVAL = 60
# The gap between FreeIPA stamping a failure and Astra recording it.
_LATENCY = 0.3


class _SimulatedFreeIPA:
    """FreeIPA's failure counter, on a clock shared with Astra's throttles.

    It keeps whole seconds and forgets the count only when `now > last + interval`, as its LDAP bind
    lockout does (password changes and token syncs); the Kerberos path is one second more lenient.
    A correct password does not reset the count here, which only makes the assertions stricter.
    """

    def __init__(self, clock: MagicMock) -> None:
        self.clock = clock
        self.count = 0
        self.highest = 0
        self.last_failure: int | None = None

    @property
    def now(self) -> float:
        return self.clock.return_value.timestamp()

    def wait(self, seconds: float) -> None:
        self.clock.return_value += timedelta(seconds=seconds)

    def fail(self) -> None:
        second = int(self.now)
        if self.last_failure is not None and second > self.last_failure + _FAILURE_INTERVAL:
            self.count = 0
        self.count += 1
        self.highest = max(self.highest, self.count)
        self.last_failure = second
        self.wait(_LATENCY)


@override_settings(
    TRUSTED_PROXY_HOPS=0,
    # Only the account's budgets are under test.
    AUTH_RATE_LIMIT_LOGIN_LIMIT=0,
    AUTH_RATE_LIMIT_CLIENT_FAILURE_LIMIT=10_000,
    AUTH_RATE_LIMIT_FREEIPA_CLIENT_LIMIT=0,
    AUTH_RATE_LIMIT_PASSWORD_RESET_LIMIT=0,
)
class FreeIPALockoutMarginTests(TestCase):
    @override
    def setUp(self) -> None:
        super().setUp()
        self.clock = self._patch("core.rate_limit.timezone.now")
        self.start = datetime(2026, 6, 1, 12, tzinfo=UTC)
        self.clock.return_value = self.start
        self.ipa = _SimulatedFreeIPA(self.clock)

        user_data = {"uid": ["alice"], "krblastpwdchange": [_CURRENT_PASSWORD_CHANGE]}
        self.enterContext(patch_freeipa_users(FreeIPAUser("alice", user_data)))
        self._patch("core.freeipa.user.FreeIPAUser._fetch_full_user", return_value=user_data)
        self._patch("core.forms_security.password_min_length", return_value=None)
        self._patch("core.freeipa.auth_backend.get_freeipa_client", side_effect=self._kinit)
        self.backend = _ResetBackend("alice", has_otp=True)
        self.backend.change_password.side_effect = self._change_password
        for reset_patch in self.backend.patches():
            reset_patch.start()
            self.addCleanup(reset_patch.stop)
        self._patch("core.views_auth.send_account_security_notice")

    def _patch(self, target: str, **kwargs: object) -> MagicMock:
        patcher = patch(target, **kwargs)
        mock = patcher.start()
        self.addCleanup(patcher.stop)
        return mock

    def _kinit(self, _username: str, password: str) -> MagicMock:
        if password == "right":
            return MagicMock()
        self.ipa.fail()
        raise exceptions.InvalidSessionPassword("bad", 401)

    def _change_password(self, *_args: object, **_kwargs: object) -> None:
        self.ipa.fail()
        raise exceptions.PWChangeInvalidPassword("bad", 400)

    def _client(self, cookie: str | None) -> Client:
        client = Client()
        if cookie is not None:
            client.cookies[device_cookie_name("alice")] = cookie
        return client

    def _login(self, cookie: str | None = None, *, password: str = "wrong") -> int:
        return self._client(cookie).post(reverse("login"), data={"username": "alice", "password": password}).status_code

    def _expired(self, cookie: str | None = None) -> int:
        new_password = "N3w-Correct-Horse-Battery"
        return self._client(cookie).post(
            reverse("api-password-expired"),
            data={
                "username": "alice",
                "current_password": "wrong",
                "new_password": new_password,
                "confirm_new_password": new_password,
            },
        ).status_code

    def _reset_otp(self, cookie: str | None = None) -> int:
        return _post_confirm(self._client(cookie), self.backend.token("alice"), otp="000000").status_code

    def _forwarded(self, send: int) -> bool:
        return send != 429

    def _reach_the_limit(self) -> None:
        while self.ipa.count < settings.AUTH_RATE_LIMIT_ACCOUNT_FAILURE_LIMIT:
            self.assertTrue(self._forwarded(self._login()))

    def test_a_guess_sent_as_the_block_ends_does_not_lock(self) -> None:
        for window in (_FAILURE_INTERVAL, settings.AUTH_RATE_LIMIT_ACCOUNT_FAILURE_WINDOW_SECONDS):
            with self.subTest(window=window):
                RateLimitCounter.objects.all().delete()
                # On a whole second, so that Astra records the last failure within FreeIPA's second.
                self.clock.return_value = self.start
                self.ipa = _SimulatedFreeIPA(self.clock)
                for _ in range(5):
                    self._login()

                # Timed from Astra's record of the last failure, when a block of `window` seconds ends.
                self.ipa.wait(window)
                self._expired()
                self._login()

                self.assertLess(self.ipa.highest, _MAX_FAILURES)

    def test_an_owners_typos_during_a_block_do_not_lock(self) -> None:
        cookie = _device_cookie("alice")
        for offset in (1, 30, 59, 74):
            with self.subTest(offset=offset):
                RateLimitCounter.objects.all().delete()
                self.ipa = _SimulatedFreeIPA(self.clock)
                self._reach_the_limit()

                self.ipa.wait(offset)
                for _ in range(3):
                    self._login(cookie)
                # Strangers come back as the block set by their own last failure ends.
                window = settings.AUTH_RATE_LIMIT_ACCOUNT_FAILURE_WINDOW_SECONDS
                self.ipa.wait(max(0.0, window - offset))
                for _ in range(5):
                    self._login()

                self.assertLess(self.ipa.highest, _MAX_FAILURES)

    def test_a_slow_check_that_fails_during_a_block_restarts_it(self) -> None:
        window = settings.AUTH_RATE_LIMIT_ACCOUNT_FAILURE_WINDOW_SECONDS
        calls: list[str] = []

        def first_check_hangs(username: str, password: str) -> MagicMock:
            calls.append(password)
            if len(calls) == 1:
                # While it waits, other requests spend the rest of the budget and set the block.
                for _ in range(settings.AUTH_RATE_LIMIT_ACCOUNT_FAILURE_LIMIT - 1):
                    self._login()
                self.ipa.wait(30)
            return self._kinit(username, password)

        with patch("core.freeipa.auth_backend.get_freeipa_client", side_effect=first_check_hangs):
            self._login()
            # The block set by the others is over; the one the late failure restarted is not.
            self.ipa.wait(window - 10)
            self.assertEqual(self._login(), 429)

    def test_trusted_devices_share_one_failure_per_window_during_a_block(self) -> None:
        first = _device_cookie("alice")
        with patch("django.core.signing.time.time", return_value=time.time() - 60):
            second = _device_cookie("alice")
        self.assertNotEqual(first, second)
        self._reach_the_limit()

        # A correct password uses nothing up.
        self.assertEqual([self._login(first, password="right") for _ in range(3)], [302] * 3)
        self.assertTrue(self._forwarded(self._login(first)))
        self.assertEqual(self._login(second), 429)

        # After a quiet window the owner is back, and so is everyone else.
        self.ipa.wait(settings.AUTH_RATE_LIMIT_ACCOUNT_FAILURE_WINDOW_SECONDS + 1)
        self.assertEqual(self._login(first, password="right"), 302)
        self.assertTrue(self._forwarded(self._login()))

    def test_a_block_set_while_a_strangers_request_is_on_its_way_refuses_it(self) -> None:
        budgets = core.auth_throttle._account_budgets

        def block_first(*args: object, **kwargs: object) -> object:
            # Another request's failure lands after this one was let in but before it is charged.
            claim_once(core.auth_throttle._blocked_key("auth.account_failures", "alice"), ttl_seconds=60)
            return budgets(*args, **kwargs)

        with patch("core.auth_throttle._account_budgets", side_effect=block_first):
            status = self._login()

        self.assertEqual((status, self.ipa.count), (429, 0))

    def test_a_guess_after_a_quiet_window_is_forwarded(self) -> None:
        self._reach_the_limit()
        self.assertEqual(self._login(), 429)

        self.ipa.wait(76)

        self.assertTrue(self._forwarded(self._login()))

    def test_random_schedules_never_lock_and_leave_a_careful_owner_in(self) -> None:
        window = settings.AUTH_RATE_LIMIT_ACCOUNT_FAILURE_WINDOW_SECONDS
        # Mostly quick attempts, with waits around FreeIPA's interval and Astra's window.
        gaps = (0, 0, 0.2, 0.2, 1, 1, 5, 20, 45, 59, 60, 60.5, 61, 74, window, window + 1, 90)
        cookie = _device_cookie("alice")
        # Each actor is (send, whether it comes from the owner's browser).
        actors = (
            (self._login, False),
            (self._login, False),
            (self._login, False),
            (self._expired, False),
            (self._reset_otp, False),
            (self._login, True),
            (self._expired, True),
            (self._reset_otp, True),
        )

        for seed in range(50):
            with self.subTest(seed=seed):
                schedule = random.Random(seed)
                RateLimitCounter.objects.all().delete()
                self.ipa = _SimulatedFreeIPA(self.clock)
                self.ipa.wait(schedule.random())
                owner_failed_at = float("-inf")

                for _ in range(12):
                    self.ipa.wait(schedule.choice(gaps))
                    send, trusted = schedule.choice(actors)
                    sent_at = self.ipa.now
                    if self._forwarded(send(cookie if trusted else None)) and trusted:
                        owner_failed_at = sent_at
                    # Without a typo of their own in the last window, the owner always gets in.
                    if schedule.random() < 0.25 and self.ipa.now - owner_failed_at > window + _LATENCY:
                        self.assertEqual(self._login(cookie, password="right"), 302)

                self.assertLess(self.ipa.highest, _MAX_FAILURES)
