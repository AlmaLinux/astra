"""Email backends used by django-post-office (see POST_OFFICE['BACKENDS'])."""

from collections.abc import Sequence
from email.message import Message, MIMEPart
from email.utils import parseaddr
from typing import override

import django_ses
from django.conf import settings
from django.core.mail import EmailMessage, EmailMultiAlternatives
from django.core.mail.backends.base import BaseEmailBackend
from django.core.mail.backends.smtp import EmailBackend as SMTPBackend
from django.db.models import Q
from django_ses.models import BlacklistedEmail


def nest_inline_images(message: EmailMessage) -> None:
    """Move inline (Content-ID) images into a multipart/related part with the HTML.

    post_office attaches them flat in multipart/mixed, next to the body. Clients
    such as Thunderbird then show them as attachments and leave `cid:` images
    in the HTML broken.
    """

    images = [part for part in message.attachments if isinstance(part, Message) and part["Content-ID"]]
    if not images or not isinstance(message, EmailMultiAlternatives):
        return

    html_alternatives = [alt for alt in message.alternatives if alt.mimetype == "text/html"]
    body = MIMEPart()
    if html_alternatives:
        body.set_content(message.body)
        body.add_alternative(html_alternatives[0].content, subtype="html")
        html_part = body.get_body(("html",))
    elif message.content_subtype == "html":
        body.set_content(message.body, subtype="html")
        html_part = body
    else:
        return

    for image in images:
        html_part.add_related(
            image.get_payload(decode=True),
            maintype=image.get_content_maintype(),
            subtype=image.get_content_subtype(),
            cid=image["Content-ID"],
            disposition="inline",
            filename=image.get_filename(),
        )

    # Django adds attachments under multipart/mixed, so the rebuilt body goes first.
    message.body = ""
    message.alternatives = []
    message.attachments = [body, *(part for part in message.attachments if not any(part is image for image in images))]


class RelatedInlineImagesMixin(BaseEmailBackend):
    @override
    def send_messages(self, email_messages: Sequence[EmailMessage]) -> int:
        for message in email_messages:
            nest_inline_images(message)
        return super().send_messages(email_messages)


class SMTPEmailBackend(RelatedInlineImagesMixin, SMTPBackend):
    pass


class BlacklistedRecipientsError(Exception):
    pass


# Marks mail that may still reach an address blacklisted for a complaint. Removed before sending.
SEND_DESPITE_COMPLAINT_HEADER = "X-Astra-Send-Despite-Complaint"

# django-ses writes the event name as the reason's first line. A row with any other reason, or none,
# counts as a bounce.
COMPLAINT_REASON = Q(reason="Complaint") | Q(reason__startswith="Complaint\n")


def _deliverable(addresses: list[str], *, despite_complaint: bool) -> list[str]:
    blacklist = BlacklistedEmail.objects.all()
    if despite_complaint:
        blacklist = blacklist.exclude(COMPLAINT_REASON)
    by_address = {address: parseaddr(address)[1].lower() for address in addresses}
    blocked = set(blacklist.filter(email__in=by_address.values()).values_list("email", flat=True))
    return [address for address in addresses if by_address[address] not in blocked]


class SESEmailBackend(RelatedInlineImagesMixin, django_ses.SESBackend):
    @override
    def send_messages(self, email_messages: Sequence[EmailMessage]) -> int:
        for message in email_messages:
            despite_complaint = SEND_DESPITE_COMPLAINT_HEADER in message.extra_headers
            # A new dict: this one is the queued Email's own, which a retry reads again.
            message.extra_headers = {
                name: value for name, value in message.extra_headers.items() if name != SEND_DESPITE_COMPLAINT_HEADER
            }
            if not settings.SES_BLACKLIST_ENABLED:
                continue
            # Sending to whoever is left would let post_office log a mail as sent although the
            # addressee never gets it. Raising makes it record a failure (send_queued_mail then
            # stops retrying it). Blacklisted CC/BCC are just dropped.
            if len(_deliverable(message.to, despite_complaint=despite_complaint)) < len(message.to):
                raise BlacklistedRecipientsError(f"Blacklisted recipients: {', '.join(message.to)}")
            message.cc = _deliverable(message.cc, despite_complaint=despite_complaint)
            message.bcc = _deliverable(message.bcc, despite_complaint=despite_complaint)
        return super().send_messages(email_messages)
