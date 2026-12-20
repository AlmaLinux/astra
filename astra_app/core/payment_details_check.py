"""Tamper alert for the sponsorship invoice payment details file.

Sponsors pay whatever account the file names, so any change is reported to the FreeIPA admins:
by the daily check, and by every invoice render, which closes the window where the file is
changed and restored between two daily runs. The approved digest lives in the database
(PaymentDetailsBaseline) so a cache cull or clear can't swallow the alert.
"""

import hashlib
import logging

from django.conf import settings
from django.core.management.base import CommandError
from django.db import transaction

from core.logging_extras import current_exception_log_fields
from core.membership_notifications import admin_group_emails
from core.models import MembershipLog, PaymentDetailsBaseline
from core.templated_email import queue_templated_email

logger = logging.getLogger(__name__)

_BASELINE_PK = 1
CHANGED_PROBLEM = "The file has changed since the last check."
NO_RECORD_PROBLEM = (
    "There is no previous record of the payment details, but invoices were already issued; "
    "please confirm the file is correct."
)


def payment_details_digest(details: str) -> str:
    return hashlib.sha256(details.encode()).hexdigest()


def baseline_problem(digest: str, *, include_missing: bool) -> str | None:
    """Describe how the file differs from the approved version, or None if the admins need not hear of it.

    A version the admins were already alerted about is not reported again. Without a baseline,
    only the daily check (include_missing) reports, and only once invoices have gone out with
    details nobody recorded.
    """
    baseline = PaymentDetailsBaseline.objects.filter(pk=_BASELINE_PK).first()
    if baseline is not None and digest in (baseline.sha256, baseline.alerted_sha256):
        return None
    if baseline is not None and baseline.sha256:
        return CHANGED_PROBLEM
    issued = MembershipLog.objects.filter(
        action__in=[MembershipLog.Action.invoice_generated, MembershipLog.Action.invoice_regenerated]
    )
    if include_missing and issued.exists():
        return NO_RECORD_PROBLEM
    return None


def record_baseline(digest: str) -> None:
    # The alerted marker only de-duplicates between an alert and the next daily run: if it outlived
    # that, a version alerted once, restored and written again would never alert a second time.
    PaymentDetailsBaseline.objects.update_or_create(pk=_BASELINE_PK, defaults={"sha256": digest, "alerted_sha256": ""})


def alert_admins(problems: list[str], digest: str | None) -> None:
    """Email the FreeIPA admins, then remember the digest as reported.

    Raises when nobody could be alerted, so callers keep the old baseline and try again.
    """
    recipients = admin_group_emails()
    if not recipients:
        raise CommandError("Cannot alert about the payment details: the FreeIPA admin group has no reachable emails.")
    queue_templated_email(
        recipients=recipients,
        sender=settings.DEFAULT_FROM_EMAIL,
        template_name=settings.SPONSORSHIP_INVOICE_PAYMENT_DETAILS_ALERT_EMAIL_TEMPLATE_NAME,
        # A prefix is enough for admins to tell which version they approved.
        context={
            "path": settings.SPONSORSHIP_INVOICE_PAYMENT_DETAILS_FILE,
            "problems": problems,
            "digest": digest[:12] if digest else "",
        },
        priority="high",
    )
    if digest:
        PaymentDetailsBaseline.objects.update_or_create(pk=_BASELINE_PK, defaults={"alerted_sha256": digest})


def alert_if_payment_details_changed(details: str) -> None:
    """Called while rendering an invoice; never blocks it, and retries on the next render if the alert failed."""
    digest = payment_details_digest(details)
    problem = baseline_problem(digest, include_missing=False)
    if problem is None:
        return
    try:
        # A savepoint, so a failed alert can't poison the caller's transaction.
        with transaction.atomic():
            alert_admins([problem], digest)
    except Exception:  # noqa: BLE001  the invoice must still render; the daily check alerts again
        logger.exception(
            "payment_details_check: render-time alert failed", extra=current_exception_log_fields()
        )
