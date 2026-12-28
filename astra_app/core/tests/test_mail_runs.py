import datetime
import json
from unittest.mock import patch

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from post_office.models import PRIORITY, Attachment, Email
from post_office.models import STATUS as POST_OFFICE_STATUS
from post_office.utils import create_attachments

from core import mail_runner, mail_runs
from core.freeipa.user import FreeIPAUser
from core.mail_runner import deliver_one_round, process_mail_runs
from core.mail_runs import MailRunProgress
from core.models import (
    AccountInvitation,
    FreeIPAPermissionGrant,
    MailRun,
    MailRunKind,
    MailRunRecipient,
    MembershipRequest,
)
from core.permissions import ASTRA_ADD_MEMBERSHIP, ASTRA_ADD_SEND_MAIL
from core.templated_email import bulk_save_emails, queue_composed_email
from core.tests.utils_test_data import (
    deliver_mail_runs_inline,
    ensure_membership_type,
    grant_permission,
    login_as_freeipa,
    patch_freeipa_users,
)


def _send_mail_spec(**overrides: object) -> dict[str, object]:
    return {
        "subject": "Hello {{ email }}",
        "html_content": "<p>Hi {{ email }}</p>",
        "text_content": "Hi {{ email }}",
        "cc": [],
        "bcc": [],
        "reply_to": [],
        "attachment_ids": [],
        "membership_request_id": None,
        "email_kind": "",
        **overrides,
    }


def _start_send_mail(addresses: list[str | None], *, scope: str = "operator") -> MailRun:
    return mail_runs.start(
        kind=MailRunKind.send_mail,
        scope=scope,
        actor=scope,
        spec=_send_mail_spec(),
        recipients=[{"context": {"email": address} if address else {}, "note": False} for address in addresses],
    )


class MailRunDeliveryTests(TestCase):
    """The runner turns the rows a request recorded into queued mail, a batch at a time."""

    def test_every_recipient_is_emailed_once_and_the_run_finishes(self) -> None:
        _start_send_mail([f"user{index}@example.com" for index in range(25)])

        process_mail_runs()

        self.assertEqual(Email.objects.count(), 25)
        self.assertEqual(
            mail_runs.read(scope="operator", kind=MailRunKind.send_mail),
            MailRunProgress(
                state="done",
                total=25,
                processed=25,
                emailed=25,
                skipped=0,
                failures=0,
                delivered=0,
                pending_delivery=25,
                delivery_failed=0,
            ),
        )

    def test_mail_is_stamped_with_the_sender_and_queued_at_low_priority(self) -> None:
        _start_send_mail(["user@example.com"])

        process_mail_runs()

        email = Email.objects.get()
        self.assertEqual(email.context, {"send_mail_actor": "operator"})
        self.assertEqual(email.priority, PRIORITY.low)
        run_row = MailRunRecipient.objects.get()
        self.assertEqual(run_row.email_id, email.pk)

    def test_one_bad_recipient_does_not_stop_the_run(self) -> None:
        _start_send_mail(["a@example.com", "b@example.com", "c@example.com"])
        calls = 0

        def fail_the_second(**kwargs: object) -> Email:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise ValueError("cannot render")
            return queue_composed_email(**kwargs)

        with patch("core.mail_runner.queue_composed_email", side_effect=fail_the_second):
            process_mail_runs()

        progress = mail_runs.read(scope="operator", kind=MailRunKind.send_mail)
        self.assertEqual((progress.emailed, progress.failures, progress.processed), (2, 1, 3))
        self.assertEqual(Email.objects.count(), 2)

    def test_a_pass_that_dies_part_way_is_resumed_without_repeating_anyone(self) -> None:
        _start_send_mail([f"user{index}@example.com" for index in range(7)])
        calls = 0

        def die_on_the_second_batch(*args: object, **kwargs: object) -> None:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("the worker went away")
            bulk_save_emails(*args, **kwargs)

        with (
            patch("core.mail_runner.MAIL_BATCH_SIZE", 3),
            patch("core.mail_runner.bulk_save_emails", side_effect=die_on_the_second_batch),
        ):
            process_mail_runs()
            self.assertEqual(mail_runs.read(scope="operator", kind=MailRunKind.send_mail).processed, 3)
            process_mail_runs()

        self.assertEqual(mail_runs.read(scope="operator", kind=MailRunKind.send_mail).state, "done")
        self.assertEqual(sorted(address for email in Email.objects.all() for address in email.to), sorted(
            f"user{index}@example.com" for index in range(7)
        ))

    def test_runs_take_turns_so_a_short_run_is_not_stuck_behind_a_long_one(self) -> None:
        _start_send_mail([f"long{index}@example.com" for index in range(30)], scope="long")
        _start_send_mail(["short@example.com"], scope="short")

        with patch("core.mail_runner.MAIL_BATCH_SIZE", 5):
            deliver_one_round()

        self.assertEqual(mail_runs.read(scope="short", kind=MailRunKind.send_mail).emailed, 1)
        self.assertEqual(mail_runs.read(scope="long", kind=MailRunKind.send_mail).emailed, 5)

    def test_a_run_that_cannot_be_processed_does_not_block_the_others(self) -> None:
        _start_send_mail(["a@example.com"], scope="broken")
        _start_send_mail(["b@example.com"], scope="fine")
        real_deliver_batch = mail_runner._deliver_batch

        def fail_for_broken(run: MailRun, *args: object) -> None:
            if run.scope == "broken":
                raise RuntimeError("boom")
            real_deliver_batch(run, *args)

        with patch("core.mail_runner._deliver_batch", side_effect=fail_for_broken):
            process_mail_runs()

        self.assertEqual(mail_runs.read(scope="fine", kind=MailRunKind.send_mail).state, "done")
        self.assertEqual(mail_runs.read(scope="broken", kind=MailRunKind.send_mail).state, "running")


@override_settings(MAIL_RUN_MAX_FAILED_PASSES=3)
class MailRunFailureTests(TestCase):
    """A run that keeps failing ends up failed instead of retrying (and blocking its scope) forever."""

    def test_a_run_that_always_fails_is_failed_after_the_limit_and_alerts_once(self) -> None:
        run = _start_send_mail(["a@example.com"])

        with (
            patch("core.mail_runner._deliver_batch", side_effect=RuntimeError("boom")),
            self.assertLogs("core.mail_runner", level="ERROR") as logs,
        ):
            for _ in range(5):
                deliver_one_round()

        alerts = [record for record in logs.records if getattr(record, "event", "") == "astra.mail_run.failed"]
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0].run_id, run.pk)
        progress = mail_runs.read(scope="operator", kind=MailRunKind.send_mail)
        self.assertEqual((progress.state, progress.failure), ("failed", "RuntimeError: boom"))

    def test_a_successful_batch_resets_the_failure_count(self) -> None:
        _start_send_mail([f"user{index}@example.com" for index in range(30)])
        real_deliver_batch = mail_runner._deliver_batch
        calls = 0

        def fail_two_of_every_three(*args: object) -> None:
            nonlocal calls
            calls += 1
            if calls % 3 != 0:
                raise RuntimeError("transient")
            real_deliver_batch(*args)

        with (
            patch("core.mail_runner._deliver_batch", side_effect=fail_two_of_every_three),
            self.assertLogs("core.mail_runner", level="ERROR"),
        ):
            for _ in range(9):
                deliver_one_round()

        self.assertEqual(mail_runs.read(scope="operator", kind=MailRunKind.send_mail).state, "running")

    def test_a_failed_run_can_be_requeued_and_resumes_where_it_stopped(self) -> None:
        run = _start_send_mail(["a@example.com", "b@example.com"])
        with (
            patch("core.mail_runner._deliver_batch", side_effect=RuntimeError("boom")),
            self.assertLogs("core.mail_runner", level="ERROR"),
        ):
            for _ in range(3):
                deliver_one_round()

        call_command("requeue_mail_run", run.pk)
        # The command the scheduler runs.
        call_command("process_mail_runs")

        progress = mail_runs.read(scope="operator", kind=MailRunKind.send_mail)
        self.assertEqual((progress.state, progress.emailed, progress.failure), ("done", 2, ""))

    def test_a_failed_run_is_not_requeued_beside_a_newer_one(self) -> None:
        failed = _start_send_mail(["a@example.com"])
        MailRun.objects.filter(pk=failed.pk).update(finished_at=timezone.now(), failure="RuntimeError: boom")
        _start_send_mail(["b@example.com"])

        # The savepoint keeps the test's transaction usable after the database refuses the update.
        with self.assertRaisesRegex(CommandError, "newer run"), transaction.atomic():
            call_command("requeue_mail_run", failed.pk)

        failed.refresh_from_db()
        self.assertEqual(failed.failure, "RuntimeError: boom")

    def test_a_contact_note_that_cannot_be_written_neither_stalls_the_run_nor_resends(self) -> None:
        membership_request = MembershipRequest.objects.create(
            requested_username="alice", membership_type=ensure_membership_type("individual")
        )
        cases = (("deleted", membership_request.pk + 1000), ("unwritable", membership_request.pk))
        for label, request_id in cases:
            with self.subTest(label):
                mail_runs.start(
                    kind=MailRunKind.send_mail,
                    scope=label,
                    actor="operator",
                    spec=_send_mail_spec(membership_request_id=request_id, email_kind="custom"),
                    recipients=[{"context": {"email": f"{label}@example.com"}, "note": True}],
                )

                with patch("core.mail_runner.add_note", side_effect=RuntimeError("no note")):
                    process_mail_runs()
                    process_mail_runs()

                progress = mail_runs.read(scope=label, kind=MailRunKind.send_mail)
                self.assertEqual((progress.state, progress.emailed), ("done", 1))
                self.assertEqual(Email.objects.filter(to=f"{label}@example.com").count(), 1)

    def test_requeueing_is_refused_for_a_run_that_has_not_failed(self) -> None:
        run = _start_send_mail(["a@example.com"])

        with self.assertRaises(CommandError):
            call_command("requeue_mail_run", run.pk)


class MailRunLifecycleTests(TestCase):
    def test_a_new_run_is_allowed_once_the_previous_one_finished(self) -> None:
        _start_send_mail(["a@example.com"])
        process_mail_runs()

        _start_send_mail(["b@example.com"])

        self.assertEqual(MailRun.objects.count(), 2)

    def test_runs_of_other_scopes_and_kinds_are_independent(self) -> None:
        _start_send_mail(["a@example.com"], scope="alice")
        _start_send_mail(["b@example.com"], scope="bob")
        mail_runs.start(
            kind=MailRunKind.invitation_resend, scope="alice", actor="alice", spec={}, recipients=[]
        )

        self.assertEqual(MailRun.objects.count(), 3)

    def test_a_finished_run_is_offered_until_acknowledged_or_an_hour_has_passed(self) -> None:
        run = _start_send_mail(["a@example.com"])
        process_mail_runs()
        self.assertEqual(mail_runs.read(scope="operator", kind=MailRunKind.send_mail).state, "done")

        mail_runs.acknowledge(scope="operator", kind=MailRunKind.send_mail)
        self.assertIsNone(mail_runs.read(scope="operator", kind=MailRunKind.send_mail))

        other = _start_send_mail(["b@example.com"])
        process_mail_runs()
        MailRun.objects.filter(pk=other.pk).update(finished_at=timezone.now() - datetime.timedelta(hours=2))
        self.assertIsNone(mail_runs.read(scope="operator", kind=MailRunKind.send_mail))
        self.assertTrue(MailRun.objects.filter(pk=run.pk).exists())

    def test_cleanup_deletes_old_finished_runs_with_their_recipients_only(self) -> None:
        old = _start_send_mail(["old@example.com"], scope="old")
        recent = _start_send_mail(["recent@example.com"], scope="recent")
        live = _start_send_mail(["live@example.com"], scope="live")
        now = timezone.now()
        MailRun.objects.filter(pk=old.pk).update(finished_at=now - datetime.timedelta(days=501))
        MailRun.objects.filter(pk=recent.pk).update(finished_at=now - datetime.timedelta(days=499))

        call_command("cleanup_mail_runs", days=500)

        self.assertEqual(set(MailRun.objects.values_list("pk", flat=True)), {recent.pk, live.pk})
        self.assertFalse(MailRunRecipient.objects.filter(run=old).exists())


class PersonalMailProgressApiTests(TestCase):
    """Runs that belong to an operator rather than to an election."""

    def setUp(self) -> None:
        super().setUp()
        login_as_freeipa(self.client, "operator")
        self.operator = FreeIPAUser("operator", {"uid": ["operator"], "memberof_group": []})

    def _get(self, kind: str):
        with patch_freeipa_users(self.operator):
            return self.client.get(reverse("api-mail-progress") + f"?kind={kind}")

    def test_progress_is_reported_for_the_callers_own_run(self) -> None:
        grant_permission("operator", ASTRA_ADD_SEND_MAIL)
        _start_send_mail([f"user{index}@example.com" for index in range(4)])
        with patch("core.mail_runner.MAIL_BATCH_SIZE", 3):
            deliver_one_round()

        progress = self._get("send_mail").json()["mail_progress"]

        self.assertEqual((progress["state"], progress["total"]), ("running", 4))

    def test_another_operators_run_is_never_reported(self) -> None:
        grant_permission("operator", ASTRA_ADD_SEND_MAIL)
        _start_send_mail(["a@example.com"], scope="someone-else")

        self.assertIsNone(self._get("send_mail").json()["mail_progress"])

    def test_each_run_kind_requires_the_permission_that_starts_it(self) -> None:
        grant_permission("operator", ASTRA_ADD_SEND_MAIL)

        self.assertEqual(self._get("send_mail").status_code, 200)
        self.assertEqual(self._get("invitation_resend").status_code, 403)

    def test_election_runs_are_not_addressable_here(self) -> None:
        grant_permission("operator", ASTRA_ADD_SEND_MAIL)

        self.assertEqual(self._get("start").status_code, 400)

    def test_acknowledging_a_run_drops_it_from_view(self) -> None:
        grant_permission("operator", ASTRA_ADD_MEMBERSHIP)
        mail_runs.start(kind=MailRunKind.invitation_resend, scope="operator", actor="operator", spec={}, recipients=[])
        process_mail_runs()

        with patch_freeipa_users(self.operator):
            response = self.client.post(reverse("api-mail-progress-ack"), data={"kind": "invitation_resend"})

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(mail_runs.read(scope="operator", kind=MailRunKind.invitation_resend))


class MailRunDeliveryStatusTests(TestCase):
    """Queued is not delivered: the progress follows each linked post_office email."""

    def setUp(self) -> None:
        super().setUp()
        grant_permission("operator", ASTRA_ADD_SEND_MAIL)
        login_as_freeipa(self.client, "operator")
        self.operator = FreeIPAUser("operator", {"uid": ["operator"], "memberof_group": []})

    def _progress(self) -> dict[str, object]:
        with patch_freeipa_users(self.operator):
            response = self.client.get(reverse("api-mail-progress") + "?kind=send_mail")
        return response.json()["mail_progress"]

    def test_the_run_splits_queued_mail_into_delivered_pending_and_failed(self) -> None:
        _start_send_mail([f"user{index}@example.com" for index in range(5)], scope="operator")
        process_mail_runs()
        sent, failed, requeued, queued, unsent = Email.objects.order_by("pk")
        for email, status in (
            (sent, POST_OFFICE_STATUS.sent),
            (failed, POST_OFFICE_STATUS.failed),
            (requeued, POST_OFFICE_STATUS.requeued),
            (queued, POST_OFFICE_STATUS.queued),
            (unsent, None),
        ):
            Email.objects.filter(pk=email.pk).update(status=status)

        progress = self._progress()

        self.assertEqual(progress["state"], "done")
        self.assertEqual(progress["emailed"], 5)
        self.assertEqual(
            (progress["delivered"], progress["pending_delivery"], progress["delivery_failed"]), (1, 3, 1)
        )

    def test_a_queued_recipient_whose_email_is_gone_is_not_counted_as_delivered(self) -> None:
        _start_send_mail(["a@example.com", "b@example.com"], scope="operator")
        process_mail_runs()
        gone, kept = Email.objects.order_by("pk")
        Email.objects.filter(pk=kept.pk).update(status=POST_OFFICE_STATUS.sent)
        gone.delete()

        progress = self._progress()

        self.assertEqual(progress["emailed"], 2)
        self.assertEqual(
            (progress["delivered"], progress["pending_delivery"], progress["delivery_failed"]), (1, 0, 0)
        )

    def test_recipients_that_never_reached_the_queue_have_no_delivery_outcome(self) -> None:
        _start_send_mail(["a@example.com", None], scope="operator")
        process_mail_runs()

        progress = self._progress()

        self.assertEqual((progress["emailed"], progress["skipped"]), (1, 1))
        self.assertEqual(
            (progress["delivered"], progress["pending_delivery"], progress["delivery_failed"]), (0, 1, 0)
        )

    def test_the_progress_is_read_with_one_query_whatever_the_size(self) -> None:
        _start_send_mail([f"user{index}@example.com" for index in range(12)], scope="operator")
        process_mail_runs()
        run = MailRun.objects.get()

        with self.assertNumQueries(1):
            mail_runs.progress_of(run)


class SendMailRunTests(TestCase):
    """The Send Mail tool records a run instead of sending from the request."""

    def setUp(self) -> None:
        super().setUp()
        grant_permission(
            settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
            ASTRA_ADD_SEND_MAIL,
            principal_type=FreeIPAPermissionGrant.PrincipalType.group,
        )
        login_as_freeipa(self.client, "reviewer")
        self.reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]},
        )

    def _post(self, recipients: list[str]):
        with patch_freeipa_users(self.reviewer), patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]):
            return self.client.post(
                reverse("api-send-mail-send"),
                data={
                    "recipient_mode": "manual",
                    "manual_to": ", ".join(recipients),
                    "subject": "Hello {{ email }}",
                    "text_content": "Hi {{ email }}",
                    "html_content": "<p>Hi {{ email }}</p>",
                },
            )

    def test_the_request_only_records_the_run_and_the_runner_sends_it(self) -> None:
        addresses = [f"voter{index}@example.com" for index in range(25)]

        response = self._post(addresses)

        self.assertEqual(response.json(), {"ok": True, "sent": 25})
        self.assertFalse(Email.objects.exists())
        run = MailRun.objects.get()
        self.assertEqual((run.kind, run.scope, run.actor, run.finished_at), ("send_mail", "reviewer", "reviewer", None))
        self.assertEqual(run.spec["subject"], "Hello {{ email }}")

        process_mail_runs()

        progress = mail_runs.read(scope="reviewer", kind=MailRunKind.send_mail)
        self.assertEqual((progress.state, progress.total, progress.emailed), ("done", 25, 25))
        self.assertEqual(sorted(address for email in Email.objects.all() for address in email.to), sorted(addresses))

    def test_a_second_send_while_the_first_is_running_is_refused_and_queues_nothing(self) -> None:
        self._post(["first@example.com"])

        response = self._post(["second@example.com"])

        self.assertEqual(response.status_code, 409)
        self.assertEqual(MailRun.objects.count(), 1)
        self.assertEqual(MailRunRecipient.objects.count(), 1)

    def test_the_page_offers_the_endpoints_that_follow_the_run(self) -> None:
        with patch_freeipa_users(self.reviewer), patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]):
            response = self.client.get(reverse("send-mail"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "data-send-mail-progress-api-url")
        self.assertContains(response, "data-send-mail-progress-ack-api-url")


class DailyMailCleanupTests(TestCase):
    """The daily retention jobs must not take a Send Mail run's attachments before the run has sent them."""

    @staticmethod
    def _attachment(name: str) -> Attachment:
        [attachment] = create_attachments({name: ContentFile(b"%PDF-x")})
        return attachment

    @staticmethod
    def _run_daily_cleanup() -> None:
        real_call_command = call_command

        def _only_mail_housekeeping(command_name: str, **kwargs: object) -> None:
            if command_name in {"cleanup_mail", "cleanup_mail_runs"}:
                real_call_command(command_name, **kwargs)

        with patch("core.operations.call_command", side_effect=_only_mail_housekeeping):
            call_command("operations_daily")

    def test_an_unfinished_runs_attachments_survive_the_cleanup_and_reach_every_email(self) -> None:
        attachment = self._attachment("agenda.pdf")
        mail_runs.start(
            kind=MailRunKind.send_mail,
            scope="operator",
            actor="operator",
            spec=_send_mail_spec(attachment_ids=[attachment.pk]),
            recipients=[{"context": {"email": f"user{n}@example.com"}, "note": False} for n in range(3)],
        )

        self._run_daily_cleanup()
        process_mail_runs()

        self.assertEqual(Email.objects.count(), 3)
        for email in Email.objects.all():
            self.assertEqual(list(email.attachments.values_list("name", flat=True)), ["agenda.pdf"])

    def test_unreferenced_attachments_and_those_of_finished_runs_are_still_deleted(self) -> None:
        orphan = self._attachment("orphan.pdf")
        finished_attachment = self._attachment("done.pdf")
        run = mail_runs.start(
            kind=MailRunKind.send_mail,
            scope="operator",
            actor="operator",
            spec=_send_mail_spec(attachment_ids=[finished_attachment.pk]),
            recipients=[{"context": {}, "note": False}],
        )
        MailRun.objects.filter(pk=run.pk).update(finished_at=timezone.now())
        orphan_file = orphan.file.name

        self._run_daily_cleanup()

        self.assertFalse(Attachment.objects.exists())
        self.assertFalse(default_storage.exists(orphan_file))


class InvitationResendRunTests(TestCase):
    """Bulk invitation resends are recorded as a run and delivered by the runner."""

    def setUp(self) -> None:
        super().setUp()
        grant_permission(
            settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
            ASTRA_ADD_MEMBERSHIP,
            principal_type=FreeIPAPermissionGrant.PrincipalType.group,
        )
        login_as_freeipa(self.client, "committee")
        self.committee = FreeIPAUser(
            "committee",
            {"uid": ["committee"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]},
        )

    def _resend(self, selected: list[int]):
        with patch_freeipa_users(self.committee):
            return self.client.post(
                reverse("api-account-invitations-bulk"),
                data=json.dumps({"bulk_action": "resend", "bulk_scope": "pending", "selected": selected}),
                content_type="application/json",
            )

    def _invitations(self, count: int) -> list[int]:
        return [
            AccountInvitation.objects.create(
                email=f"pending{index}@example.com",
                full_name=f"Pending {index}",
                invited_by_username="committee",
                email_template_name="account-invite",
            ).pk
            for index in range(count)
        ]

    def test_resending_many_invitations_reports_progress(self) -> None:
        selected = self._invitations(15)

        with deliver_mail_runs_inline(), patch("core.account_invitations.queue_templated_email", return_value=None):
            response = self._resend(selected)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["mail_progress"]["total"], 15)
        progress = mail_runs.read(scope="committee", kind=MailRunKind.invitation_resend)
        self.assertEqual((progress.state, progress.emailed, progress.failures), ("done", 15, 0))

    def test_a_resend_links_its_emails_and_reports_their_delivery(self) -> None:
        selected = self._invitations(2)
        queued = [
            Email.objects.create(to=[f"pending{index}@example.com"], from_email="a@example.com", status=status)
            for index, status in enumerate((POST_OFFICE_STATUS.sent, POST_OFFICE_STATUS.failed))
        ]

        with (
            deliver_mail_runs_inline(),
            patch("core.account_invitations.queue_templated_email", side_effect=queued),
        ):
            response = self._resend(selected)

        self.assertEqual(response.status_code, 200)
        self.assertCountEqual(
            MailRunRecipient.objects.values_list("email_id", flat=True), [email.pk for email in queued]
        )
        progress = mail_runs.read(scope="committee", kind=MailRunKind.invitation_resend)
        self.assertEqual(
            (progress.emailed, progress.delivered, progress.pending_delivery, progress.delivery_failed), (2, 1, 0, 1)
        )
        # Linking must not re-insert what the helper already queued.
        self.assertEqual(Email.objects.count(), 2)

    def test_an_invitation_that_cannot_be_queued_is_counted_as_a_failure(self) -> None:
        selected = self._invitations(2)

        with (
            deliver_mail_runs_inline(),
            patch(
                "core.account_invitations.queue_templated_email",
                side_effect=[None, RuntimeError("queue failed")],
            ),
        ):
            self._resend(selected)

        progress = mail_runs.read(scope="committee", kind=MailRunKind.invitation_resend)
        self.assertEqual((progress.emailed, progress.failures), (1, 1))

    def test_invitations_settled_while_the_run_waited_are_not_sent_again(self) -> None:
        dismissed, deleted, waiting = self._invitations(3)
        self._resend([dismissed, deleted, waiting])
        AccountInvitation.objects.filter(pk=dismissed).update(dismissed_at=timezone.now())
        AccountInvitation.objects.filter(pk=deleted).delete()

        with patch("core.account_invitations.queue_templated_email", return_value=None) as queue:
            process_mail_runs()

        self.assertEqual(queue.call_args.kwargs["recipients"], ["pending2@example.com"])
        queue.assert_called_once()
        progress = mail_runs.read(scope="committee", kind=MailRunKind.invitation_resend)
        self.assertEqual((progress.state, progress.emailed, progress.skipped), ("done", 1, 2))

    def test_a_second_resend_while_the_first_is_running_is_refused(self) -> None:
        selected = self._invitations(2)
        self._resend(selected)

        response = self._resend(selected)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(MailRun.objects.count(), 1)
