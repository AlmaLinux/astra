import logging
from argparse import ArgumentParser
from typing import override

from django.core.management.base import BaseCommand

from core.freeipa.stageuser import sweep_stage_users

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Delete abandoned FreeIPA stage users, freeing the usernames and emails they hold."

    @override
    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Show which stage users would be deleted without deleting them.",
        )

    @override
    def handle(self, *args: object, **options: object) -> None:
        dry_run = bool(options["dry_run"])
        result = sweep_stage_users(dry_run=dry_run)
        logger.info(
            "stageuser_cleanup: %s %s stage user(s); %s %s undated stage user(s) (dry_run=%s).",
            "would delete" if dry_run else "deleted",
            len(result.deleted),
            "would stamp" if dry_run else "stamped",
            len(result.stamped),
            dry_run,
        )
