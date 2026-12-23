"""Refuse throwaway and alias email addresses.

Admins' EmailAddressRule rows win over DisposableEmailDomain, a public list downloaded daily.
"""

import logging
from dataclasses import dataclass

import requests
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_domain_name
from django.db import transaction

from core.models import DisposableEmailDomain, EmailAddressRule
from core.pinned_http import read_bounded_text
from core.text import normalize_email_domain

logger = logging.getLogger(__name__)

_FETCH_TIMEOUT_SECONDS = 10
_MAX_LIST_BYTES = 10 * 1024 * 1024


class DisposableDomainListError(RuntimeError):
    """The downloaded list can't be trusted, so the stored one stays."""


@dataclass(frozen=True)
class RefreshResult:
    total: int
    added: int
    removed: int


def is_disposable_email(email: str) -> bool:
    """Whether the address may not be used; the most specific rule decides, then the downloaded list."""
    local_part, _, raw_domain = email.strip().lower().rpartition("@")
    try:
        domain = normalize_email_domain(raw_domain)
    except UnicodeError:
        raise ValidationError("Enter a valid email address.") from None

    labels = domain.split(".")
    domains = [".".join(labels[start:]) for start in range(len(labels) - 1)]
    candidates = [f"{local_part}@{domain}", *domains]

    actions = dict(EmailAddressRule.objects.filter(value__in=candidates).values_list("value", "action"))
    for candidate in candidates:
        if candidate in actions:
            return actions[candidate] == EmailAddressRule.Action.block
    return DisposableEmailDomain.objects.filter(domain__in=domains).exists()


def validate_permanent_email(email: str) -> None:
    if is_disposable_email(email):
        # The domain alone is enough to spot a false positive.
        logger.info("Disposable email address refused domain=%s", email.rpartition("@")[2])
        raise ValidationError("Disposable and alias email addresses are not allowed. Please use your permanent address.")


def _parse_domains(text: str) -> set[str]:
    domains: set[str] = set()
    for line in text.splitlines():
        entry = line.strip()
        if not entry or entry.startswith("#"):
            continue
        try:
            domain = normalize_email_domain(entry)
            validate_domain_name(domain)
        except (UnicodeError, ValidationError):
            raise DisposableDomainListError(f"not a domain: {entry[:100]!r}") from None
        domains.add(domain)
    return domains


def refresh_disposable_domains(*, dry_run: bool) -> RefreshResult:
    """Replace the stored list with the published one, or raise and leave it untouched."""
    if not settings.DISPOSABLE_EMAIL_DOMAINS_URL:
        raise DisposableDomainListError("DISPOSABLE_EMAIL_DOMAINS_URL is not set")
    with requests.get(settings.DISPOSABLE_EMAIL_DOMAINS_URL, stream=True, timeout=_FETCH_TIMEOUT_SECONDS) as response:
        response.raise_for_status()
        text = read_bounded_text(response, _MAX_LIST_BYTES + 1)
    if len(text.encode()) > _MAX_LIST_BYTES:
        raise DisposableDomainListError(f"larger than {_MAX_LIST_BYTES} bytes")

    published = _parse_domains(text)
    if not published:
        raise DisposableDomainListError("empty")
    protected = {domain.lower() for domain in settings.DISPOSABLE_EMAIL_PROTECTED_DOMAINS}
    if not protected:
        logger.warning("DISPOSABLE_EMAIL_PROTECTED_DOMAINS is empty: a list naming a major provider would be accepted")
    if wrongly_listed := published & protected:
        raise DisposableDomainListError(f"names protected domains: {', '.join(sorted(wrongly_listed))}")

    with transaction.atomic():
        stored = set(DisposableEmailDomain.objects.values_list("domain", flat=True))
        if len(published) * 2 < len(stored):
            raise DisposableDomainListError(f"shrank from {len(stored)} to {len(published)} domains")
        added = published - stored
        removed = stored - published
        if not dry_run:
            DisposableEmailDomain.objects.filter(domain__in=removed).delete()
            DisposableEmailDomain.objects.bulk_create(
                (DisposableEmailDomain(domain=domain) for domain in added), batch_size=5000, ignore_conflicts=True
            )
    return RefreshResult(total=len(published), added=len(added), removed=len(removed))
