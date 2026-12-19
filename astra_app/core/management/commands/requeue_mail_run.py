from typing import override

from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError

from core.models import MailRun


class Command(BaseCommand):
    help = (
        "Resume a mail run the runner gave up on (a 'Mail run failed' alert), once its cause is fixed. "
        "Only the recipients still pending are processed; nobody already emailed is emailed again, "
        "and an election start does not issue credentials again."
    )

    @override
    def add_arguments(self, parser) -> None:
        parser.add_argument("run_id", type=int)

    @override
    def handle(self, *args, **options) -> None:
        try:
            updated = (
                MailRun.objects.filter(pk=options["run_id"])
                .exclude(failure="")
                .update(finished_at=None, failure="", failed_passes=0)
            )
        except IntegrityError as exc:
            raise CommandError("A newer run of the same kind and scope is already in progress.") from exc
        if not updated:
            raise CommandError(f"Mail run {options['run_id']} does not exist or has not failed.")
        self.stdout.write(f"Mail run {options['run_id']} requeued.")
