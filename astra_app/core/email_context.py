import datetime
import html
import logging
from email.utils import parseaddr
from typing import TYPE_CHECKING
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.urls import reverse
from django.utils import timezone
from django.utils.safestring import SafeString, mark_safe

from core.freeipa.user import DegradedFreeIPAUser, FreeIPAUser
from core.public_urls import build_public_absolute_url, normalize_public_base_url

if TYPE_CHECKING:
    from core.models import Membership, Organization


logger = logging.getLogger(__name__)


def user_email_context(
    *,
    username: str,
    user: FreeIPAUser | DegradedFreeIPAUser | None = None,
    respect_privacy: bool = True,
) -> dict[str, str]:
    """Return canonical user variables for templated emails, from *user* when the caller
    already has it, else looked up by *username*.

    The email templates assume these variables exist, even if blank:
    - username
    - first_name
    - last_name
    - full_name
    - email

    We intentionally do not expose `displayname` to templates. Delivery paths pass
    respect_privacy=False: privacy hides a profile from viewers, but the user's own
    email must still reach them.
    """

    if user is None and username:
        try:
            user = FreeIPAUser.get(username, respect_privacy=respect_privacy)
        except Exception as exc:  # noqa: BLE001  the email still goes out, with degraded context
            logger.warning(
                "Email context degraded due to FreeIPA lookup failure",
                extra={
                    "event": "astra.email.context.degraded",
                    "component": "email",
                    "outcome": "warning",
                    "template_name": "unknown",
                    "reason_code": exc.__class__.__name__,
                    "freeipa_operation": "FreeIPAUser.get",
                    "correlation_id": "email_context.user_email_context",
                },
            )
    if user is None:
        return {"username": username, "first_name": "", "last_name": "", "full_name": username, "email": ""}

    return {
        "username": user.username,
        "first_name": user.first_name,
        "last_name": user.last_name,
        "full_name": user.full_name,
        "email": user.email,
    }


def organization_email_context_from_organization(*, organization: Organization) -> dict[str, str]:
    """Return canonical organization variables for sponsor-facing templated emails.

    The email templates assume these variables exist, even if blank:
    - business_contact_name, business_contact_email
    - pr_marketing_contact_name, pr_marketing_contact_email
    - technical_contact_name, technical_contact_email
    """

    return {
        "business_contact_name": organization.business_contact_name,
        "business_contact_email": organization.business_contact_email,
        "pr_marketing_contact_name": organization.pr_marketing_contact_name,
        "pr_marketing_contact_email": organization.pr_marketing_contact_email,
        "technical_contact_name": organization.technical_contact_name,
        "technical_contact_email": organization.technical_contact_email,
    }


def organization_sponsor_email_context(*, organization: Organization) -> dict[str, str | int]:
    """Return sponsor email context: the organization (its id keys the notification de-duplication),
    its contact fields, and the representative's user variables."""

    return {
        "organization_id": organization.pk,
        "organization_name": organization.name,
        **organization_email_context_from_organization(organization=organization),
        **user_email_context(username=organization.representative, respect_privacy=False),
    }


def membership_committee_email_context() -> dict[str, str]:
    return {
        "membership_committee_email": settings.MEMBERSHIP_COMMITTEE_EMAIL,
    }


def election_committee_email_context() -> dict[str, str]:
    return {
        "election_committee_email": settings.ELECTION_COMMITTEE_EMAIL,
    }


def support_email_address() -> str:
    """Where "Contact Support" goes: the address the application sends from."""
    return parseaddr(settings.DEFAULT_FROM_EMAIL)[1].strip()


def system_email_context() -> dict[str, str]:
    public_base_url = normalize_public_base_url(settings.PUBLIC_BASE_URL)
    register_url = build_public_absolute_url(reverse("register"), on_missing="empty")
    login_url = build_public_absolute_url(reverse("login"), on_missing="empty")
    return {
        "public_base_url": public_base_url,
        "register_url": register_url,
        "login_url": login_url,
        "password_reset_url": build_public_absolute_url(reverse("password-reset"), on_missing="empty"),
        "support_url": f"mailto:{support_email_address()}",
    }


def membership_term_email_context(*, membership: Membership) -> dict[str, str]:
    """The term a membership runs for, as the member's page shows it, and the link to that page."""
    organization = membership.target_organization
    path = (
        reverse("user-profile", args=[membership.target_username])
        if organization is None
        else reverse("organization-detail", args=[organization.pk])
    )
    # Calendar dates in UTC, in the one style the pages use: "Mar 6, 2026".
    start, end = (
        f"{moment:%b} {moment.day}, {moment.year}"
        for moment in (value.astimezone(datetime.UTC) for value in (membership.created_at, membership.expires_at))
    )
    context = {
        "membership_start_date": start,
        "membership_end_date": end,
        "membership_url": build_public_absolute_url(path, on_missing="relative"),
    }
    if organization is not None:
        context["membership_held_by_organization"] = "yes"
    return context


def format_email_datetime(dt: datetime.datetime | None, tz_name: str | None = None) -> str:
    """A moment as every email shows it, e.g. "Mar 06, 2026 14:00 (Europe/Madrid)", in the
    recipient's timezone (UTC when unknown or invalid); "" for no moment."""
    if dt is None:
        return ""
    name = (tz_name or "").strip() or "UTC"
    try:
        tz = ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        name, tz = "UTC", ZoneInfo("UTC")
    return f"{dt.astimezone(tz):%b %d, %Y %H:%M} ({name})"


def token_email_context(
    *,
    url_name: str,
    url_key: str,
    token: str,
    ttl_seconds: int,
) -> dict[str, str | int]:
    """The link and expiry variables for an emailed single-use token link."""
    valid_until = timezone.now() + datetime.timedelta(seconds=ttl_seconds)
    return {
        url_key: build_public_absolute_url(reverse(url_name)) + f"?token={quote(token)}",
        "ttl_minutes": max(1, int((ttl_seconds + 59) / 60)),
        # Date and time, as the expiry can roll into the next day.
        "valid_until_utc": format_email_datetime(valid_until),
    }


def freeform_message_email_context(*, key: str, value: str) -> dict[str, str | SafeString]:
        """Return email context values for freeform user-provided text.

        We need two variants:
        - `<key>_text`: rendered into text/plain without HTML entity escaping.
        - `<key>_html`: rendered into text/html safely, without showing HTML entities
            for common punctuation like apostrophes.

        The base `<key>` is retained for backwards compatibility with existing
        templates.
        """

        normalized = html.unescape(str(value or "").strip())
        html_escaped = html.escape(normalized, quote=False)

        return {
                key: normalized,
                f"{key}_text": mark_safe(normalized),
                f"{key}_html": mark_safe(html_escaped),
        }
