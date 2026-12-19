
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

from django.core.management import call_command
from django.db import DEFAULT_DB_ALIAS, connections
from django.test import TestCase, TransactionTestCase, override_settings
from post_office.mail import get_queued
from post_office.models import STATUS as POST_OFFICE_STATUS
from post_office.models import Email as PostOfficeEmail
from post_office.models import Log as PostOfficeLog

from core_commands.management.commands.send_queued_mail import _LOCK_KEY_1, _LOCK_KEY_2


def _advisory_lock_is_free() -> bool:
    """Whether another session could take the send_queued_mail lock right now."""
    probe = connections.create_connection(DEFAULT_DB_ALIAS)
    try:
        with probe.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_lock(%s, %s)", [_LOCK_KEY_1, _LOCK_KEY_2])
            return bool(cursor.fetchone()[0])
    finally:
        probe.close()


@override_settings(POST_OFFICE={"BATCH_SIZE": 1, "DEFAULT_PRIORITY": "medium", "LOG_LEVEL": 2})
class TestSendQueuedMailAdvisoryLock(TransactionTestCase):
    """Advisory locks are per session, so these need real commits and a second connection."""

    def _queue(self, count: int) -> None:
        for index in range(count):
            PostOfficeEmail.objects.create(
                from_email="from@example.com",
                to=f"user{index}@example.com",
                subject="Lock test",
                message="body",
                status=POST_OFFICE_STATUS.queued,
            )

    def _run(self) -> None:
        with tempfile.TemporaryDirectory() as lock_dir:
            call_command("send_queued_mail", lockfile=str(Path(lock_dir) / "post_office"))

    def test_lock_is_held_across_batches_and_released_afterwards(self) -> None:
        self._queue(2)
        free_during_batch: list[bool] = []

        def fake_send_queued(*args: object, **kwargs: object) -> tuple[int, int, int]:
            # post_office closes the default connection after each batch; the lock must survive that.
            free_during_batch.append(_advisory_lock_is_free())
            sent_ids = [email.pk for email in get_queued()]
            PostOfficeEmail.objects.filter(pk__in=sent_ids).update(status=POST_OFFICE_STATUS.sent)
            return len(sent_ids), 0, 0

        with patch("post_office.mail.send_queued", side_effect=fake_send_queued):
            self._run()

        self.assertEqual(free_during_batch, [False, False])
        self.assertTrue(_advisory_lock_is_free())

    def test_skips_when_another_session_holds_the_lock(self) -> None:
        self._queue(1)
        holder = connections.create_connection(DEFAULT_DB_ALIAS)
        self.addCleanup(holder.close)
        with holder.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_lock(%s, %s)", [_LOCK_KEY_1, _LOCK_KEY_2])

        with patch("post_office.mail.send_queued") as send_queued:
            self._run()

        send_queued.assert_not_called()


class TestSendQueuedMailCommand(TestCase):
    def test_management_command_resolves_to_core(self) -> None:
        from django.core.management import get_commands

        command_map = get_commands()

        assert command_map.get("send_queued_mail") == "core_commands"

    def test_defaults_log_level_to_verbose(self) -> None:
        from core_commands.management.commands import send_queued_mail as command_module

        with patch.object(command_module, "_run_delegate_and_emit_alerts") as run_delegate:
            command_module.Command().handle()

        run_delegate.assert_called_once_with(log_level=2)


class TestSendQueuedMailQuotaAlerts(TestCase):
    def test_command_logs_daily_quota_failure_from_bulk_created_logs(self) -> None:
        from core_commands.management.commands import send_queued_mail as command_module

        email = PostOfficeEmail.objects.create(
            from_email="from@example.com",
            to="alice@example.com,bob@example.org",
            subject="Quota test",
            message="top secret message body",
            status=POST_OFFICE_STATUS.failed,
            number_of_retries=2,
            backend_alias="default",
        )

        def bulk_create_failed_log(*args: object, **kwargs: object) -> int:
            PostOfficeLog.objects.bulk_create(
                [
                    PostOfficeLog(
                        email=email,
                        status=POST_OFFICE_STATUS.failed,
                        exception_type="ClientError",
                        message=(
                            "An error occurred (TooManyRequestsException) when calling "
                            "the SendRawEmail operation: Daily message quota exceeded"
                        ),
                    )
                ]
            )
            return 0

        with (
            patch.object(
                command_module,
                "get_queued",
                return_value=PostOfficeEmail.objects.filter(pk=email.pk),
            ),
            patch.object(
                command_module.PostOfficeCommand,
                "handle",
                side_effect=bulk_create_failed_log,
            ),
            patch("core.post_office_alerts.logger.warning") as warning_mock,
        ):
            command_module.Command().handle()

        warning_mock.assert_called_once()
        args, kwargs = warning_mock.call_args
        extra = kwargs.get("extra") or {}

        self.assertEqual(args[0], "astra.email.ses.send_failed")
        self.assertEqual(extra.get("event"), "astra.email.ses.send_failed")
        self.assertEqual(extra.get("post_office_email_id"), email.pk)
        self.assertEqual(extra.get("ses_error_code"), "TooManyRequestsException")
        self.assertEqual(extra.get("ses_failure_kind"), "daily_quota_exceeded")
        self.assertEqual(
            extra.get("recipient_addresses"),
            ["alice@example.com", "bob@example.org"],
        )
        self.assertEqual(extra.get("failure_stage"), "send_attempt")
        self.assertFalse(extra.get("is_post_acceptance_event"))

        serialized_payload = f"{args!r} {kwargs!r}"
        self.assertNotIn("top secret message body", serialized_payload)

    def test_command_logs_daily_quota_failure_for_later_batch_email_created_during_delegate_run(
        self,
    ) -> None:
        from core_commands.management.commands import send_queued_mail as command_module

        initial_email = PostOfficeEmail.objects.create(
            from_email="from@example.com",
            to="initial@example.com",
            subject="Initial batch",
            message="initial message body",
            status=POST_OFFICE_STATUS.queued,
            number_of_retries=0,
            backend_alias="default",
        )

        def bulk_create_later_batch_failed_log(*args: object, **kwargs: object) -> int:
            later_batch_email = PostOfficeEmail.objects.create(
                from_email="from@example.com",
                to="later@example.net,later-two@example.org",
                subject="Later batch",
                message="later batch private body",
                status=POST_OFFICE_STATUS.failed,
                number_of_retries=3,
                backend_alias="default",
            )
            PostOfficeLog.objects.bulk_create(
                [
                    PostOfficeLog(
                        email=later_batch_email,
                        status=POST_OFFICE_STATUS.failed,
                        exception_type="ClientError",
                        message=(
                            "An error occurred (TooManyRequestsException) when calling "
                            "the SendRawEmail operation: Daily message quota exceeded"
                        ),
                    )
                ]
            )
            return 0

        with (
            patch.object(
                command_module,
                "get_queued",
                return_value=PostOfficeEmail.objects.filter(pk=initial_email.pk),
            ),
            patch.object(
                command_module.PostOfficeCommand,
                "handle",
                side_effect=bulk_create_later_batch_failed_log,
            ),
            patch("core.post_office_alerts.logger.warning") as warning_mock,
        ):
            command_module.Command().handle()

        warning_mock.assert_called_once()
        args, kwargs = warning_mock.call_args
        extra = kwargs.get("extra") or {}

        self.assertEqual(args[0], "astra.email.ses.send_failed")
        self.assertEqual(extra.get("event"), "astra.email.ses.send_failed")
        self.assertNotEqual(extra.get("post_office_email_id"), initial_email.pk)
        self.assertEqual(extra.get("ses_error_code"), "TooManyRequestsException")
        self.assertEqual(extra.get("ses_failure_kind"), "daily_quota_exceeded")
        self.assertEqual(
            extra.get("recipient_addresses"),
            ["later-two@example.org", "later@example.net"],
        )
        self.assertEqual(extra.get("failure_stage"), "send_attempt")
        self.assertFalse(extra.get("is_post_acceptance_event"))

        serialized_payload = f"{args!r} {kwargs!r}"
        self.assertNotIn("later batch private body", serialized_payload)

    def test_command_logs_non_quota_ses_failure_from_bulk_created_logs(self) -> None:
        from core_commands.management.commands import send_queued_mail as command_module

        email = PostOfficeEmail.objects.create(
            from_email="from@example.com",
            to="alice@example.com",
            subject="Rejected test",
            message="private message body",
            status=POST_OFFICE_STATUS.failed,
            number_of_retries=1,
            backend_alias="default",
        )

        def bulk_create_failed_log(*args: object, **kwargs: object) -> int:
            PostOfficeLog.objects.bulk_create(
                [
                    PostOfficeLog(
                        email=email,
                        status=POST_OFFICE_STATUS.failed,
                        exception_type="ClientError",
                        message=(
                            "An error occurred (MessageRejected) when calling "
                            "the SendRawEmail operation: Email address is not verified"
                        ),
                    )
                ]
            )
            return 0

        with (
            patch.object(
                command_module,
                "get_queued",
                return_value=PostOfficeEmail.objects.filter(pk=email.pk),
            ),
            patch.object(
                command_module.PostOfficeCommand,
                "handle",
                side_effect=bulk_create_failed_log,
            ),
            patch("core.post_office_alerts.logger.warning") as warning_mock,
        ):
            command_module.Command().handle()

        warning_mock.assert_called_once()
        args, kwargs = warning_mock.call_args
        extra = kwargs.get("extra") or {}

        self.assertEqual(args[0], "astra.email.ses.send_failed")
        self.assertEqual(extra.get("event"), "astra.email.ses.send_failed")
        self.assertEqual(extra.get("ses_failure_kind"), "other")
        self.assertEqual(extra.get("ses_error_code"), "MessageRejected")
        self.assertEqual(extra.get("exception_type"), "ClientError")
        self.assertEqual(extra.get("recipient_addresses"), ["alice@example.com"])
        self.assertEqual(extra.get("failure_stage"), "send_attempt")
        self.assertFalse(extra.get("is_post_acceptance_event"))

        serialized_payload = f"{args!r} {kwargs!r}"
        self.assertNotIn("private message body", serialized_payload)

    def _run_with_failed_attempt(
        self, *, exception_type: str, message: str, email_status: int = POST_OFFICE_STATUS.requeued
    ) -> tuple[PostOfficeEmail, MagicMock]:
        """Run the command over one queued mail whose delivery attempt fails, as post_office records it."""
        from core_commands.management.commands import send_queued_mail as command_module

        email = PostOfficeEmail.objects.create(
            from_email="from@example.com",
            to="alice@example.com",
            subject="Failure",
            message="private message body",
            status=POST_OFFICE_STATUS.queued,
            number_of_retries=1,
            backend_alias="default",
        )

        def fail_the_attempt(*args: object, **kwargs: object) -> int:
            PostOfficeEmail.objects.filter(pk=email.pk).update(status=email_status)
            PostOfficeLog.objects.bulk_create(
                [
                    PostOfficeLog(
                        email=email,
                        status=POST_OFFICE_STATUS.failed,
                        exception_type=exception_type,
                        message=message,
                    )
                ]
            )
            return 0

        with (
            patch.object(command_module, "get_queued", return_value=PostOfficeEmail.objects.filter(pk=email.pk)),
            patch.object(command_module.PostOfficeCommand, "handle", side_effect=fail_the_attempt),
            patch("core.post_office_alerts.logger.warning") as warning_mock,
        ):
            command_module.Command().handle()

        email.refresh_from_db()
        return email, warning_mock

    def test_command_logs_any_final_failure_whatever_its_cause(self) -> None:
        email, warning_mock = self._run_with_failed_attempt(
            exception_type="TimeoutError",
            message="Workers [0] did not return within 180 seconds",
            email_status=POST_OFFICE_STATUS.failed,
        )

        warning_mock.assert_called_once()
        extra = warning_mock.call_args.kwargs["extra"]
        self.assertEqual(extra["post_office_email_id"], email.pk)
        self.assertEqual(extra["exception_type"], "TimeoutError")
        self.assertEqual(extra["recipient_addresses"], ["alice@example.com"])
        self.assertNotIn("private message body", repr(warning_mock.call_args))

    def test_command_does_not_log_a_failed_attempt_that_will_be_retried(self) -> None:
        _, warning_mock = self._run_with_failed_attempt(
            exception_type="ClientError",
            message=(
                "An error occurred (TooManyRequestsException) when calling the SendRawEmail operation: "
                "Daily message quota exceeded"
            ),
        )

        warning_mock.assert_not_called()

    def test_blacklisted_recipients_are_failed_at_once_and_logged(self) -> None:
        email, warning_mock = self._run_with_failed_attempt(
            exception_type="BlacklistedRecipientsError",
            message="Blacklisted recipients: alice@example.com",
        )

        self.assertEqual(email.status, POST_OFFICE_STATUS.failed)
        warning_mock.assert_called_once()
        self.assertEqual(warning_mock.call_args.kwargs["extra"]["post_office_email_id"], email.pk)
