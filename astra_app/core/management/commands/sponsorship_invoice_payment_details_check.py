import logging
from typing import override

from django.core.exceptions import ImproperlyConfigured
from django.core.management.base import BaseCommand

from core.payment_details_check import (
    alert_admins,
    baseline_problem,
    payment_details_digest,
    record_baseline,
)
from core.sponsorship_invoices import payment_details_problems, read_payment_details

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = (
        "Alert the FreeIPA admins if the sponsorship invoice payment details file is unusable, "
        "doesn't look like bank details, or changed since the last run."
    )

    @override
    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report problems without emailing or recording the file's hash.",
        )

    @override
    def handle(self, *args, **options) -> None:
        dry_run: bool = bool(options.get("dry_run"))

        digest: str | None = None
        try:
            details = read_payment_details()
        except ImproperlyConfigured as exc:
            problems = [str(exc)]
        else:
            problems = payment_details_problems(details)
            digest = payment_details_digest(details)
            if change := baseline_problem(digest, include_missing=True):
                problems.append(change)

        if problems:
            logger.warning("sponsorship_invoice_payment_details_check: problems=%s", problems)
            if dry_run:
                logger.info("[dry-run] Would alert the FreeIPA admins.")
                return
            # Raises if nobody could be alerted; the baseline then stays put so the next run alerts again.
            alert_admins(problems, digest)
        else:
            logger.info("sponsorship_invoice_payment_details_check: ok")

        if digest and not dry_run:
            record_baseline(digest)
