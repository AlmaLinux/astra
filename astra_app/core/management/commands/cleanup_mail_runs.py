import datetime
import logging
from typing import override

from django.core.management.base import BaseCommand
from django.utils import timezone

from core.mail_attachments import delete_orphaned_post_office_attachments
from core.models import MailRun

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = (
        "Delete finished bulk mail runs, with their recipients, older than --days, "
        "then the attachments no email and no unfinished run needs."
    )

    @override
    def add_arguments(self, parser) -> None:
        parser.add_argument("--days", type=int, required=True)

    @override
    def handle(self, *args, **options) -> None:
        cutoff = timezone.now() - datetime.timedelta(days=options["days"])
        deleted, _ = MailRun.objects.filter(finished_at__lt=cutoff).delete()
        logger.info("cleanup_mail_runs: deleted %s row(s)", deleted)
        logger.info("cleanup_mail_runs: deleted %s orphaned attachment(s)", delete_orphaned_post_office_attachments())
