import logging
from argparse import ArgumentParser
from typing import override

import requests
from django.core.management.base import BaseCommand, CommandError

from core.disposable_email import DisposableDomainListError, refresh_disposable_domains

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Download the public list of disposable email domains; a bad download keeps the stored list."

    @override
    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Download and check the list without storing it.",
        )

    @override
    def handle(self, *args: object, **options: object) -> None:
        dry_run = bool(options["dry_run"])
        try:
            result = refresh_disposable_domains(dry_run=dry_run)
        except (requests.RequestException, DisposableDomainListError) as error:
            raise CommandError(f"Disposable email domain list not refreshed: {error}") from error
        logger.info(
            "disposable_email_domains_refresh: %s domain(s), %s added, %s removed (dry_run=%s).",
            result.total,
            result.added,
            result.removed,
            dry_run,
        )
