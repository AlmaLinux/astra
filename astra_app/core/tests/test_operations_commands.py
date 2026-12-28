import datetime
from io import StringIO
from typing import override
from unittest.mock import Mock, call, patch

import requests
from django.conf import settings
from django.contrib.sessions.models import Session
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone
from post_office.models import STATUS as PostOfficeStatus
from post_office.models import Email

from core import mail_runs
from core import signals as astra_signals
from core.elections_services import close_tally
from core.elections_services.ballots import election_quorum_status
from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser
from core.mail_runner import process_mail_runs
from core.membership_notes import CUSTOS
from core.mirror_membership_validation import ValidationOutcome
from core.models import (
    AccountInvitation,
    AuditLogEntry,
    Candidate,
    Election,
    ElectionRoll,
    MailRunKind,
    Membership,
    MembershipRequest,
    MembershipType,
    MirrorMembershipValidation,
    VotingCredential,
)
from core.tests.utils_test_data import (
    FAR_FUTURE,
    ensure_core_categories,
    ensure_membership_type,
    patch_election_groups,
)


class OperationsFailureIsolationTests(TestCase):
    def test_a_failing_job_does_not_stop_the_others(self) -> None:
        for operations_command in ("operations_daily", "operations_hourly", "operations_weekly"):
            with self.subTest(operations_command=operations_command):
                ran: list[str] = []

                def _run(command_name: str, *, _ran: list[str] = ran, **_kwargs) -> None:
                    _ran.append(command_name)
                    if len(_ran) == 1:
                        raise RuntimeError("FreeIPA is down")

                with (
                    patch("core.operations.call_command", side_effect=_run),
                    self.assertLogs("core.operations", level="ERROR"),
                    self.assertRaises(CommandError) as raised,
                ):
                    call_command(operations_command)

                # The run as a whole still fails, so the scheduler notices which job broke.
                self.assertIn(ran[0], str(raised.exception))
                self.assertGreater(len(ran), 1)
                with patch("core.operations.call_command") as all_jobs:
                    call_command(operations_command)
                self.assertEqual(ran, [job.args[0] for job in all_jobs.mock_calls])


class OperationsDailyCommandTests(TestCase):
    def test_command_runs_daily_jobs(self) -> None:
        with (
            patch("core.operations.call_command") as cc,
            self.assertLogs("core.management.commands.operations_daily", level="INFO") as logs,
        ):
            call_command("operations_daily")

        self.assertEqual(
            cc.mock_calls,
            [
                call("sponsorship_invoice_payment_details_check", dry_run=False),
                call("membership_expired_cleanup", force=False, dry_run=False),
                call("membership_expiration_notifications", force=False, dry_run=False),
                call("freeipa_membership_reconcile", report=True, dry_run=False),
                call("freeipa_team_leads_sync", dry_run=False),
                call("selfservice_lifecycle_cleanup", dry_run=False),
                call("account_invitations_refresh", dry_run=False),
                call("send_mail_attachments_cleanup", dry_run=False),
                call("disposable_email_domains_refresh", dry_run=False),
                call("clearsessions"),
                call("cleanup_mail", days=500),
                call("cleanup_mail_runs", days=500),
            ],
        )
        self.assertTrue(
            any("operations_daily" in line for line in logs.output),
            f"Expected daily operations logs, got: {logs.output}",
        )

    def test_force_is_passed_through(self) -> None:
        with patch(
            "core.operations.call_command",
        ) as cc:
            call_command("operations_daily", "--force")

        self.assertEqual(
            cc.mock_calls,
            [
                call("sponsorship_invoice_payment_details_check", dry_run=False),
                call("membership_expired_cleanup", force=True, dry_run=False),
                call("membership_expiration_notifications", force=True, dry_run=False),
                call("freeipa_membership_reconcile", report=True, dry_run=False),
                call("freeipa_team_leads_sync", dry_run=False),
                call("selfservice_lifecycle_cleanup", dry_run=False),
                call("account_invitations_refresh", dry_run=False),
                call("send_mail_attachments_cleanup", dry_run=False),
                call("disposable_email_domains_refresh", dry_run=False),
                call("clearsessions"),
                call("cleanup_mail", days=500),
                call("cleanup_mail_runs", days=500),
            ],
        )

    def test_dry_run_is_passed_through(self) -> None:
        with patch(
            "core.operations.call_command",
        ) as cc:
            call_command("operations_daily", "--dry-run")

        self.assertEqual(
            cc.mock_calls,
            [
                call("sponsorship_invoice_payment_details_check", dry_run=True),
                call("membership_expired_cleanup", force=False, dry_run=True),
                call("membership_expiration_notifications", force=False, dry_run=True),
                call("freeipa_membership_reconcile", report=True, dry_run=True),
                call("freeipa_team_leads_sync", dry_run=True),
                call("selfservice_lifecycle_cleanup", dry_run=True),
                call("account_invitations_refresh", dry_run=True),
                call("send_mail_attachments_cleanup", dry_run=True),
                call("disposable_email_domains_refresh", dry_run=True),
                # clearsessions and cleanup_mail have no dry-run mode, so they are skipped.
            ],
        )

    @override_settings(MAIL_RETENTION_DAYS=700)
    def test_mail_retention_comes_from_the_setting(self) -> None:
        with patch("core.operations.call_command") as cc:
            call_command("operations_daily")

        self.assertIn(call("cleanup_mail", days=700), cc.mock_calls)
        self.assertIn(call("cleanup_mail_runs", days=700), cc.mock_calls)

    def test_dry_run_leaves_invitations_and_signals_alone(self) -> None:
        invitation = AccountInvitation.objects.create(email="pending@example.com", invited_by_username="committee")

        with (
            patch("core.freeipa.user.FreeIPAUser.find_usernames_by_email", return_value=["pendinguser"]),
            patch("core.freeipa.user.FreeIPAUser.get_many", return_value={"pendinguser": object()}),
            patch.object(astra_signals.account_invitation_accepted, "send", autospec=True) as send_mock,
            self.captureOnCommitCallbacks(execute=True),
        ):
            call_command("account_invitations_refresh", "--dry-run")
            self.assertIsNone(AccountInvitation.objects.get(pk=invitation.pk).accepted_at)
            send_mock.assert_not_called()

            call_command("account_invitations_refresh")

        invitation.refresh_from_db()
        self.assertIsNotNone(invitation.accepted_at)
        send_mock.assert_called_once()

    def test_failed_invitation_refresh_fails_the_command(self) -> None:
        AccountInvitation.objects.create(email="pending@example.com", invited_by_username="committee")
        client = Mock()
        client.user_find.side_effect = requests.exceptions.Timeout("read timed out")

        with (
            patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True, return_value=client),
            self.assertRaises(CommandError),
        ):
            call_command("account_invitations_refresh")

    def test_housekeeping_removes_expired_sessions_and_old_mail_only(self) -> None:
        now = timezone.now()
        Session.objects.create(session_key="expired", session_data="x", expire_date=now - datetime.timedelta(days=1))
        Session.objects.create(session_key="live", session_data="x", expire_date=now + datetime.timedelta(days=1))
        old_mail = Email.objects.create(from_email="a@example.com", to=["b@example.com"], status=PostOfficeStatus.sent)
        recent_mail = Email.objects.create(
            from_email="a@example.com", to=["b@example.com"], status=PostOfficeStatus.sent
        )
        Email.objects.filter(pk=old_mail.pk).update(created=now - datetime.timedelta(days=501))
        Email.objects.filter(pk=recent_mail.pk).update(created=now - datetime.timedelta(days=499))

        real_call_command = call_command

        def _only_housekeeping(command_name: str, **kwargs: object) -> None:
            if command_name in {"clearsessions", "cleanup_mail"}:
                real_call_command(command_name, **kwargs)

        with patch("core.operations.call_command", side_effect=_only_housekeeping):
            call_command("operations_daily")

        self.assertEqual(list(Session.objects.values_list("session_key", flat=True)), ["live"])
        self.assertEqual(list(Email.objects.values_list("pk", flat=True)), [recent_mail.pk])


class OperationsWeeklyCommandTests(TestCase):
    def test_command_runs_weekly_jobs(self) -> None:
        with (
            patch("core.operations.call_command") as cc,
            self.assertLogs("core.management.commands.operations_weekly", level="INFO") as logs,
        ):
            call_command("operations_weekly")

        self.assertEqual(
            cc.mock_calls,
            [
                call("membership_pending_requests", dry_run=False),
                call("membership_embargoed_members", force=False, dry_run=False),
                call("sponsorship_renewals_pending", dry_run=False),
            ],
        )
        self.assertTrue(
            any("operations_weekly" in line for line in logs.output),
            f"Expected weekly operations logs, got: {logs.output}",
        )

    def test_force_is_passed_through(self) -> None:
        with patch(
            "core.operations.call_command",
        ) as cc:
            call_command("operations_weekly", "--force")

        self.assertEqual(
            cc.mock_calls,
            [
                call("membership_pending_requests", dry_run=False),
                call("membership_embargoed_members", force=True, dry_run=False),
                call("sponsorship_renewals_pending", dry_run=False),
            ],
        )

    def test_dry_run_is_passed_through(self) -> None:
        with patch(
            "core.operations.call_command",
        ) as cc:
            call_command("operations_weekly", "--dry-run")

        self.assertEqual(
            cc.mock_calls,
            [
                call("membership_pending_requests", dry_run=True),
                call("membership_embargoed_members", force=False, dry_run=True),
                call("sponsorship_renewals_pending", dry_run=True),
            ],
        )


class OperationsHourlyCommandTests(TestCase):
    @override
    def setUp(self) -> None:
        # The hourly run sweeps stage users; there are none here.
        client = Mock()
        client.stageuser_find.return_value = {"result": []}
        patcher = patch("core.freeipa.stageuser.FreeIPAUser.get_client", autospec=True, return_value=client)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_election_lifecycle_automation_reports_due_start_schedule(self) -> None:
        scheduled_for = timezone.now() - datetime.timedelta(hours=1)
        Election.objects.create(
            name="Scheduled diagnostic",
            description="",
            start_datetime=scheduled_for,
            end_datetime=scheduled_for + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.draft,
            auto_start_enabled=True,
        )
        output = StringIO()

        call_command("election_lifecycle_automation", "--dry-run", verbosity=3, stdout=output)

        # A dry run only says what it would do.
        self.assertIn(f"scheduled start: {scheduled_for.isoformat()}; would start.", output.getvalue())

    def test_a_failed_automatic_start_is_logged_recorded_and_announced_once_per_schedule(self) -> None:
        # The draft stays due and is retried hourly, so the failure must be announced or nobody learns why it never opened.
        scheduled_for = timezone.now() - datetime.timedelta(hours=1)
        election = Election.objects.create(
            name="Unstartable election",
            description="",
            start_datetime=scheduled_for,
            end_datetime=scheduled_for + datetime.timedelta(days=3),
            number_of_seats=1,
            status=Election.Status.draft,
            auto_start_enabled=True,
        )

        with (
            patch("core.signals.election_auto_start_failed.send") as announce,
            self.captureOnCommitCallbacks(execute=True),
            self.assertLogs("core.management.commands.election_lifecycle_automation", level="WARNING") as logs,
        ):
            call_command("election_lifecycle_automation")
            call_command("election_lifecycle_automation")

        self.assertEqual(len([line for line in logs.output if f"election_id={election.id}" in line]), 2)
        entries = AuditLogEntry.objects.filter(election=election, event_type="election_auto_start_failed")
        self.assertEqual(entries.count(), 1)
        self.assertFalse(entries.get().is_public)
        self.assertIn("candidate", entries.get().payload["reason"])
        announce.assert_called_once()
        self.assertEqual(announce.call_args.kwargs["election"].id, election.id)
        self.assertIn("candidate", announce.call_args.kwargs["reason"])

        # A new schedule is a new failure to report.
        Election.objects.filter(pk=election.pk).update(start_datetime=scheduled_for + datetime.timedelta(minutes=30))
        with (
            patch("core.signals.election_auto_start_failed.send") as announce_again,
            self.captureOnCommitCallbacks(execute=True),
            self.assertLogs("core.management.commands.election_lifecycle_automation", level="WARNING"),
        ):
            call_command("election_lifecycle_automation")

        self.assertEqual(entries.count(), 2)
        announce_again.assert_called_once()

    @override_settings(ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS=1)
    def test_election_lifecycle_automation_starts_a_due_election_end_to_end(self) -> None:
        """The cron path opens and issues; the runner then emails every voter and records the start."""
        now = timezone.now()
        scheduled_for = now - datetime.timedelta(hours=1)
        election = Election.objects.create(
            name="Scheduled start",
            description="",
            start_datetime=scheduled_for,
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.draft,
            auto_start_enabled=True,
            voting_email_subject="Hello {{ username }}",
            voting_email_html="<p>Hi {{ username }}</p>",
            voting_email_text="Hi {{ username }}",
        )
        Candidate.objects.create(election=election, freeipa_username="alice", nominated_by="nominator")

        membership_type = MembershipType.objects.create(
            code="voter",
            name="Voter",
            description="",
            category_id="individual",
            sort_order=1,
            enabled=True,
            votes=1,
        )
        for username in ("voter1", "voter2", "alice", "nominator"):
            Membership.objects.create(
                target_username=username,
                membership_type=membership_type,
                created_at=now - datetime.timedelta(days=200),
                expires_at=FAR_FUTURE,
            )

        def _get_user(username: str, **_: object) -> FreeIPAUser:
            return FreeIPAUser(
                username,
                {"uid": [username], "memberof_group": [], "mail": [f"{username}@example.com"]},
            )

        output = StringIO()
        with (
            patch("core.freeipa.user.FreeIPAUser.get", side_effect=_get_user),
            patch("core.freeipa.user.FreeIPAUser.warm_user_cache"),
            patch_election_groups(FreeIPAGroup(settings.FREEIPA_ELECTION_COMMITTEE_GROUP, {"member_user": []})),
            patch("core.mail_runner.send_voting_credential_email", autospec=True, return_value=None) as send_mock,
        ):
            call_command("election_lifecycle_automation", verbosity=2, stdout=output)

            self.assertIn("start started", output.getvalue())
            # Opening alone owes the electorate its emails and records the start, but delivers nothing yet.
            self.assertEqual(send_mock.call_count, 0)
            self.assertTrue(AuditLogEntry.objects.filter(election=election, event_type="election_started").exists())
            process_mail_runs()

        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.open)
        # Cleared so a later run cannot start the same election twice.
        self.assertFalse(election.auto_start_enabled)

        self.assertEqual(VotingCredential.objects.filter(election=election).count(), 4)
        self.assertEqual(ElectionRoll.objects.filter(election=election).count(), 4)
        self.assertEqual(send_mock.call_count, 4)

        audit = AuditLogEntry.objects.get(election=election, event_type="election_started")
        self.assertEqual(audit.payload["actor"], "operations_hourly")
        self.assertTrue(audit.payload["automation"])
        delivered = AuditLogEntry.objects.get(election=election, event_type="election_credentials_delivered")
        self.assertEqual(delivered.payload["emailed"], 4)
        self.assertEqual(delivered.payload["failures"], 0)

        self.assertEqual(mail_runs.read(scope=str(election.id), kind=MailRunKind.election_start).state, "done")

    def test_election_lifecycle_automation_closes_due_enabled_no_quorum_election(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Scheduled close",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now - datetime.timedelta(hours=1),
            number_of_seats=1,
            quorum=0,
            status=Election.Status.open,
        )

        Election.objects.filter(pk=election.pk).update(auto_end_enabled=True)

        call_command("election_lifecycle_automation")

        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.closed)
        self.assertFalse(election.auto_end_enabled)

    def _due_end_election(self, name: str, *, quorum: int = 0) -> Election:
        now = timezone.now()
        election = Election.objects.create(
            name=name,
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now - datetime.timedelta(hours=1),
            number_of_seats=1,
            quorum=quorum,
            status=Election.Status.open,
        )
        Election.objects.filter(pk=election.pk).update(auto_end_enabled=True)
        return election

    def _due_end_without_quorum(self) -> Election:
        election = self._due_end_election("No quorum", quorum=50)
        VotingCredential.objects.create(election=election, public_id="cred-voter1", freeipa_username="voter1", weight=1)
        return election

    def test_a_due_election_without_quorum_stays_open_and_is_deferred_once(self) -> None:
        election = self._due_end_without_quorum()
        outputs = [StringIO(), StringIO()]

        for output in outputs:
            call_command("election_lifecycle_automation", verbosity=2, stdout=output)

        self.assertIn("deferred for unmet quorum", outputs[0].getvalue())
        self.assertIn("already deferred for unmet quorum", outputs[1].getvalue())
        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.open)
        entry = AuditLogEntry.objects.get(election=election, event_type="election_auto_end_deferred_quorum")
        self.assertFalse(entry.is_public)
        self.assertEqual(entry.payload["scheduled_for"], election.end_datetime.isoformat())

    def test_a_dry_run_says_what_would_end_and_changes_nothing(self) -> None:
        closable = self._due_end_election("Closable")
        short_of_quorum = self._due_end_without_quorum()
        output = StringIO()

        with patch("core.management.commands.election_lifecycle_automation.attest_pending_entries") as attest:
            call_command("election_lifecycle_automation", "--dry-run", verbosity=2, stdout=output)

        lines = {line.split("(")[0].strip(): line for line in output.getvalue().splitlines() if "scheduled end" in line}
        self.assertIn("would close.", lines[f"Election {closable.pk}"])
        self.assertIn("would defer quorum.", lines[f"Election {short_of_quorum.pk}"])
        self.assertEqual(set(Election.objects.values_list("status", flat=True)), {Election.Status.open})
        self.assertFalse(AuditLogEntry.objects.exists())
        attest.assert_not_called()

    def test_an_election_extended_after_it_was_listed_as_due_is_not_closed(self) -> None:
        election = self._due_end_election("Extended just now")
        real_quorum_status = election_quorum_status

        def _extend_then_report(*, election: Election) -> dict[str, object]:
            # The manager's extension lands between the listing and the locked re-check.
            Election.objects.filter(pk=election.pk).update(end_datetime=timezone.now() + datetime.timedelta(days=1))
            return real_quorum_status(election=election)

        output = StringIO()
        with patch(
            "core.management.commands.election_lifecycle_automation.election_quorum_status",
            side_effect=_extend_then_report,
        ):
            call_command("election_lifecycle_automation", verbosity=2, stdout=output)

        self.assertIn("skipped because it is no longer due", output.getvalue())
        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.open)
        self.assertFalse(AuditLogEntry.objects.filter(election=election).exists())

    @override_settings(ELECTION_LIFECYCLE_AUTOMATION_ENABLED=False)
    def test_disabled_automation_starts_and_closes_nothing_but_still_attests(self) -> None:
        ending = self._due_end_election("Due to close")
        starting = Election.objects.create(
            name="Due to start",
            description="",
            start_datetime=ending.start_datetime,
            end_datetime=timezone.now() + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.draft,
            auto_start_enabled=True,
        )
        sweep = "core.management.commands.election_lifecycle_automation.attest_pending_entries"

        with patch(sweep, return_value=0) as attest:
            call_command("election_lifecycle_automation")

        attest.assert_called_once_with()
        ending.refresh_from_db()
        starting.refresh_from_db()
        self.assertEqual((ending.status, starting.status), (Election.Status.open, Election.Status.draft))
        self.assertFalse(AuditLogEntry.objects.exists())

        # A failed sweep still fails the command.
        with (
            patch(sweep, side_effect=RuntimeError("Rekor is down")),
            self.assertLogs("core.management.commands.election_lifecycle_automation", level="ERROR"),
            self.assertRaises(CommandError),
        ):
            call_command("election_lifecycle_automation")

    def test_a_failed_automatic_close_keeps_one_audit_entry_per_schedule_retries_and_fails_every_run(self) -> None:
        election = self._due_end_election("Unclosable")

        for _ in range(2):
            with (
                patch("core.elections_services.close_tally.anonymize_election", side_effect=RuntimeError("boom")),
                self.assertLogs("core.management.commands.election_lifecycle_automation", level="ERROR"),
                self.assertRaises(CommandError),
            ):
                call_command("election_lifecycle_automation")

        failure = AuditLogEntry.objects.get(election=election, event_type="election_close_failed")
        self.assertEqual(failure.payload["actor"], "operations_hourly")
        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.open)
        # Still opted in, so the next hourly run tries again.
        self.assertTrue(election.auto_end_enabled)

    def test_a_failing_election_does_not_stop_the_others_but_fails_the_command(self) -> None:
        failing = self._due_end_election("Unclosable")
        healthy = self._due_end_election("Closable")
        real_close = close_tally.close_election

        def _close(*, election: Election, **kwargs: object) -> None:
            if election.pk == failing.pk:
                raise RuntimeError("boom")
            real_close(election=election, **kwargs)

        with (
            patch("core.management.commands.election_lifecycle_automation.close_election", side_effect=_close),
            self.assertLogs("core.management.commands.election_lifecycle_automation", level="ERROR"),
            self.assertRaises(CommandError),
        ):
            call_command("election_lifecycle_automation")

        healthy.refresh_from_db()
        self.assertEqual(healthy.status, Election.Status.closed)

    def test_a_crashing_automatic_start_fails_the_command(self) -> None:
        scheduled_for = timezone.now() - datetime.timedelta(hours=1)
        Election.objects.create(
            name="Crashing start",
            description="",
            start_datetime=scheduled_for,
            end_datetime=scheduled_for + datetime.timedelta(days=3),
            number_of_seats=1,
            status=Election.Status.draft,
            auto_start_enabled=True,
        )

        with (
            patch(
                "core.management.commands.election_lifecycle_automation.start_scheduled_election",
                side_effect=RuntimeError("boom"),
            ),
            self.assertLogs("core.management.commands.election_lifecycle_automation", level="ERROR"),
            self.assertRaises(CommandError),
        ):
            call_command("election_lifecycle_automation")

    def test_a_failed_attestation_sweep_fails_the_command(self) -> None:
        with (
            patch(
                "core.management.commands.election_lifecycle_automation.attest_pending_entries",
                side_effect=RuntimeError("Rekor is down"),
            ),
            self.assertLogs("core.management.commands.election_lifecycle_automation", level="ERROR"),
            self.assertRaises(CommandError),
        ):
            call_command("election_lifecycle_automation")

    def test_command_runs_hourly_jobs(self) -> None:
        with (
            patch("core.operations.call_command") as cc,
            self.assertLogs("core.management.commands.operations_hourly", level="INFO") as logs,
        ):
            call_command("operations_hourly")

        self.assertEqual(
            cc.mock_calls,
            [
                call("membership_mirror_validation", force=False, dry_run=False, fix=True),
                call("election_lifecycle_automation", dry_run=False),
                call("stageuser_cleanup", dry_run=False),
                call("purge_rate_limit_counters"),
            ],
        )
        self.assertTrue(
            any("operations_hourly" in line for line in logs.output),
            f"Expected hourly operations logs, got: {logs.output}",
        )

    def test_force_is_passed_through(self) -> None:
        with patch(
            "core.operations.call_command",
        ) as cc:
            call_command("operations_hourly", "--force")

        self.assertEqual(
            cc.mock_calls,
            [
                call("membership_mirror_validation", force=True, dry_run=False, fix=True),
                call("election_lifecycle_automation", dry_run=False),
                call("stageuser_cleanup", dry_run=False),
                call("purge_rate_limit_counters"),
            ],
        )

    def test_dry_run_is_passed_through(self) -> None:
        with patch(
            "core.operations.call_command",
        ) as cc:
            call_command("operations_hourly", "--dry-run")

        self.assertEqual(
            cc.mock_calls,
            [
                call("membership_mirror_validation", force=False, dry_run=True, fix=False),
                call("election_lifecycle_automation", dry_run=True),
                call("stageuser_cleanup", dry_run=True),
                # purge_rate_limit_counters has no dry-run mode, so it is skipped.
            ],
        )

    def test_hourly_run_validates_mirror_request_whose_validation_row_was_never_created(self) -> None:
        # The submit-time receiver can fail (it only logs), leaving no row for the validator to find.
        ensure_core_categories()
        ensure_membership_type("mirror")
        membership_request = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="mirror",
            status=MembershipRequest.Status.pending,
            responses=[
                {"Domain": "https://mirror.example.org"},
                {"Pull request": "https://github.com/AlmaLinux/mirrors/pull/123"},
            ],
        )
        outcome = ValidationOutcome(
            overall_status=MirrorMembershipValidation.Status.completed,
            result={"domain": {"status": "reachable"}},
            should_retry=False,
        )

        with patch(
            "core.management.commands.membership_mirror_validation.run_validation",
            return_value=outcome,
        ):
            call_command("operations_hourly")

        validation = MirrorMembershipValidation.objects.get(membership_request=membership_request)
        self.assertEqual(validation.status, MirrorMembershipValidation.Status.completed)
        self.assertTrue(
            membership_request.notes.filter(username=CUSTOS, content__startswith="Mirror validation summary").exists()
        )

    def test_hourly_dry_run_does_not_create_missing_mirror_validation_rows(self) -> None:
        ensure_core_categories()
        ensure_membership_type("mirror")
        MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="mirror",
            status=MembershipRequest.Status.pending,
            responses=[{"Domain": "https://mirror.example.org"}],
        )

        call_command("operations_hourly", "--dry-run")

        self.assertFalse(MirrorMembershipValidation.objects.exists())