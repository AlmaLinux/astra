"""Each block is logged when it starts and when it ends, and the table that remembers it decides nothing."""

import datetime
import threading
from io import StringIO
from typing import Any, override

from django.conf import settings
from django.core.management import call_command
from django.db import close_old_connections, connection, transaction
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import ThrottleBlock
from core.rate_limit import allow_validation_mail_to, refund_validation_mail_to
from core.tests.test_registration_address_change import _RegistrationTestCase
from core.tests.test_security_log import _IP, _NEW_PASSWORD, AccountLogTestCase, SecurityJournalMixin
from core.tests.test_security_log_counts import FrozenClockMixin
from core.tests.utils_test_data import capture_journal
from core.tokens import make_browser_approval_token, make_password_reset_token

_STRANGER = "203.0.113.9"


class BlockLinesMixin(FrozenClockMixin, SecurityJournalMixin):
    def block_lines(self) -> list[str]:
        """The starts and ends printed since the last call, without what all of them begin with."""
        return [
            line.replace("core.rate_limit: ", "").replace("event=astra.security.", "")
            for line in self.security_lines()
            if ": Block " in line
        ]

    def purge(self) -> list[str]:
        call_command("purge_rate_limit_counters")
        return self.block_lines()


@override_settings(AUTH_RATE_LIMIT_LOGIN_LIMIT=100)
class AccountBlockEndTests(BlockLinesMixin, AccountLogTestCase):
    def _block_alice(self, guesses: int = 4) -> None:
        for _ in range(guesses):
            self.log_in("alice", ip=_STRANGER)

    def _known_browser(self) -> Client:
        owner = Client()
        self.log_in("alice", self.PASSWORD, client=owner, status=302)
        # Signed out, but still known: `logout` would drop every cookie.
        del owner.cookies[settings.SESSION_COOKIE_NAME]
        return owner

    def _link(self) -> dict[str, str]:
        password_date = self.attributes["alice"]["krblastpwdchange"][0]
        return {"token": make_password_reset_token({"u": "alice", "e": "alice@example.org", "lpc": password_date})}

    def _reset(self, *, status: int = 200) -> None:
        self.post(
            "api-password-reset-confirm",
            {"password": _NEW_PASSWORD, "password_confirm": _NEW_PASSWORD},
            query=self._link(),
            status=status,
        )

    def _cleared(
        self, block: str, blocked: str, reason: str, started: str, ended: str, *, ip: str = _IP, level: str = "INFO"
    ) -> str:
        return (
            f"{level} Block cleared auth.block_cleared block={block} blocked={blocked} reason={reason} "
            f"started={started} ended={ended} client_ip={ip} username=alice"
        )

    def test_a_block_that_runs_out_is_logged_once_by_the_hourly_job(self) -> None:
        started, ended = self.until(0), self.until(75)
        self._block_alice()
        self.assertEqual(
            self.block_lines(),
            [
                "WARNING Block started auth.block_started block=account blocked=alice count=4 limit=4 "
                f"until={ended} endpoint=login client_ip={_STRANGER} username=alice"
            ],
        )

        self.advance(74)
        self.assertEqual(self.purge(), [])
        # The job comes later than the end, and is no request, so the address is the one that caused the block.
        self.advance(1000)
        self.assertEqual(self.purge(), [self._cleared("account", "alice", "expired", started, ended, ip=_STRANGER)])
        self.assertEqual(self.purge(), [])

    def test_a_block_on_an_address_of_nobody_ends_as_one(self) -> None:
        started, ended = self.until(0), self.until(75)
        for _ in range(4):
            self.log_in("Nobody@example.org")
        self.block_lines()
        self.advance(75)

        self.assertEqual(
            self.purge(),
            [
                "INFO Block cleared auth.block_cleared block=account blocked=nobody@example.org reason=expired "
                f"started={started} ended={ended} resolved=no client_ip={_IP} username=nobody@example.org"
            ],
        )

    @override_settings(AUTH_RATE_LIMIT_ACCOUNT_DAILY_FAILURE_LIMIT=4)
    def test_a_login_ends_the_daily_block_only(self) -> None:
        owner = self._known_browser()
        self.block_lines()
        started, short_end = self.until(0), self.until(75)
        self._block_alice()
        self.assertEqual(len(self.block_lines()), 2)
        self.advance(3000)

        self.post("login", {"username": "alice@example.org", "password": self.PASSWORD}, client=owner, status=302)

        self.assertEqual(
            self.block_lines(),
            [f"{self._cleared('account_day', 'alice', 'login', started, self.until(0))} typed=alice@example.org"],
        )
        self.assertEqual(self.purge(), [self._cleared("account", "alice", "expired", started, short_end, ip=_STRANGER)])

    @override_settings(AUTH_RATE_LIMIT_ACCOUNT_DAILY_FAILURE_LIMIT=4, AUTH_RATE_LIMIT_LOGIN_LIMIT=4)
    def test_a_reset_ends_every_block_of_the_account(self) -> None:
        owner = self._known_browser()
        started, short_end = self.until(0), self.until(75)
        for _ in range(3):
            self.post("api-password-reset-request", {"username_or_email": "alice"})
        self._block_alice()
        self.advance(75)
        # The owner's browser gets past the daily block, until its address has no attempts left.
        login_started = self.until(0)
        self.sign_in_error = RuntimeError("down")
        for status in (200, 200, 200, 200, 429):
            self.log_in("alice", client=owner, status=status)
        self.assertEqual(
            [line.split()[4] for line in self.block_lines()],
            ["block=password_reset_target", "block=account", "block=account_day", "block=login"],
        )
        self.sign_in_error = None
        self.advance(10)

        self._reset()

        now = self.until(0)
        self.assertEqual(
            self.block_lines(),
            [
                # Nobody had noticed its end yet.
                self._cleared("account", "alice", "expired", started, short_end, ip=_STRANGER),
                self._cleared("account_day", "alice", "reset", started, now),
                self._cleared("login", f"{_IP},alice", "reset", login_started, now),
                self._cleared("password_reset_target", "alice", "password_replaced", started, now),
            ],
        )
        self.log_in("alice", self.PASSWORD, ip="203.0.113.10", status=302)

    def test_a_reset_that_fails_ends_only_the_wait_for_another_mail(self) -> None:
        started = self.until(0)
        for _ in range(3):
            self.post("api-password-reset-request", {"username_or_email": "alice"})
        self._block_alice()
        self.block_lines()
        self.advance(5)
        self.change_password.side_effect = RuntimeError("boom")

        self._reset(status=400)

        self.assertEqual(
            self.block_lines(),
            [self._cleared("password_reset_target", "alice", "password_replaced", started, self.until(0))],
        )

    @override_settings(AUTH_RATE_LIMIT_LOGIN_LIMIT=1)
    def test_an_approval_ends_the_block_on_this_address_for_the_account(self) -> None:
        started = self.until(0)
        self.log_in("alice")
        self.log_in("alice", status=429)
        self.block_lines()
        self.advance(5)

        token = make_browser_approval_token({"u": "alice", "e": "alice@example.org", "lpc": "1"})
        self.post("api-browser-approval-confirm", {}, query={"token": token})

        self.assertEqual(
            self.block_lines(), [self._cleared("login", f"{_IP},alice", "approval", started, self.until(0))]
        )

    def _run_command(self, name: str) -> str:
        output = StringIO()
        call_command("clear_login_block", name, stdout=output)
        return output.getvalue()

    @override_settings(AUTH_RATE_LIMIT_ACCOUNT_DAILY_FAILURE_LIMIT=4)
    def test_an_administrator_ends_the_blocks_of_an_account(self) -> None:
        started = self.until(0)
        self._block_alice()
        self.block_lines()
        self.advance(5)

        self.assertIn("Login block cleared for alice", self._run_command("Alice"))

        # A command has no client address.
        self.assertEqual(
            self.block_lines(),
            [
                self._cleared(block, "alice", "admin", started, self.until(0), ip="-", level="WARNING")
                for block in ("account", "account_day")
            ],
        )
        self.log_in("alice", self.PASSWORD, ip=_STRANGER, status=302)
        self.assertEqual(self.purge(), [])

    def test_the_command_says_when_there_was_no_block(self) -> None:
        self._block_alice(3)

        self.assertIn("alice had no login block", self._run_command("alice"))

        self.assertEqual(self.block_lines(), [])
        # The wrong passwords so far are forgotten all the same.
        self.log_in("alice", ip=_STRANGER)
        self.assertIn(" account=1/4 ", "".join(self.security_lines()))

    def test_without_a_block_nothing_ends(self) -> None:
        self._block_alice(3)
        self.log_in("alice", self.PASSWORD, status=302)
        self._reset()
        token = make_browser_approval_token(
            {"u": "alice", "e": "alice@example.org", "lpc": self.attributes["alice"]["krblastpwdchange"][0]}
        )
        self.post("api-browser-approval-confirm", {}, query={"token": token})
        self.advance(100_000)

        self.assertEqual(self.purge(), [])

    def test_a_block_that_ran_out_and_came_back_before_the_job_has_two_ends(self) -> None:
        spans = []
        for _ in range(2):
            spans.append((self.until(0), self.until(75)))
            self._block_alice()
            self.advance(100)
        self.assertEqual(len(self.block_lines()), 2)

        self.assertEqual(
            self.purge(),
            [self._cleared("account", "alice", "expired", started, ended, ip=_STRANGER) for started, ended in spans],
        )

    def test_a_guess_during_the_short_block_moves_its_end(self) -> None:
        owner = self._known_browser()
        started = self.until(0)
        self._block_alice()
        self.advance(60)
        ended = self.until(75)
        self.log_in("alice", client=owner)
        self.assertEqual([line.split()[4] for line in self.block_lines()], ["block=account", "block=device"])
        # Past the end that the start announced.
        self.advance(20)
        self.assertEqual(self.purge(), [])
        self.advance(60)

        self.assertIn(self._cleared("account", "alice", "expired", started, ended, ip=_STRANGER), self.purge())


@override_settings(AUTH_RATE_LIMIT_VALIDATION_MAIL_LIMIT=1)
class OneBlockAWindowTests(BlockLinesMixin, TestCase):
    def _ask(self) -> bool:
        return allow_validation_mail_to("new@example.org", group="auth", username="alice")

    def test_a_charge_taken_back_starts_no_second_block(self) -> None:
        self.assertEqual([self._ask(), self._ask()], [True, False])
        refund_validation_mail_to("new@example.org")

        self.assertFalse(self._ask())

        self.assertEqual([line.split()[2] for line in self.block_lines()], ["started"])
        self.advance(3600)
        self.assertEqual([line.split()[2] for line in self.purge()], ["cleared"])


@override_settings(TRUSTED_PROXY_HOPS=0, AUTH_RATE_LIMIT_REGISTRATION_RESEND_LIMIT=1)
class RegistrationBlockEndTests(BlockLinesMixin, _RegistrationTestCase):
    def test_registering_a_name_again_ends_the_block_on_its_resends(self) -> None:
        client = Client(REMOTE_ADDR=_STRANGER)
        self._register(client)
        started = self.until(0)
        for _ in range(2):
            self._resend(client)
        self.assertEqual([line.split()[4] for line in self.block_lines()], ["block=registration_resend_long"])
        self.ipa.stage.clear()
        self.advance(5)

        self._register(Client(REMOTE_ADDR=_IP))

        self.assertEqual(
            self.block_lines(),
            [
                "INFO Block cleared registration.block_cleared block=registration_resend_long blocked=maxi-hohenstein "
                f"reason=new_registration started={started} ended={self.until(0)} client_ip={_IP} username=maxi-hohenstein"
            ],
        )


class TableDecidesNothingTests(BlockLinesMixin, AccountLogTestCase):
    def _statuses(self) -> list[int]:
        """An account attacked until it is blocked, and then recovered."""
        sent: list[tuple[str, dict[str, str]]] = [
            *[("login", {"username": "alice", "password": "guess-Passw0rd"})] * 6,
            *[("api-password-reset-request", {"username_or_email": "alice"})] * 4,
        ]
        statuses = [self._send(route, data) for route, data in sent]
        self.advance(80)
        token = make_password_reset_token({"u": "alice", "e": "alice@example.org", "lpc": "1"})
        statuses.append(
            self._send(
                "api-password-reset-confirm",
                {"password": _NEW_PASSWORD, "password_confirm": _NEW_PASSWORD},
                query=f"?token={token}",
            )
        )
        return [*statuses, self._send("login", {"username": "alice", "password": self.PASSWORD})]

    def _send(self, route: str, data: dict[str, str], *, query: str = "") -> int:
        return Client().post(reverse(route) + query, data, REMOTE_ADDR=_IP).status_code

    def test_emptying_the_table_lifts_no_block(self) -> None:
        for _ in range(4):
            self.log_in("alice")
        ThrottleBlock.objects.all().delete()

        self.log_in("alice", self.PASSWORD, status=429)

    def test_a_row_left_over_refuses_nobody(self) -> None:
        for block, blocked in (("account", "alice"), ("account_day", "alice"), ("client", _IP), ("login", f"{_IP},alice")):
            ThrottleBlock.objects.create(
                group="auth",
                block=block,
                blocked=blocked,
                client_ip=_IP,
                username="alice",
                endpoint="login",
                started_at=self.now,
                ends_at=self.now + datetime.timedelta(days=1),
            )

        self.log_in("alice", self.PASSWORD, status=302)

    def test_a_broken_table_changes_no_answer(self) -> None:
        expected = [*[200] * 4, 429, 429, *[200] * 4, 200, 302]
        self.assertEqual(self._statuses(), expected)
        self.start_over()
        self.attributes["alice"]["krblastpwdchange"] = ["1"]
        with connection.cursor() as cursor:
            cursor.execute(f"ALTER TABLE {ThrottleBlock._meta.db_table} RENAME TO gone")

        self.assertEqual(self._statuses(), expected)

        # The start is still known, and what went wrong too.
        self.assertEqual(
            [line.split()[4] for line in self.block_lines()], ["block=account", "block=password_reset_target"]
        )
        errors = {record.getMessage() for record in self.records if record.levelname == "ERROR"}
        self.assertEqual(errors, {"The table of throttle blocks could not be used"})
        # The job does the rest of its work.
        self.advance(100_000)
        call_command("purge_rate_limit_counters")
        with connection.cursor() as cursor:
            cursor.execute(f"ALTER TABLE gone RENAME TO {ThrottleBlock._meta.db_table}")


class TwoJobsAtOnceTests(TransactionTestCase):
    @override
    def setUp(self) -> None:
        super().setUp()
        self.lines = capture_journal(self)

    def _cleared(self) -> list[str]:
        return [line for line in self.lines() if "Block cleared" in line]

    def test_a_second_job_passes_over_the_rows_of_the_first(self) -> None:
        now = timezone.now()
        common: dict[str, Any] = {
            "group": "auth", "block": "account", "client_ip": _IP, "username": "alice", "endpoint": "login",
            "started_at": now - datetime.timedelta(hours=2), "ends_at": now - datetime.timedelta(hours=1),
        }  # fmt: skip
        for blocked in ("alice", "bob"):
            ThrottleBlock.objects.create(blocked=blocked, **common)

        def other_job() -> None:
            try:
                call_command("purge_rate_limit_counters")
            finally:
                close_old_connections()
                connection.close()

        with transaction.atomic():
            # As the first job does before it deletes and logs the row.
            ThrottleBlock.objects.select_for_update().get(blocked="alice")
            thread = threading.Thread(target=other_job)
            thread.start()
            thread.join(timeout=10)
            self.assertFalse(thread.is_alive(), "waited for the other job")

        self.assertEqual([" blocked=bob " in line for line in self._cleared()], [True])
        self.assertEqual(list(ThrottleBlock.objects.values_list("blocked", flat=True)), ["alice"])
