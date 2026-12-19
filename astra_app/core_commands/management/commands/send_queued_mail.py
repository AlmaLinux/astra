import logging
from typing import Any, override

from django.core.management.base import BaseCommand
from django.db import DEFAULT_DB_ALIAS, connection, connections
from post_office.mail import get_queued
from post_office.management.commands.send_queued_mail import Command as PostOfficeCommand
from post_office.models import STATUS as POST_OFFICE_STATUS
from post_office.models import Email as PostOfficeEmail
from post_office.models import Log as PostOfficeLog

from core.mail_backends import BlacklistedRecipientsError
from core.post_office_alerts import emit_final_send_failure_alerts

logger = logging.getLogger(__name__)

# Stops two runs from sending the same queued email concurrently. The systemd timer
# cannot overlap itself, but a manual run (or run_send_queued_mail()) in the other app
# container has its own post_office file lock, so this database lock is what excludes it.
_LOCK_KEY_1 = 189402183
_LOCK_KEY_2 = 915734211


def _emit_new_bulk_failure_alerts(previous_log_id: int) -> None:
    # post_office has no per-exception retry policy, and retrying a mail whose addressee
    # is blacklisted can never succeed, so fail those now to alert on them below.
    PostOfficeEmail.objects.filter(
        status=POST_OFFICE_STATUS.requeued,
        logs__pk__gt=previous_log_id,
        logs__exception_type=BlacklistedRecipientsError.__name__,
    ).update(status=POST_OFFICE_STATUS.failed)

    # django-post-office writes queued-send logs with bulk_create(), so post_save
    # never fires for the production failed-delivery path.
    emit_final_send_failure_alerts(
        PostOfficeLog.objects.filter(
            pk__gt=previous_log_id,
            status=POST_OFFICE_STATUS.failed,
            email__status=POST_OFFICE_STATUS.failed,
        )
        .select_related("email")
        .order_by("pk")
    )


def _run_delegate_and_emit_alerts(*args: Any, **options: Any) -> Any:
    if not get_queued().exists():
        return 0

    previous_log_id = PostOfficeLog.objects.order_by("-pk").values_list("pk", flat=True).first() or 0
    result = PostOfficeCommand().handle(*args, **options)
    _emit_new_bulk_failure_alerts(previous_log_id)
    return result


class Command(BaseCommand):
    help = PostOfficeCommand.help

    @override
    def add_arguments(self, parser) -> None:
        PostOfficeCommand().add_arguments(parser)

    @override
    def handle(self, *args: Any, **options: Any) -> Any:
        options.setdefault("log_level", 2)
        if connection.vendor != "postgresql":
            return _run_delegate_and_emit_alerts(*args, **options)

        # post_office closes the default connection after every batch, which would drop a
        # session-level lock held on it. This connection is not in `connections`, so nothing
        # else touches it, and closing it in `finally` releases the lock.
        lock_connection = connections.create_connection(DEFAULT_DB_ALIAS)
        try:
            with lock_connection.cursor() as cursor:
                cursor.execute(
                    "SELECT pg_try_advisory_lock(%s, %s)",
                    [_LOCK_KEY_1, _LOCK_KEY_2],
                )
                row = cursor.fetchone()
                lock_acquired = bool(row and row[0])

            if not lock_acquired:
                logger.info("send_queued_mail: previous run still active; skipping")
                return 0

            return _run_delegate_and_emit_alerts(*args, **options)
        finally:
            lock_connection.close()
