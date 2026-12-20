import datetime
import json
from unittest.mock import patch

from django.conf import settings
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from post_office.models import PRIORITY, Email
from post_office.models import STATUS as POST_OFFICE_STATUS

from core import mail_runner, mail_runs
from core.elections_services.emails import election_email_spec
from core.freeipa.exceptions import FreeIPAUnavailableError
from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser
from core.mail_runner import deliver_one_round, process_mail_runs
from core.mail_runs import MailRunProgress
from core.models import (
    AuditLogEntry,
    Candidate,
    Election,
    MailRun,
    MailRunKind,
    MailRunRecipient,
    Membership,
    MembershipType,
    VotingCredential,
)
from core.permissions import ASTRA_ADD_ELECTION
from core.tests.utils_test_data import (
    FAR_FUTURE,
    deliver_mail_runs_inline,
    ensure_core_categories,
    grant_permission,
    login_as_freeipa,
    patch_election_groups,
    patch_freeipa_users,
    seed_row,
)

VOTER_USERNAMES = ["voter1", "voter2", "voter3", "alice", "nominator"]


@override_settings(ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS=1)
class ElectionStartProgressApiTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        cache.clear()

        now = timezone.now()
        self.election = Election.objects.create(
            name="Progress election",
            description="",
            url="",
            start_datetime=now + datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=2),
            number_of_seats=1,
            # Subclasses close and tally this election without caring about turnout.
            quorum=0,
            status=Election.Status.draft,
            voting_email_subject="Hello {{ username }}",
            voting_email_html="<p>Hi {{ username }}</p>",
            voting_email_text="Hi {{ username }}",
        )
        seed_row(Candidate,election=self.election, freeipa_username="alice", nominated_by="nominator")

        membership_type = MembershipType.objects.create(
            code="voter",
            name="Voter",
            description="",
            category_id="individual",
            sort_order=1,
            enabled=True,
            votes=1,
        )
        for username in VOTER_USERNAMES:
            Membership.objects.create(
                target_username=username,
                membership_type=membership_type,
                created_at=now - datetime.timedelta(days=200),
                expires_at=FAR_FUTURE,
            )

        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)
        self.enterContext(patch_election_groups(FreeIPAGroup(settings.FREEIPA_ELECTION_COMMITTEE_GROUP, {"member_user": []})))

        self.users = [
            FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []}),
            *(
                FreeIPAUser(
                    username,
                    {"uid": [username], "memberof_group": [], "mail": [f"{username}@example.com"]},
                )
                for username in VOTER_USERNAMES
            ),
        ]

    def _start(self, *, deliver: bool = True) -> dict[str, object]:
        with (
            patch_freeipa_users(*self.users),
            patch("core.freeipa.user.FreeIPAUser.warm_user_cache"),
        ):
            if deliver:
                with deliver_mail_runs_inline():
                    response = self.client.post(reverse("api-election-start", args=[self.election.id]))
            else:
                response = self.client.post(reverse("api-election-start", args=[self.election.id]))
        self.assertEqual(response.status_code, 200)
        return response.json()

    def _started_entries(self) -> int:
        return AuditLogEntry.objects.filter(election=self.election, event_type="election_started").count()

    def _delivery_records(self) -> int:
        return AuditLogEntry.objects.filter(election=self.election, event_type="election_credentials_delivered").count()

    def test_start_opens_election_and_reports_completed_delivery(self) -> None:
        payload = self._start()

        self.assertTrue(payload["ok"])
        self.election.refresh_from_db()
        self.assertEqual(self.election.status, Election.Status.open)
        self.assertEqual(VotingCredential.objects.filter(election=self.election).count(), len(VOTER_USERNAMES))

        progress = payload["mail_progress"]
        self.assertEqual(progress["state"], "done")
        self.assertEqual(progress["total"], len(VOTER_USERNAMES))
        self.assertEqual(progress["processed"], len(VOTER_USERNAMES))
        self.assertEqual(progress["emailed"], len(VOTER_USERNAMES))
        self.assertEqual(progress["skipped"], 0)
        self.assertEqual(progress["failures"], 0)

        for username in VOTER_USERNAMES:
            self.assertTrue(Email.objects.filter(to=[f"{username}@example.com"]).exists())
        # Credentials must not queue behind a newsletter.
        self.assertEqual(set(Email.objects.values_list("priority", flat=True)), {PRIORITY.high})
        self.assertEqual((self._started_entries(), self._delivery_records()), (1, 1))

    def test_start_owes_its_emails_from_the_moment_the_election_opens(self) -> None:
        payload = self._start(deliver=False)

        self.election.refresh_from_db()
        self.assertEqual(self.election.status, Election.Status.open)
        self.assertEqual(payload["mail_progress"]["state"], "running")
        self.assertEqual(payload["mail_progress"]["total"], len(VOTER_USERNAMES))
        self.assertEqual(payload["mail_progress"]["processed"], 0)
        # The start is on record from the moment the election opens; the delivery outcome is not known yet.
        self.assertEqual((self._started_entries(), self._delivery_records()), (1, 0))
        self.assertFalse(Email.objects.exists())

    def test_a_run_cut_short_resumes_without_emailing_anyone_twice_or_recording_the_start_twice(self) -> None:
        self._start(deliver=False)
        save_emails = mail_runner.bulk_save_emails
        calls = 0

        def die_on_the_second_batch(*args: object, **kwargs: object) -> None:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("the worker went away")
            save_emails(*args, **kwargs)

        with (
            patch_freeipa_users(*self.users),
            patch("core.freeipa.user.FreeIPAUser.warm_user_cache"),
            patch("core.mail_runner.MAIL_BATCH_SIZE", 2),
            patch("core.mail_runner.bulk_save_emails", side_effect=die_on_the_second_batch),
        ):
            process_mail_runs()

            interrupted = mail_runs.read(scope=str(self.election.id), kind=MailRunKind.election_start)
            self.assertEqual((interrupted.state, interrupted.processed, interrupted.emailed), ("running", 2, 2))
            self.assertEqual(self._delivery_records(), 0)

            process_mail_runs()

        finished = mail_runs.read(scope=str(self.election.id), kind=MailRunKind.election_start)
        self.assertEqual((finished.state, finished.processed, finished.emailed), ("done", 5, 5))
        for username in VOTER_USERNAMES:
            self.assertEqual(Email.objects.filter(to=[f"{username}@example.com"]).count(), 1)
        self.assertEqual((self._started_entries(), self._delivery_records()), (1, 1))

    def test_a_voter_without_an_address_is_skipped_and_counted_in_the_start_record(self) -> None:
        self.users = [user for user in self.users if user.username != "voter3"]

        self._start()

        entry = AuditLogEntry.objects.get(election=self.election, event_type="election_credentials_delivered")
        self.assertEqual(
            (entry.payload["eligible_voters"], entry.payload["emailed"], entry.payload["skipped"]),
            (len(VOTER_USERNAMES), len(VOTER_USERNAMES) - 1, 1),
        )

    def _remind(self, body: dict[str, object]):
        with patch_freeipa_users(*self.users), patch("core.freeipa.user.FreeIPAUser.warm_user_cache"):
            return self.client.post(
                reverse("api-election-send-mail-credentials", args=[self.election.id]),
                data=json.dumps(body),
                content_type="application/json",
            )

    def test_a_bulk_reminder_waits_for_the_start_run_to_finish_emailing_credentials(self) -> None:
        # Both runs would deliver in parallel: every voter would get two credential emails.
        self._start(deliver=False)

        for body in ({"pending_voters_only": True}, {}):
            with self.subTest(body=body):
                response = self._remind(body)

                self.assertEqual(response.status_code, 409)
                self.assertFalse(MailRun.objects.filter(kind=MailRunKind.election_reminder).exists())

        with patch_freeipa_users(*self.users), patch("core.freeipa.user.FreeIPAUser.warm_user_cache"):
            process_mail_runs()
        response = self._remind({"pending_voters_only": True})

        self.assertEqual(response.status_code, 200)
        self.assertTrue(MailRun.objects.filter(kind=MailRunKind.election_reminder).exists())

    def test_one_voter_can_still_be_emailed_while_the_start_run_is_sending(self) -> None:
        self._start(deliver=False)

        with patch("core.views_elections.lifecycle.emails.send_voting_credential_email", return_value=None):
            response = self._remind({"username": "voter1"})

        self.assertEqual(response.status_code, 200)

    def test_a_freeipa_outage_mid_delivery_leaves_voters_pending_until_it_is_over(self) -> None:
        self._start(deliver=False)
        run = MailRun.objects.get(kind=MailRunKind.election_start)

        with (
            patch("core.freeipa.user.FreeIPAUser.get", side_effect=FreeIPAUnavailableError("breaker open")),
            patch("core.freeipa.user.FreeIPAUser.warm_user_cache"),
            self.assertLogs("core.mail_runner", level="WARNING") as logs,
        ):
            # One pass per timer tick, well past the failure limit.
            for _ in range(settings.MAIL_RUN_MAX_FAILED_PASSES + 5):
                deliver_one_round()

        # Waiting is announced once per outage, not once per pass.
        waiting = [r for r in logs.records if getattr(r, "event", "") == "astra.mail_run.waiting_for_freeipa"]
        self.assertEqual([r.run_id for r in waiting], [run.pk])
        run.refresh_from_db()
        self.assertEqual(run.failed_passes, 0)
        self.assertIsNone(run.finished_at)
        self.assertEqual(run.failure, "")
        self.assertEqual(
            run.recipients.filter(state=MailRunRecipient.State.pending).count(), len(VOTER_USERNAMES)
        )
        self.assertEqual(self._delivery_records(), 0)

        with patch_freeipa_users(*self.users), patch("core.freeipa.user.FreeIPAUser.warm_user_cache"):
            process_mail_runs()

        self.assertEqual(mail_runs.read(scope=str(self.election.id), kind=MailRunKind.election_start).state, "done")
        entry = AuditLogEntry.objects.get(election=self.election, event_type="election_credentials_delivered")
        self.assertEqual((entry.payload["emailed"], entry.payload["skipped"]), (len(VOTER_USERNAMES), 0))

    @override_settings(
        ELECTION_REKOR_ENDPOINT="https://rekor.example",
        ELECTION_REKOR_SIGNING_KEY="-----BEGIN PRIVATE KEY-----fake",
    )
    def test_start_is_recorded_and_attested_before_any_credential_email_is_queued(self) -> None:
        seen_at_first_email: list[tuple[bool, int]] = []
        attempts: list[int] = []

        def _failing_attestation(entry: AuditLogEntry) -> None:
            attempts.append(entry.id)
            raise RuntimeError("rekor down")

        real_queue = mail_runner.send_voting_credential_email

        def _queue(**kwargs: object) -> object:
            if not seen_at_first_email:
                seen_at_first_email.append(
                    (
                        AuditLogEntry.objects.filter(election=self.election, event_type="election_started").exists(),
                        len(attempts),
                    )
                )
            return real_queue(**kwargs)

        # The start signs after it queues its run (a signature is permanent, the run is not), and the runner
        # only sees the run once the start has committed; so the runner is driven after the start, as in
        # production, not from inside it.
        with (
            patch("core.elections_timestamping._attest_entry", side_effect=_failing_attestation),
            patch("core.mail_runner.send_voting_credential_email", side_effect=_queue),
        ):
            self._start(deliver=False)
            with patch_freeipa_users(*self.users), patch("core.freeipa.user.FreeIPAUser.warm_user_cache"):
                process_mail_runs()

        # A Rekor outage neither blocks the start nor stops the credentials.
        progress = mail_runs.read(scope=str(self.election.id), kind=MailRunKind.election_start)
        self.assertEqual(progress.emailed, len(VOTER_USERNAMES))
        self.assertEqual(seen_at_first_email, [(True, 1)])
        started = AuditLogEntry.objects.get(election=self.election, event_type="election_started")
        self.assertIsNone(started.rekor_log_id)
        self.assertEqual(started.rekor_failure_count, 1)
        delivered = AuditLogEntry.objects.get(election=self.election, event_type="election_credentials_delivered")
        self.assertFalse(delivered.is_public)
        self.assertEqual(delivered.payload["emailed"], len(VOTER_USERNAMES))

    @override_settings(ELECTION_REKOR_ENDPOINT="")
    def test_start_publishes_that_attestation_is_disabled(self) -> None:
        self._start()

        disabled = AuditLogEntry.objects.get(election=self.election, event_type="rekor_attestation_disabled")
        self.assertTrue(disabled.is_public)
        self.assertEqual(disabled.payload, {})

    @override_settings(
        ELECTION_REKOR_ENDPOINT="https://rekor.example",
        ELECTION_REKOR_SIGNING_KEY="-----BEGIN PRIVATE KEY-----fake",
    )
    def test_start_does_not_publish_attestation_disabled_when_configured(self) -> None:
        with patch("core.elections_timestamping._attest_entry"):
            self._start()

        self.assertFalse(
            AuditLogEntry.objects.filter(election=self.election, event_type="rekor_attestation_disabled").exists()
        )

    def test_starting_an_already_started_election_changes_nothing(self) -> None:
        self._start()
        emails_after_first_start = Email.objects.count()

        second = self._start()

        self.assertTrue(second["ok"])
        self.assertEqual(second["election"]["status"], Election.Status.open)
        self.assertEqual(Email.objects.count(), emails_after_first_start)
        self.assertEqual(VotingCredential.objects.filter(election=self.election).count(), len(VOTER_USERNAMES))
        self.assertEqual(self._started_entries(), 1)

    def test_start_progress_endpoint_reports_a_running_delivery(self) -> None:
        self._start(deliver=False)

        with patch_freeipa_users(*self.users):
            response = self.client.get(reverse("api-election-mail-progress", args=[self.election.id]) + "?kind=start")

        self.assertEqual(response.status_code, 200)
        progress = response.json()["mail_progress"]
        self.assertEqual(progress["state"], "running")
        self.assertEqual(progress["processed"], 0)
        self.assertEqual(progress["total"], len(VOTER_USERNAMES))

    def test_start_progress_endpoint_reports_what_post_office_made_of_each_email(self) -> None:
        self._start()
        sent, failed, requeued = Email.objects.order_by("pk")[:3]
        Email.objects.filter(pk=sent.pk).update(status=POST_OFFICE_STATUS.sent)
        Email.objects.filter(pk=failed.pk).update(status=POST_OFFICE_STATUS.failed)
        Email.objects.filter(pk=requeued.pk).update(status=POST_OFFICE_STATUS.requeued)

        with patch_freeipa_users(*self.users):
            response = self.client.get(reverse("api-election-mail-progress", args=[self.election.id]) + "?kind=start")

        progress = response.json()["mail_progress"]
        self.assertEqual(progress["emailed"], len(VOTER_USERNAMES))
        self.assertEqual(
            (progress["delivered"], progress["delivery_failed"], progress["pending_delivery"]),
            (1, 1, len(VOTER_USERNAMES) - 2),
        )

    def test_start_progress_endpoint_reports_no_delivery_when_none_ran(self) -> None:
        with patch_freeipa_users(*self.users):
            response = self.client.get(reverse("api-election-mail-progress", args=[self.election.id]) + "?kind=start")

        self.assertIsNone(response.json()["mail_progress"])

    def test_a_pass_that_blows_up_leaves_the_election_open_and_the_run_waiting_for_the_next_pass(self) -> None:
        self._start(deliver=False)

        with (
            patch_freeipa_users(*self.users),
            patch("core.freeipa.user.FreeIPAUser.warm_user_cache"),
            patch("core.mail_runner._deliver_batch", side_effect=RuntimeError("delivery exploded")),
        ):
            process_mail_runs()

        self.election.refresh_from_db()
        self.assertEqual(self.election.status, Election.Status.open)
        progress = mail_runs.read(scope=str(self.election.id), kind=MailRunKind.election_start)
        self.assertEqual((progress.state, progress.processed), ("running", 0))


    @override_settings(MAIL_RUN_MAX_FAILED_PASSES=2)
    def test_a_failed_start_is_requeued_without_issuing_credentials_again(self) -> None:
        self._start(deliver=False)
        credentials = set(VotingCredential.objects.filter(election=self.election).values_list("public_id", flat=True))

        with (
            patch_freeipa_users(*self.users),
            patch("core.freeipa.user.FreeIPAUser.warm_user_cache"),
            patch("core.mail_runner._deliver_batch", side_effect=RuntimeError("delivery exploded")),
            self.assertLogs("core.mail_runner", level="ERROR"),
        ):
            # One pass per timer tick.
            deliver_one_round()
            deliver_one_round()

        failed = mail_runs.read(scope=str(self.election.id), kind=MailRunKind.election_start)
        self.assertEqual(failed.state, "failed")
        self.election.refresh_from_db()
        self.assertEqual(self.election.status, Election.Status.open)
        self.assertEqual((self._started_entries(), self._delivery_records()), (1, 0))

        run_id = MailRun.objects.get(kind=MailRunKind.election_start).pk
        with patch_freeipa_users(*self.users), patch("core.freeipa.user.FreeIPAUser.warm_user_cache"):
            call_command("requeue_mail_run", run_id)
            process_mail_runs()

        self.assertEqual(mail_runs.read(scope=str(self.election.id), kind=MailRunKind.election_start).state, "done")
        self.assertEqual(
            set(VotingCredential.objects.filter(election=self.election).values_list("public_id", flat=True)),
            credentials,
        )
        self.assertEqual((self._started_entries(), self._delivery_records()), (1, 1))


class ElectionReminderProgressApiTests(TestCase):
    """Reminding a whole electorate reports progress the same way a start does."""

    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        cache.clear()

        now = timezone.now()
        self.election = Election.objects.create(
            name="Reminder progress election",
            description="",
            url="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )
        for index in range(3):
            VotingCredential.objects.create(
                election=self.election,
                public_id=f"reminder-cred-{index}",
                freeipa_username=f"voter{index}",
                weight=1,
            )

        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)

    def _get_user(self, username: str, **_: object) -> FreeIPAUser:
        return FreeIPAUser(
            username,
            {"uid": [username], "memberof_group": [], "mail": [f"{username}@example.com"]},
        )

    def _send(self, body: dict[str, object], *, expected_status: int = 200) -> dict[str, object]:
        # One mock for both the runner (whole electorate) and the inline single send.
        with (
            patch("core.freeipa.user.FreeIPAUser.get", side_effect=self._get_user),
            patch("core.freeipa.user.FreeIPAUser.warm_user_cache"),
            deliver_mail_runs_inline(),
            patch(
                "core.mail_runner.send_voting_credential_email", autospec=True, return_value=None
            ) as self.credential_mail_mock,
            patch("core.elections_services.emails.send_voting_credential_email", self.credential_mail_mock),
        ):
            response = self.client.post(
                reverse("api-election-send-mail-credentials", args=[self.election.id]),
                data=json.dumps(body),
                content_type="application/json",
            )
        self.assertEqual(response.status_code, expected_status)
        return response.json()

    def test_reminding_everyone_reports_delivery_progress(self) -> None:
        payload = self._send({})

        self.assertTrue(payload["ok"])
        progress = payload["mail_progress"]
        self.assertEqual(progress["state"], "done")
        self.assertEqual(progress["total"], 3)
        self.assertEqual(progress["emailed"], 3)

    def test_reminder_progress_is_readable_from_the_polling_endpoint(self) -> None:
        self._send({})

        with patch("core.freeipa.user.FreeIPAUser.get", side_effect=self._get_user):
            response = self.client.get(
                reverse("api-election-mail-progress", args=[self.election.id]) + "?kind=reminder"
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["mail_progress"]["emailed"], 3)

    def test_a_second_reminder_is_refused_while_the_first_is_still_being_sent(self) -> None:
        mail_runs.start(
            kind=MailRunKind.election_reminder,
            scope=str(self.election.id),
            actor="admin",
            spec=election_email_spec(
                subject_template=None, html_template=None, text_template=None, include_credentials=True, priority="low"
            ),
            recipients=[{"username": "voter0"}],
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.get", side_effect=self._get_user),
            patch("core.freeipa.user.FreeIPAUser.warm_user_cache"),
        ):
            response = self.client.post(
                reverse("api-election-send-mail-credentials", args=[self.election.id]),
                data=json.dumps({}),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 409)

    def test_reminder_and_start_progress_do_not_overwrite_each_other(self) -> None:
        mail_runs.start(
            kind=MailRunKind.election_start,
            scope=str(self.election.id),
            actor="admin",
            spec={},
            recipients=[{"username": "someone"}],
        )
        # A reminder waits for a live start run, so this one has ended (without emailing anyone).
        MailRun.objects.filter(kind=MailRunKind.election_start).update(finished_at=timezone.now())

        self._send({})

        start = mail_runs.read(scope=str(self.election.id), kind=MailRunKind.election_start)
        reminder = mail_runs.read(scope=str(self.election.id), kind=MailRunKind.election_reminder)
        self.assertEqual((start.total, start.emailed), (1, 0))
        self.assertEqual(reminder.emailed, 3)

    def test_reminding_everyone_queues_at_low_priority_but_one_voter_at_high(self) -> None:
        self._send({})
        bulk = {call.kwargs["priority"] for call in self.credential_mail_mock.call_args_list}

        self._send({"username": "voter1"})
        single = {call.kwargs["priority"] for call in self.credential_mail_mock.call_args_list}

        self.assertEqual((bulk, single), ({"low"}, {"high"}))

    def test_emailing_one_voter_stays_synchronous(self) -> None:
        payload = self._send({"username": "voter1"})

        self.assertEqual(payload["message"], "Queued voting credential email for 1 recipient.")
        self.assertNotIn("mail_progress", payload)
        self.assertIsNone(mail_runs.read(scope=str(self.election.id), kind=MailRunKind.election_reminder))

    def test_unreachable_voters_are_counted_against_the_same_total(self) -> None:
        reachable = self._get_user("voter0")

        with (
            patch_freeipa_users(reachable),
            patch("core.freeipa.user.FreeIPAUser.warm_user_cache"),
            patch("core.mail_runner.send_voting_credential_email", autospec=True, return_value=None),
        ):
            mail_runs.start(
                kind=MailRunKind.election_reminder,
                scope=str(self.election.id),
                actor="admin",
                spec=election_email_spec(
                    subject_template=None,
                    html_template=None,
                    text_template=None,
                    include_credentials=True,
                    priority="low",
                ),
                recipients=[{"username": f"voter{index}"} for index in range(3)],
            )
            process_mail_runs()

        # The bar still counts every voter the operator set out to email.
        self.assertEqual(
            mail_runs.read(scope=str(self.election.id), kind=MailRunKind.election_reminder),
            MailRunProgress(
                state="done",
                total=3,
                processed=3,
                emailed=1,
                skipped=2,
                failures=0,
                delivered=0,
                pending_delivery=0,
                delivery_failed=0,
            ),
        )

    def test_reminding_everyone_during_a_freeipa_outage_is_a_503_not_a_run_of_skipped_voters(self) -> None:
        def get_user(username: str, **_: object) -> FreeIPAUser:
            # The operator signs in fine; only the voters' lookups fail.
            if username.startswith("voter"):
                raise FreeIPAUnavailableError("breaker open")
            return FreeIPAUser(username, {"uid": [username], "memberof_group": []})

        with (
            patch("core.freeipa.user.FreeIPAUser.get", side_effect=get_user),
            patch("core.freeipa.user.FreeIPAUser.warm_user_cache"),
            deliver_mail_runs_inline(),
        ):
            response = self.client.post(
                reverse("api-election-send-mail-credentials", args=[self.election.id]),
                data=json.dumps({}),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 503)
        self.assertFalse(MailRun.objects.exists())

    def test_unknown_progress_kind_is_rejected(self) -> None:
        with patch("core.freeipa.user.FreeIPAUser.get", side_effect=self._get_user):
            response = self.client.get(
                reverse("api-election-mail-progress", args=[self.election.id]) + "?kind=nonsense"
            )

        self.assertEqual(response.status_code, 400)
