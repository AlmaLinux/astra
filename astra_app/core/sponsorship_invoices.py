"""Sponsorship invoices: rendered once per billed term with WeasyPrint and cached in storage.

The layout lives in a repo template and the bank details in a root-owned file on the
server, so nobody can change where sponsors send money through Astra itself.
"""

import datetime
import hashlib
import logging
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import override
from urllib.parse import urlsplit
from urllib.request import url2pathname

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import transaction
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from weasyprint import HTML
from weasyprint.urls import URLFetcher, URLFetcherResponse

from core.country_codes import country_name_from_code
from core.logging_extras import current_exception_log_fields
from core.mail_attachments import MailAttachment
from core.membership import term_membership_request
from core.membership_dues import discount_percent, effective_dues_usd
from core.membership_notes import add_note
from core.models import Membership, MembershipLog, Organization
from core.public_urls import build_public_absolute_url
from core.storage import INVOICE_STORAGE_DIR

logger = logging.getLogger(__name__)

# The invoice is a single page, so billing notes longer than this are cut off rather
# than pushing the rest of it onto a second page.
BILLING_NOTES_MAX_LINES = 8

INVOICE_ASSETS_DIR = Path(__file__).resolve().parent / "static" / "core" / "invoices"


class InvoiceTerm(StrEnum):
    """Which membership term an invoice bills."""

    # The term just granted: sent with approval emails.
    current = "current"
    # The term starting when the membership expires: sent with renewal reminders.
    renewal = "renewal"


def invoice_eligible(membership: Membership) -> bool:
    return (
        membership.target_organization_id is not None
        # In-kind sponsors whose dues are fully waived are never invoiced.
        and effective_dues_usd(membership) > 0
    )


def _term_dates(membership: Membership, term: InvoiceTerm) -> tuple[datetime.date, datetime.date]:
    """The (start, end) dates of the billed term."""
    validity = datetime.timedelta(days=settings.MEMBERSHIP_VALIDITY_DAYS)
    renewal_start = membership.expires_at.astimezone(datetime.UTC).date()
    if term == InvoiceTerm.renewal:
        return renewal_start, renewal_start + validity
    return renewal_start - validity, renewal_start


def invoice_number(membership: Membership, term: InvoiceTerm) -> str:
    term_start, _ = _term_dates(membership, term)
    # Random-looking but derived from what is billed, without storing anything: every
    # reminder, and the renewed term's invoice, arrive at the same number (and stored PDF),
    # while any change to the bill gets a new one.
    billed = (
        f"{membership.target_organization_id}:{membership.membership_type_id}:"
        f"{term_start.isoformat()}:{effective_dues_usd(membership)}"
    )
    digits = int.from_bytes(hashlib.sha256(billed.encode()).digest()[:8]) % 1_000_000
    return f"{membership.target_organization_id:04d}-{term_start.year}-{digits:06d}"


def invoice_filename(number: str) -> str:
    return f"AlmaLinux_OS_Foundation_Invoice_{number}.pdf"


def invoice_storage_key(organization: Organization, number: str) -> str:
    # Keyed by the number, so a changed bill never reuses a stale PDF, and the
    # membership log can find the PDF from the number alone after the term ends.
    return f"{INVOICE_STORAGE_DIR}/{organization.invoice_token}/{invoice_filename(number)}"


def invoice_download_path(organization: Organization, number: str) -> str:
    """The authenticated Astra route serving the stored PDF; the only link handed out for invoices.

    The storage key stays as it was, so links sent before this route existed keep working.
    """
    return reverse("organization-sponsorship-invoice", args=[organization.pk, number])


def read_payment_details() -> str:
    path = settings.SPONSORSHIP_INVOICE_PAYMENT_DETAILS_FILE
    if not path:
        raise ImproperlyConfigured("SPONSORSHIP_INVOICE_PAYMENT_DETAILS_FILE is not set.")
    try:
        details = Path(path).read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ImproperlyConfigured(f"Cannot read SPONSORSHIP_INVOICE_PAYMENT_DETAILS_FILE ({path}): {exc}") from exc
    if not details:
        raise ImproperlyConfigured(f"SPONSORSHIP_INVOICE_PAYMENT_DETAILS_FILE ({path}) is empty.")
    return details


# A payment-details file without these is almost certainly the wrong file or truncated.
PAYMENT_DETAILS_REQUIRED_PHRASES = ("Bank", "Account Number")


def payment_details_problems(details: str) -> list[str]:
    return [
        f'The file does not mention "{phrase}".'
        for phrase in PAYMENT_DETAILS_REQUIRED_PHRASES
        if phrase.casefold() not in details.casefold()
    ]


def render_invoice_html(membership: Membership, term: InvoiceTerm) -> str:
    organization = membership.target_organization
    region = " ".join(part for part in (organization.state, organization.postal_code) if part)
    address_lines = [
        line
        for line in (
            organization.street,
            ", ".join(part for part in (organization.city, region) if part),
            country_name_from_code(organization.country_code) if organization.country_code else "",
        )
        if line
    ]
    term_start, term_end = _term_dates(membership, term)
    list_price = membership.membership_type.annual_dues_usd
    amount_due = effective_dues_usd(membership)
    discount = list_price - amount_due

    # Imported here: membership_notifications, which the alert needs, imports this module.
    from core.payment_details_check import alert_if_payment_details_changed

    payment_details = read_payment_details()
    alert_if_payment_details_changed(payment_details)

    return render_to_string(
        "core/sponsorship_invoice.html",
        {
            "invoice_number": invoice_number(membership, term),
            # Reminders start months before renewal; dating the invoice on issue keeps it payable now.
            "invoice_date": timezone.now().astimezone(datetime.UTC).date(),
            "organization": organization,
            "address_lines": address_lines,
            "membership_type_name": membership.membership_type.name,
            "list_price_usd": f"${list_price:,}",
            "discount_usd": f"-${discount:,}" if discount else "",
            "discount_percent": discount_percent(list_price, amount_due),
            "amount_due_usd": f"${amount_due:,}",
            "term_start_date": term_start,
            "term_end_date": term_end,
            "payment_details": payment_details,
            "billing_notes_max_lines": BILLING_NOTES_MAX_LINES,
        },
    )


class InvoiceAssetFetcher(URLFetcher):
    """Serve only the images bundled with the invoice template.

    Blocks network, storage and arbitrary local file access, so nothing that ends
    up in the rendered HTML can make the renderer fetch other resources.
    """

    @override
    def fetch(self, url: str, headers: dict[str, str] | None = None) -> URLFetcherResponse:
        parts = urlsplit(url)
        if parts.scheme != "file" or not Path(url2pathname(parts.path)).resolve().is_relative_to(INVOICE_ASSETS_DIR):
            raise ValueError(f"Invoices may only load bundled assets, refused: {url}")
        return super().fetch(url, headers)


def render_invoice_pdf(membership: Membership, term: InvoiceTerm) -> bytes:
    return HTML(
        string=render_invoice_html(membership, term),
        base_url=f"{INVOICE_ASSETS_DIR.as_uri()}/",
        url_fetcher=InvoiceAssetFetcher(),
    ).write_pdf()


def get_or_create_invoice_pdf(
    membership: Membership,
    term: InvoiceTerm,
    *,
    actor_username: str,
    regenerate: bool = False,
) -> bytes:
    """Return the stored invoice PDF, rendering and storing it first if needed.

    Regenerating overwrites the PDF in place: same number, same link. Every render is
    logged and noted for the committee, since each one may bill different amounts or
    details under that number, and the organization page stops offering the invoice
    once the sponsorship expires.
    """

    number = invoice_number(membership, term)
    key = invoice_storage_key(membership.target_organization, number)
    if not regenerate:
        try:
            with default_storage.open(key, "rb") as stored:
                return stored.read()
        except FileNotFoundError:
            pass

    pdf = render_invoice_pdf(membership, term)
    # Delete first: storages without overwrite would otherwise save under a
    # suffixed name, breaking the link already sent to the sponsor.
    default_storage.delete(key)
    default_storage.save(key, ContentFile(pdf))

    amount_due = effective_dues_usd(membership)
    term_request = term_membership_request(
        membership_type=membership.membership_type,
        target_organization=membership.target_organization,
    )
    with transaction.atomic():
        MembershipLog.objects.create(
            actor_username=actor_username,
            target_organization=membership.target_organization,
            membership_type=membership.membership_type,
            membership_request=term_request,
            action=MembershipLog.Action.invoice_regenerated if regenerate else MembershipLog.Action.invoice_generated,
            invoice_number=number,
        )
        if term_request is not None:
            term_start, term_end = _term_dates(membership, term)
            add_note(
                membership_request=term_request,
                username=actor_username,
                content=(
                    f"Invoice [{number}]({invoice_download_path(membership.target_organization, number)}) for ${amount_due:,} "
                    f"(term {term_start.isoformat()} to {term_end.isoformat()}) "
                    f"{'regenerated' if regenerate else 'generated'}."
                ),
            )
    return pdf


@dataclass(frozen=True)
class InvoiceEmailParts:
    cc: list[str] | None
    context: dict[str, str]
    # Both unset when the invoice could not be produced.
    pdf: bytes | None = None
    # Where the PDF is stored, for handing it to Send Mail as a pre-attached file.
    attachment: MailAttachment | None = None

    @property
    def attachments(self) -> dict[str, object] | None:
        """The invoice in post_office's attachments format, for queued emails."""
        if self.pdf is None or self.attachment is None:
            return None
        return {self.attachment.name: {"file": ContentFile(self.pdf), "mimetype": self.attachment.mimetype}}


def invoice_email_parts(
    membership: Membership,
    term: InvoiceTerm,
    *,
    recipient: str,
    cc: list[str] | None,
    actor_username: str,
) -> InvoiceEmailParts:
    """Attach the invoice to an outgoing email and copy the business contact, who usually pays.

    Invoice failures are logged and leave the email without an attachment: the
    email itself matters more than the invoice.
    """

    business_email = membership.target_organization.business_contact_email.strip()
    if business_email and business_email not in {recipient, *(cc or [])}:
        cc = [*(cc or []), business_email]

    try:
        pdf = get_or_create_invoice_pdf(membership, term, actor_username=actor_username)
    except Exception:
        logger.exception(
            "Failed to generate sponsorship invoice org_id=%s membership_id=%s term=%s",
            membership.target_organization_id,
            membership.pk,
            term,
            extra=current_exception_log_fields(),
        )
        return InvoiceEmailParts(cc=cc, context={})

    number = invoice_number(membership, term)
    key = invoice_storage_key(membership.target_organization, number)
    return InvoiceEmailParts(
        cc=cc,
        context={
            # Empty without PUBLIC_BASE_URL, which hides the template's link block; the PDF is attached anyway.
            "invoice_url": build_public_absolute_url(
                invoice_download_path(membership.target_organization, number), on_missing="empty"
            ),
            "invoice_number": number,
        },
        pdf=pdf,
        attachment=MailAttachment(
            key=key,
            name=invoice_filename(number),
            mimetype="application/pdf",
            size=len(pdf),
        ),
    )
