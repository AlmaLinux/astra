from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.conf import settings
from django.http import HttpResponse
from django.test import Client, TestCase
from django.test.utils import override_settings
from django.urls import reverse
from django.utils import timezone
from python_freeipa import exceptions

from core.auth_throttle import device_cookie_name, set_device_cookie
from core.freeipa.user import FreeIPAUser
from core.tests.utils_test_data import patch_freeipa_users

_CURRENT_PASSWORD_CHANGE = "20260101000000Z"


def _wrong_password() -> Mock:
    return patch(
        "core.freeipa.auth_backend.get_freeipa_client",
        autospec=True,
        side_effect=exceptions.InvalidSessionPassword("bad", 401),
    )


def _device_cookie(uid: str, last_password_change: str = _CURRENT_PASSWORD_CHANGE) -> str:
    response = HttpResponse()
    set_device_cookie(response, FreeIPAUser(uid, {"krblastpwdchange": [last_password_change]}))
    return response.cookies[device_cookie_name(uid)].value


# The per-(client, uid) attempt limit is raised out of the way so the new budgets are what trips.
@override_settings(
    TRUSTED_PROXY_HOPS=0,
    AUTH_RATE_LIMIT_LOGIN_LIMIT=100,
    AUTH_RATE_LIMIT_CLIENT_FAILURE_LIMIT=4,
    AUTH_RATE_LIMIT_ACCOUNT_FAILURE_LIMIT=3,
)
class PasswordGuessBudgetTests(TestCase):
    def _login(self, username: str, *, ip: str = "198.51.100.1", cookies: dict[str, str] | None = None) -> int:
        client = Client()
        for name, value in (cookies or {}).items():
            client.cookies[name] = value
        return client.post(
            reverse("login"), data={"username": username, "password": "guess"}, REMOTE_ADDR=ip
        ).status_code

    def test_one_client_cannot_spray_wrong_passwords_across_usernames(self) -> None:
        with _wrong_password() as freeipa_login:
            statuses = [self._login(f"user{index}") for index in range(6)]

        self.assertEqual(statuses, [200, 200, 200, 200, 429, 429])
        self.assertEqual(freeipa_login.call_count, 4)

    @override_settings(AUTH_RATE_LIMIT_CLIENT_NETWORK_FAILURE_LIMIT=10)
    def test_one_ipv6_site_cannot_sustain_blocks_by_rotating_its_64s(self) -> None:
        # Each /64 stays far below its own budget; a /48 holds 65,536 of them.
        with _wrong_password() as freeipa_login:
            statuses = [self._login(f"user{index}", ip=f"2001:db8:1:{index}::1") for index in range(1, 13)]
            other_site = self._login("user99", ip="2001:db8:2:1::1")

        self.assertEqual(statuses, [200] * 10 + [429, 429])
        self.assertEqual(freeipa_login.call_count, 11)
        self.assertEqual(other_site, 200)

    def test_unresolvable_email_lookups_count_against_the_client_budget(self) -> None:
        with (
            patch("core.auth_throttle.FreeIPAUser.find_by_email", autospec=True, return_value=None) as find_by_email,
            _wrong_password(),
        ):
            statuses = [self._login(f"nobody{index}@example.org") for index in range(6)]

        self.assertEqual(statuses[-1], 429)
        self.assertEqual(find_by_email.call_count, 4)

    def test_many_clients_cannot_lock_one_account(self) -> None:
        # FreeIPA locks at the 6th failure inside its window; Astra must stop forwarding before then.
        with _wrong_password() as freeipa_login:
            statuses = [self._login("alice", ip=f"198.51.100.{index}") for index in range(1, 6)]

        self.assertEqual(statuses, [200, 200, 200, 429, 429])
        self.assertEqual(freeipa_login.call_count, 3)

    def test_guesses_in_flight_together_cannot_exceed_the_account_budget(self) -> None:
        # Each FreeIPA check starts the next client's login while it is still unanswered, so every
        # later request sees only what was charged before the first answer came back.
        attempts: list[int] = []

        def slow_wrong_password(*args: object, **kwargs: object) -> None:
            attempts.append(len(attempts))
            if len(attempts) < 6:
                self._login("alice", ip=f"198.51.100.{len(attempts) + 1}")
            raise exceptions.InvalidSessionPassword("bad", 401)

        with patch("core.freeipa.auth_backend.get_freeipa_client", autospec=True, side_effect=slow_wrong_password):
            self._login("alice", ip="198.51.100.1")

        self.assertEqual(len(attempts), settings.AUTH_RATE_LIMIT_ACCOUNT_FAILURE_LIMIT)

    @override_settings(FREEIPA_SERVICE_USER="bind-astra")
    def test_the_service_account_is_never_sent_a_password(self) -> None:
        with _wrong_password() as freeipa_login:
            status = self._login("bind-astra")

        self.assertEqual(status, 200)
        freeipa_login.assert_not_called()

    @override_settings(FREEIPA_SERVICE_USER="admin", DEBUG=True)
    def test_the_dev_service_account_can_still_log_in_under_debug(self) -> None:
        with _wrong_password() as freeipa_login:
            status = self._login("admin")

        self.assertEqual(status, 200)
        freeipa_login.assert_called_once()

    def test_the_block_outlasts_the_failure_window_by_freeipas_interval(self) -> None:
        # FreeIPA's failure count only resets after a quiet interval, so a fixed window that merely
        # rolls over would let an attacker pace 3 guesses per window and still reach the lockout.
        start = timezone.now()
        window = settings.AUTH_RATE_LIMIT_ACCOUNT_FAILURE_WINDOW_SECONDS
        with _wrong_password(), patch("core.rate_limit.timezone.now") as now:
            now.return_value = start
            for index in range(1, 3):
                self._login("alice", ip=f"198.51.100.{index}")
            now.return_value = start + timedelta(seconds=window - 1)
            self._login("alice", ip="198.51.100.3")
            # The first window has rolled over, but the last failure was only 2s ago.
            now.return_value = start + timedelta(seconds=window + 1)
            still_blocked = self._login("alice", ip="198.51.100.9")
            now.return_value = start + timedelta(seconds=2 * window)
            reopened = self._login("alice", ip="198.51.100.10")

        self.assertEqual((still_blocked, reopened), (429, 200))

    def test_failures_straddling_the_window_boundary_still_stay_under_freeipas_lockout(self) -> None:
        # FreeIPA counts failures in a window that slides with each one, so Astra's must too:
        # a counter that resets 60s after the first failure admits a full budget again right after.
        start = timezone.now()
        reached_freeipa: list[float] = []
        with patch("core.rate_limit.timezone.now") as now:

            def record_attempt(*args: object, **kwargs: object) -> None:
                reached_freeipa.append((now.return_value - start).total_seconds())
                raise exceptions.InvalidSessionPassword("bad", 401)

            with patch("core.freeipa.auth_backend.get_freeipa_client", autospec=True, side_effect=record_attempt):
                for index, offset in enumerate((0, 59, 61, 62, 63, 64)):
                    now.return_value = start + timedelta(seconds=offset)
                    self._login("alice", ip=f"198.51.100.{index + 1}")

                limit = settings.AUTH_RATE_LIMIT_ACCOUNT_FAILURE_LIMIT
                for first in reached_freeipa:
                    in_span = [t for t in reached_freeipa if first <= t < first + 60]
                    self.assertLessEqual(len(in_span), limit, msg=reached_freeipa)

                # A quiet window after the last failure FreeIPA has forgotten them, and so has Astra.
                window = settings.AUTH_RATE_LIMIT_ACCOUNT_FAILURE_WINDOW_SECONDS
                now.return_value = start + timedelta(seconds=reached_freeipa[-1] + window + 1)
                reached_freeipa.clear()
                self._login("alice", ip="198.51.100.50")
                self.assertEqual(len(reached_freeipa), 1)

    def test_successful_logins_do_not_consume_the_account_budget(self) -> None:
        user_data = {"uid": ["alice"], "krblastpwdchange": [_CURRENT_PASSWORD_CHANGE]}
        with (
            patch("core.freeipa.auth_backend.get_freeipa_client", autospec=True),
            patch("core.freeipa.user.FreeIPAUser._fetch_full_user", autospec=True, return_value=user_data),
            patch_freeipa_users(FreeIPAUser("alice", user_data)),
        ):
            statuses = [self._login("alice") for _ in range(5)]
        self.assertEqual(statuses, [302] * 5)

        with _wrong_password() as freeipa_login:
            self.assertEqual(self._login("alice"), 200)
        freeipa_login.assert_called_once()

    def test_an_expired_password_is_not_counted_as_a_guess(self) -> None:
        for error in (exceptions.PasswordExpired("expired", 401),):
            with (
                self.subTest(error=type(error).__name__),
                patch("core.freeipa.auth_backend.get_freeipa_client", autospec=True, side_effect=error),
            ):
                statuses = [self._login("alice", ip=f"198.51.100.{index}") for index in range(1, 6)]
            self.assertNotIn(429, statuses)

    def test_a_valid_device_cookie_bypasses_the_account_block_but_not_forged_ones(self) -> None:
        with _wrong_password() as freeipa_login:
            for index in range(1, 4):
                self._login("alice", ip=f"198.51.100.{index}")
            self.assertEqual(self._login("alice", ip="198.51.100.20"), 429)
            self.assertEqual(freeipa_login.call_count, 3)

            with patch(
                "core.auth_throttle.FreeIPAUser.get",
                autospec=True,
                return_value=SimpleNamespace(last_password_change=_CURRENT_PASSWORD_CHANGE),
            ):
                name = device_cookie_name("alice")
                owner = self._login("alice", ip="198.51.100.21", cookies={name: _device_cookie("alice")})
                other_account = self._login("alice", ip="198.51.100.22", cookies={name: _device_cookie("bob")})
                tampered = self._login("alice", ip="198.51.100.23", cookies={name: _device_cookie("alice")[:-2] + "xx"})
                # A password change since the cookie was issued revokes it.
                stale = self._login(
                    "alice", ip="198.51.100.24", cookies={name: _device_cookie("alice", "20250101000000Z")}
                )

        self.assertEqual((owner, other_account, tampered, stale), (200, 429, 429, 429))
        self.assertEqual(freeipa_login.call_count, 4)

    @override_settings(AUTH_RATE_LIMIT_ACCOUNT_DAILY_FAILURE_LIMIT=6)
    def test_slow_guessing_that_stays_under_the_per_minute_budget_trips_the_daily_cap(self) -> None:
        start = timezone.now()
        cookies = {device_cookie_name("alice"): _device_cookie("alice")}
        with (
            _wrong_password() as freeipa_login,
            patch("core.rate_limit.timezone.now") as now,
            patch(
                "core.auth_throttle.FreeIPAUser.get",
                autospec=True,
                return_value=SimpleNamespace(last_password_change=_CURRENT_PASSWORD_CHANGE),
            ),
            self.assertLogs("core.auth_throttle", level="WARNING") as logs,
        ):
            # Two bursts of 3, two minutes apart: the per-minute budget never holds them for long.
            for burst in range(2):
                now.return_value = start + timedelta(seconds=120 * burst)
                for index in range(1, 4):
                    self._login("alice", ip=f"198.51.100.{burst * 3 + index}")
            guesses_before = freeipa_login.call_count

            now.return_value = start + timedelta(seconds=300)
            stranger = self._login("alice", ip="198.51.100.50")
            owner = self._login("alice", ip="198.51.100.51", cookies=cookies)
            guesses_by_stranger = freeipa_login.call_count - guesses_before - 1

            # The block lasts a full window from the failure that tripped it.
            now.return_value = start + timedelta(seconds=120 + 24 * 60 * 60 - 1)
            still_blocked = self._login("alice", ip="198.51.100.52")
            now.return_value = start + timedelta(seconds=120 + 24 * 60 * 60 + 1)
            reopened = self._login("alice", ip="198.51.100.53")

        self.assertEqual(guesses_before, 6)
        self.assertEqual((stranger, guesses_by_stranger), (429, 0))
        self.assertEqual(owner, 200)
        self.assertEqual(still_blocked, 429)
        self.assertEqual(reopened, 200)
        daily = [r.levelname for r in logs.records if r.event == "astra.security.auth.account_daily_budget_exhausted"]
        # Once per window, and an error: the account's owner is being kept out.
        self.assertEqual(daily, ["ERROR"])

    def test_a_device_cookie_gets_one_failure_past_the_account_block(self) -> None:
        # A stolen cookie must not let guesses through without limit either.
        cookies = {device_cookie_name("alice"): _device_cookie("alice")}
        with (
            _wrong_password() as freeipa_login,
            patch(
                "core.auth_throttle.FreeIPAUser.get",
                autospec=True,
                return_value=SimpleNamespace(last_password_change=_CURRENT_PASSWORD_CHANGE),
            ),
        ):
            statuses = [self._login("alice", ip=f"198.51.100.{index}", cookies=cookies) for index in range(1, 6)]

        self.assertEqual(statuses, [200, 200, 200, 200, 429])
        self.assertEqual(freeipa_login.call_count, 4)

    def test_successful_login_issues_a_device_cookie_bound_to_the_password_change(self) -> None:
        user_data = {"uid": ["alice"], "krblastpwdchange": [_CURRENT_PASSWORD_CHANGE]}
        with (
            patch("core.freeipa.auth_backend.get_freeipa_client", autospec=True),
            patch("core.freeipa.user.FreeIPAUser._fetch_full_user", autospec=True, return_value=user_data),
            patch_freeipa_users(FreeIPAUser("alice", user_data)),
        ):
            response = Client().post(reverse("login"), data={"username": "alice", "password": "pw"})

        self.assertEqual(response.status_code, 302)
        self.assertIn(device_cookie_name("alice"), response.cookies)
        cookie = response.cookies[device_cookie_name("alice")]
        self.assertTrue(cookie["httponly"])
        self.assertEqual(cookie["max-age"], 90 * 24 * 60 * 60)

    def test_tripping_a_budget_emits_one_structured_alert(self) -> None:
        with _wrong_password(), self.assertLogs("core.auth_throttle", level="WARNING") as logs:
            for index in range(1, 7):
                self._login("alice", ip=f"198.51.100.{index}")
            for index in range(10):
                self._login(f"user{index}", ip="203.0.113.5")

        events = [(getattr(record, "event", ""), record.levelname) for record in logs.records]
        # Ordinary typos trip these two, so they stay warnings.
        self.assertEqual(events.count(("astra.security.auth.account_budget_exhausted", "WARNING")), 1)
        self.assertEqual(events.count(("astra.security.auth.client_budget_exhausted", "WARNING")), 1)
        self.assertNotIn("ERROR", [level for _, level in events])
        # The journal prints only the message, so it has to tell the budgets apart.
        for record in logs.records:
            self.assertIn(record.event, record.getMessage())

    def test_password_change_failures_share_the_account_budget(self) -> None:
        new_password = "N3w-Correct-Horse-Battery"
        with (
            patch("core.views_auth.build_freeipa_client", autospec=True) as build_client,
            patch("core.forms_security.password_min_length", autospec=True, return_value=None),
            _wrong_password() as freeipa_login,
        ):
            build_client.return_value.change_password.side_effect = exceptions.PWChangeInvalidPassword("bad", 400)
            for index in range(1, 4):
                Client().post(
                    reverse("api-password-expired"),
                    data={
                        "username": "alice",
                        "current_password": "guess",
                        "new_password": new_password,
                        "confirm_new_password": new_password,
                    },
                    REMOTE_ADDR=f"198.51.100.{index}",
                )
            blocked = self._login("alice", ip="198.51.100.9")

        self.assertEqual(blocked, 429)
        freeipa_login.assert_not_called()
