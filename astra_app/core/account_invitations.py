import csv
import io
import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlencode

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.urls import reverse
from post_office.models import EmailTemplate

from core.account_invitation_reconcile import persist_non_org_invitation_acceptance
from core.email_context import membership_committee_email_context
from core.freeipa.user import FreeIPAUser
from core.logging_extras import current_exception_log_fields
from core.models import AccountInvitation, AccountInvitationSend, Organization
from core.organization_claim import build_organization_claim_url
from core.public_urls import PublicBaseUrlConfigurationError, build_public_absolute_url
from core.templated_email import queue_templated_email

logger = logging.getLogger(__name__)


def normalize_invitation_email(value: str) -> str:
    return value.strip().lower()


def bulk_invitation_template_names() -> list[str]:
    return [
        name
        for name in settings.ACCOUNT_INVITATION_EMAIL_TEMPLATE_NAMES
        if name != settings.ORG_CLAIM_INVITATION_EMAIL_TEMPLATE_NAME
    ]


def _build_invitation_email_context(*, invitation: AccountInvitation, actor_username: str) -> dict[str, object]:
    invitation_token = invitation.invitation_token
    register_path = reverse("register")
    login_path = reverse("login")
    if invitation_token:
        invite_query = urlencode({"invite": invitation_token})
        register_path = f"{register_path}?{invite_query}"
        login_path = f"{login_path}?{invite_query}"

    context: dict[str, object] = {
        "full_name": invitation.full_name,
        "email": invitation.email,
        "invited_by_username": actor_username,
        "invitation_token": invitation_token,
        "register_url": build_public_absolute_url(register_path, on_missing="raise"),
        "login_url": build_public_absolute_url(login_path, on_missing="raise"),
        **membership_committee_email_context(),
    }

    if invitation.organization is not None:
        context["organization_name"] = invitation.organization.name
        context["claim_url"] = build_organization_claim_url(organization=invitation.organization)

    return context


def _send_account_invitation_email(
    *,
    invitation: AccountInvitation,
    actor_username: str,
    template_name: str,
    now: datetime,
    cc: list[str] | None = None,
    bcc: list[str] | None = None,
    reply_to: list[str] | None = None,
    reopen: bool = False,
) -> str:
    """Queue the invitation email; `reopen` also undoes a dismissal, for an explicit new invitation."""
    effective_reply_to = reply_to if reply_to else [settings.MEMBERSHIP_COMMITTEE_EMAIL]
    try:
        email = queue_templated_email(
            recipients=[invitation.email],
            sender=settings.DEFAULT_FROM_EMAIL,
            template_name=template_name,
            context=_build_invitation_email_context(
                invitation=invitation,
                actor_username=actor_username,
            ),
            cc=cc or None,
            bcc=bcc or None,
            reply_to=effective_reply_to,
        )
    except PublicBaseUrlConfigurationError as exc:
        logger.warning("Account invitation email configuration error: %s", exc)
        AccountInvitationSend.objects.create(
            invitation=invitation,
            sent_by_username=actor_username,
            sent_at=now,
            template_name=template_name,
            result=AccountInvitationSend.Result.failed,
            error_category="configuration_error",
        )
        return "config_error"
    except Exception:
        logger.exception("Failed to queue account invitation email", extra=current_exception_log_fields())
        AccountInvitationSend.objects.create(
            invitation=invitation,
            sent_by_username=actor_username,
            sent_at=now,
            template_name=template_name,
            result=AccountInvitationSend.Result.failed,
            error_category="send_error",
        )
        return "failed"

    invitation.email_template_name = template_name
    update_fields = ["email_template_name"]
    if reopen:
        invitation.dismissed_at = None
        invitation.dismissed_by_username = ""
        update_fields += ["dismissed_at", "dismissed_by_username"]
    invitation.save(update_fields=update_fields)

    AccountInvitationSend.objects.create(
        invitation=invitation,
        sent_by_username=actor_username,
        sent_at=now,
        template_name=template_name,
        post_office_email_id=email.id if email else None,
        result=AccountInvitationSend.Result.queued,
    )

    return "queued"


def send_organization_claim_invitation(
    *,
    organization: Organization,
    actor_username: str,
    recipient_email: str,
    now: datetime,
    cc: list[str] | None = None,
    bcc: list[str] | None = None,
    reply_to: list[str] | None = None,
) -> tuple[str, AccountInvitation | None]:
    normalized_email = normalize_invitation_email(recipient_email)
    if not normalized_email:
        return "invalid_email", None

    try:
        validate_email(normalized_email)
    except ValidationError:
        return "invalid_email", None

    invitation, _created = AccountInvitation.objects.get_or_create(
        email=normalized_email,
        defaults={
            "invited_by_username": actor_username,
            "email_template_name": settings.ORG_CLAIM_INVITATION_EMAIL_TEMPLATE_NAME,
            "organization": organization,
        },
    )

    if invitation.organization_id is not None and invitation.organization_id != organization.pk:
        return "conflict", invitation

    invitation.organization = organization
    invitation.invited_by_username = actor_username
    invitation.email_template_name = settings.ORG_CLAIM_INVITATION_EMAIL_TEMPLATE_NAME
    invitation.save(update_fields=["organization", "invited_by_username", "email_template_name"])

    result = _send_account_invitation_email(
        invitation=invitation,
        actor_username=actor_username,
        template_name=settings.ORG_CLAIM_INVITATION_EMAIL_TEMPLATE_NAME,
        cc=cc,
        bcc=bcc,
        reply_to=reply_to,
        now=now,
        reopen=True,
    )
    return result, invitation


def invitation_resend_blocker(invitation: AccountInvitation) -> str | None:
    """Why `invitation` must not be resent, or None.

    A dismissal survives an organization claim (which only accepts open invitations), and a
    removed representative's claim link would work again once the secret is rotated, so neither
    a dismissed invitation nor one for an already claimed organization is sent again; the
    committee sends a fresh claim invitation instead.
    """
    if invitation.dismissed_at is not None:
        return "This invitation was dismissed."
    if invitation.organization is not None and invitation.organization.status != Organization.Status.unclaimed:
        return "This organization has already been claimed."
    return None


def resolve_invitation_template_selection(
    *,
    template_names: list[str],
    selected_name: str | None,
    allow_default: bool,
) -> tuple[str | None, str | None]:
    if not template_names:
        return None, "no_templates"

    if selected_name:
        template_name = selected_name if selected_name in template_names else None
    elif allow_default:
        template_name = template_names[0]
    else:
        template_name = None
    if not template_name:
        return None, "template_invalid"
    if not EmailTemplate.objects.filter(name=template_name).exists():
        return None, "template_unavailable"
    return template_name, None


INVITATION_CSV_REQUIRED_COLUMNS = ("email",)
INVITATION_CSV_OPTIONAL_COLUMNS = ("full_name", "note")


class InvitationCsvColumnsError(ValueError):
    """The first row holds headings and none is the email column; `found` are those headings."""

    def __init__(self, found: list[str]) -> None:
        super().__init__("CSV has no email column.")
        self.found = found


def parse_invitation_csv(content: str, *, max_rows: int) -> list[dict[str, str]]:
    raw = str(content or "")
    if not raw.strip():
        raise ValueError("CSV is empty.")

    sample = raw[:64 * 1024]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel

    reader = csv.reader(io.StringIO(raw, newline=""), dialect)
    rows = [row for row in reader if any(str(cell or "").strip() for cell in row)]
    if not rows:
        raise ValueError("CSV is empty.")

    header = ["".join(ch for ch in str(cell or "").strip().lower() if ch.isalnum()) for cell in rows[0]]

    header_map: dict[int, str] = {}
    if "email" in header:
        for idx, name in enumerate(header):
            if name == "email":
                header_map[idx] = "email"
            elif name == "fullname":
                header_map[idx] = "full_name"
            elif name in {"note", "notes"}:
                header_map[idx] = "note"
    elif any("@" in row[0] for row in rows):
        # No heading row: the columns are taken by position.
        header_map = {0: "email", 1: "full_name", 2: "note"}
    else:
        # Not one address where addresses would be, so reading by position would only
        # report every line as a bad address. The headings are cut to keep the message readable.
        headings = [cell.strip() for cell in rows[0] if cell.strip()][:10]
        raise InvitationCsvColumnsError([h if len(h) <= 40 else f"{h[:40]}..." for h in headings])

    data_rows = rows[1:] if "email" in header else rows
    if max_rows > 0 and len(data_rows) > max_rows:
        raise ValueError(f"CSV exceeds the maximum of {max_rows} rows.")

    parsed: list[dict[str, str]] = []
    for row in data_rows:
        entry: dict[str, str] = {"email": "", "full_name": "", "note": ""}
        for idx, key in header_map.items():
            if idx >= len(row):
                continue
            entry[key] = str(row[idx] or "").strip()
        parsed.append(entry)

    return parsed


@dataclass(frozen=True)
class ClassifiedInvitationRow:
    email: str
    full_name: str
    note: str
    status: str
    # Why a row is invalid or existing, as a code the UI words: missing_email, invalid_email, too_long,
    # duplicate_email, has_account or accepted_invitation; empty for new and resend rows.
    reason: str
    freeipa_usernames: list[str]
    existing_invitation: AccountInvitation | None


def classify_invitation_upload_rows(
    rows: list[dict[str, str]],
    *,
    existing_invitations: dict[str, AccountInvitation],
    freeipa_lookup: Callable[[str], list[str]],
) -> tuple[list[ClassifiedInvitationRow], dict[str, int]]:
    classified_rows: list[ClassifiedInvitationRow] = []
    counts: dict[str, int] = {"new": 0, "resend": 0, "existing": 0, "invalid": 0, "duplicate": 0}
    seen: set[str] = set()

    for row in rows:
        email_raw = str(row.get("email") or "")
        full_name = str(row.get("full_name") or "")
        note = str(row.get("note") or "")
        normalized = normalize_invitation_email(email_raw)

        status = ""
        reason = ""
        matches: list[str] = []
        existing_invitation: AccountInvitation | None = None

        if not normalized:
            status = "invalid"
            reason = "missing_email"
        elif normalized in seen:
            status = "duplicate"
            reason = "duplicate_email"
        elif any(
            len(value) > AccountInvitation._meta.get_field(field).max_length
            for field, value in (("email", normalized), ("full_name", full_name))
        ):
            # The database would reject the row mid-send, after earlier rows were already queued.
            status = "invalid"
            reason = "too_long"
        else:
            seen.add(normalized)
            try:
                validate_email(normalized)
            except ValidationError:
                status = "invalid"
                reason = "invalid_email"
            else:
                matches = freeipa_lookup(normalized)
                if matches:
                    status = "existing"
                    reason = "has_account"
                else:
                    existing_invitation = existing_invitations.get(normalized)
                    if existing_invitation is not None and existing_invitation.accepted_at:
                        status = "existing"
                        reason = "accepted_invitation"
                        matches = list(existing_invitation.freeipa_matched_usernames)
                    else:
                        status = "resend" if existing_invitation is not None else "new"

        counts[status] = counts.get(status, 0) + 1
        classified_rows.append(
            ClassifiedInvitationRow(
                email=normalized or email_raw,
                full_name=full_name,
                note=note,
                status=status,
                reason=reason,
                freeipa_usernames=matches,
                existing_invitation=existing_invitation,
            )
        )

    return classified_rows, counts
def dismiss_account_invitations(
    *,
    invitations: Iterable[AccountInvitation],
    actor_username: str,
    now: datetime,
) -> int:
    updated = 0
    for invitation in invitations:
        invitation.dismissed_at = now
        invitation.dismissed_by_username = actor_username
        invitation.save(update_fields=["dismissed_at", "dismissed_by_username"])
        updated += 1
    return updated


@dataclass(frozen=True)
class AccountInvitationBulkSendSummary:
    queued: int = 0
    existing: int = 0
    invalid: int = 0
    duplicate: int = 0
    skipped_org_linked: int = 0
    config_error: int = 0
    failed: int = 0


def send_account_invitation_rows(
    rows: list[dict[str, str]],
    *,
    actor_username: str,
    template_name: str,
    now: datetime,
    existing_invitations: dict[str, AccountInvitation],
    freeipa_lookup: Callable[[str], list[str]],
    send_email: Callable[[AccountInvitation], str],
) -> AccountInvitationBulkSendSummary:
    classified_rows, _counts = classify_invitation_upload_rows(
        rows,
        existing_invitations=existing_invitations,
        freeipa_lookup=freeipa_lookup,
    )

    queued = 0
    existing = 0
    invalid = 0
    duplicate = 0
    skipped_org_linked = 0
    config_error = 0
    failed = 0

    for row in classified_rows:
        if row.status == "invalid":
            invalid += 1
            continue
        if row.status == "duplicate":
            duplicate += 1
            continue
        if row.status == "existing":
            existing += 1
            continue

        invitation = row.existing_invitation
        if invitation is None:
            invitation = AccountInvitation.objects.create(
                email=row.email,
                full_name=row.full_name,
                note=row.note,
                invited_by_username=actor_username,
                email_template_name=template_name,
            )
            existing_invitations[row.email] = invitation
        elif invitation.organization_id is not None:
            skipped_org_linked += 1
            continue

        if row.full_name:
            invitation.full_name = row.full_name
        if row.note:
            invitation.note = row.note
        invitation.invited_by_username = actor_username
        invitation.email_template_name = template_name
        invitation.save(
            update_fields=[
                "full_name",
                "note",
                "invited_by_username",
                "email_template_name",
            ]
        )

        result = send_email(invitation)
        if result == "queued":
            queued += 1
        elif result == "config_error":
            config_error += 1
        else:
            failed += 1

    return AccountInvitationBulkSendSummary(
        queued=queued,
        existing=existing,
        invalid=invalid,
        duplicate=duplicate,
        skipped_org_linked=skipped_org_linked,
        config_error=config_error,
        failed=failed,
    )


def confirm_existing_usernames(usernames: Iterable[str]) -> list[str]:
    """The given usernames that exist in FreeIPA; raises on a FreeIPA failure."""
    return sorted(FreeIPAUser.get_many(list(usernames), respect_privacy=False))


def find_account_invitation_matches(email: str) -> list[str]:
    """Existing FreeIPA usernames for the email; raises on a FreeIPA failure so an outage never reads as "no match"."""
    normalized = normalize_invitation_email(email)
    if not normalized:
        return []

    return confirm_existing_usernames(FreeIPAUser.find_usernames_by_email(normalized))


@dataclass(frozen=True)
class AccountInvitationRefreshSummary:
    pending_checked: int
    pending_updated: int
    accepted_checked: int
    accepted_updated: int
    failed: int


def refresh_pending_invitations(
    *,
    pending: Iterable[AccountInvitation],
    actor_username: str,
    now: datetime,
) -> tuple[int, int, int]:
    """Returns (updated, checked, failed); a failed lookup leaves the invitation as it was."""
    updated = 0
    checked = 0
    failed = 0
    for invitation in pending:
        checked += 1
        try:
            matches = find_account_invitation_matches(invitation.email)
        except Exception:
            failed += 1
            logger.exception("Account invitation FreeIPA lookup failed", extra=current_exception_log_fields())
            continue
        if matches:
            if persist_non_org_invitation_acceptance(
                invitation=invitation,
                matched_usernames=matches,
                actor_username=actor_username,
                now=now,
            ):
                updated += 1
        else:
            invitation.freeipa_matched_usernames = []
            invitation.freeipa_last_checked_at = now
            invitation.save(update_fields=["freeipa_matched_usernames", "freeipa_last_checked_at"])
    return updated, checked, failed


def refresh_accepted_invitations(
    *,
    accepted: Iterable[AccountInvitation],
    now: datetime,
) -> tuple[int, int, int]:
    """Returns (updated, checked, failed); a failed lookup leaves every invitation as it was."""
    updated = 0
    invitations = list(accepted)
    # One batched lookup for the whole run instead of one FreeIPA call per invitation.
    try:
        existing = confirm_existing_usernames(
            username for invitation in invitations for username in invitation.freeipa_matched_usernames
        )
    except Exception:
        logger.exception("Account invitation FreeIPA user lookup failed", extra=current_exception_log_fields())
        return updated, len(invitations), len(invitations)
    for invitation in invitations:
        if not invitation.freeipa_matched_usernames:
            continue
        confirmed = sorted({username.lower() for username in invitation.freeipa_matched_usernames}.intersection(existing))
        if not confirmed:
            invitation.accepted_at = None
            invitation.freeipa_matched_usernames = []
            invitation.freeipa_last_checked_at = now
            invitation.save(update_fields=["accepted_at", "freeipa_matched_usernames", "freeipa_last_checked_at"])
            updated += 1
            continue
        if confirmed != invitation.freeipa_matched_usernames:
            invitation.freeipa_matched_usernames = confirmed
            invitation.freeipa_last_checked_at = now
            invitation.save(update_fields=["freeipa_matched_usernames", "freeipa_last_checked_at"])
            updated += 1
    return updated, len(invitations), 0


def refresh_account_invitations(
    *,
    actor_username: str,
    now: datetime,
    pending: Iterable[AccountInvitation] | None = None,
    accepted: Iterable[AccountInvitation] | None = None,
    dry_run: bool = False,
) -> AccountInvitationRefreshSummary:
    """Refresh invitations against FreeIPA; with *dry_run*, report what would change and keep nothing.

    The dry run does the real work inside a transaction it rolls back, which also discards the
    on-commit acceptance signals, so the counts are exactly what a real run would produce.
    """
    if dry_run:
        with transaction.atomic():
            summary = refresh_account_invitations(
                actor_username=actor_username, now=now, pending=pending, accepted=accepted
            )
            transaction.set_rollback(True)
        return summary

    pending_source = pending
    if pending_source is None:
        pending_source = AccountInvitation.objects.filter(
            dismissed_at__isnull=True,
            accepted_at__isnull=True,
        ).order_by("pk")

    accepted_source = accepted
    if accepted_source is None:
        accepted_source = AccountInvitation.objects.filter(
            dismissed_at__isnull=True,
            accepted_at__isnull=False,
        ).order_by("pk")

    pending_updated, pending_checked, pending_failed = refresh_pending_invitations(
        pending=pending_source,
        actor_username=actor_username,
        now=now,
    )
    accepted_updated, accepted_checked, accepted_failed = refresh_accepted_invitations(
        accepted=accepted_source,
        now=now,
    )
    return AccountInvitationRefreshSummary(
        pending_checked=pending_checked,
        pending_updated=pending_updated,
        accepted_checked=accepted_checked,
        accepted_updated=accepted_updated,
        failed=pending_failed + accepted_failed,
    )
