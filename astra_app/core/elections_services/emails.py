import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from urllib.parse import quote

from django.conf import settings
from django.db import transaction
from django.urls import reverse
from post_office.models import Email, EmailTemplate

from core.elections_services import BallotReceipt
from core.elections_services._helpers import _json_safe
from core.email_context import (
    election_committee_email_context,
    format_email_datetime,
    user_email_context,
)
from core.freeipa.circuit_breaker import is_freeipa_availability_error
from core.freeipa.user import DegradedFreeIPAUser, FreeIPAUser
from core.logging_extras import current_exception_log_fields
from core.models import Election, VotingCredential
from core.permissions import ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE
from core.public_urls import build_public_absolute_url
from core.templated_email import (
    MailPriority,
    bulk_save_emails,
    editable_parent,
    queue_composed_email,
    queue_templated_email,
)

logger = logging.getLogger(__name__)


def _election_email_context(*, election: Election, tz_name: str | None = None) -> dict[str, object]:
    """Shared election fields for email template contexts."""
    return {
        "election_id": election.id,
        "election_name": election.name,
        "election_description": election.description,
        "election_url": election.url,
        "election_start_datetime": format_email_datetime(election.start_datetime, tz_name),
        "election_end_datetime": format_email_datetime(election.end_datetime, tz_name),
        "election_number_of_seats": election.number_of_seats,
    }


def election_vote_url(*, election: Election) -> str:
    return build_public_absolute_url(reverse("election-vote", args=[election.id]), on_missing="relative")


def election_vote_url_with_credential_fragment(
    *,
    election: Election,
    credential_public_id: str,
) -> str:
    # Use a URL fragment so the credential is not sent to the server in the
    # request line, access logs, or Referer headers.
    return election_vote_url(election=election) + f"#credential={quote(credential_public_id)}"


def ballot_verify_url(*, ballot_hash: str) -> str:
    # A fragment, like the voting credential link: it is not sent to the server, so the receipt
    # stays out of access logs and error reports.
    rel = reverse("ballot-verify") + f"#receipt={quote(ballot_hash)}"
    return build_public_absolute_url(rel, on_missing="relative")


def election_results_email_context(*, election: Election) -> dict[str, str]:
    """Where the results email sends a voter."""
    return {
        "results_url": build_public_absolute_url(
            reverse("election-detail", args=[election.id]), on_missing="relative"
        ),
        "verify_url": build_public_absolute_url(reverse("ballot-verify"), on_missing="relative"),
    }


def send_vote_receipt_email(
    *,
    election: Election,
    username: str,
    email: str,
    receipt: BallotReceipt,
    tz_name: str | None = None,
    user: FreeIPAUser | DegradedFreeIPAUser | None = None,
) -> bool:
    """Queue the voter's receipt, unless the election closed meanwhile. Returns whether it was queued.

    Rendering reads the layout's images from storage, so it runs before any lock is taken. The
    status is then checked and the email saved under the election row lock a close takes before it
    scrubs: a receipt saved after the scrub would keep the voter's address, and the ballot hash and
    nonce next to it, in the mail store.
    """
    context: dict[str, object] = {
        **user_email_context(username=username, user=user),
        **election_committee_email_context(),
        **_election_email_context(election=election, tz_name=tz_name),
        "ballot_hash": receipt.ballot.ballot_hash,
        "nonce": receipt.nonce,
        "weight": receipt.ballot.weight,
        "previous_chain_hash": receipt.ballot.previous_chain_hash,
        "chain_hash": receipt.ballot.chain_hash,
        "verify_url": ballot_verify_url(ballot_hash=receipt.ballot.ballot_hash),
    }

    context = _json_safe(context)

    receipt_email = queue_templated_email(
        recipients=[email],
        sender=settings.DEFAULT_FROM_EMAIL,
        template_name=settings.ELECTION_VOTE_RECEIPT_EMAIL_TEMPLATE_NAME,
        context=context,
        reply_to=[settings.ELECTION_COMMITTEE_EMAIL],
        commit=False,
    )

    with transaction.atomic():
        status = Election.objects.select_for_update().values_list("status", flat=True).get(pk=election.pk)
        if status != Election.Status.open:
            logger.warning("Vote receipt not queued: election %s closed meanwhile", election.id)
            return False
        bulk_save_emails([receipt_email])
    return True


def send_voting_credential_email(
    *,
    election: Election,
    username: str,
    email: str,
    credential_public_id: str,
    tz_name: str | None = None,
    user: FreeIPAUser | None = None,
    subject_template: str | None = None,
    html_template: str | None = None,
    text_template: str | None = None,
    include_credentials: bool = True,
    priority: MailPriority = "high",
    commit: bool = True,
) -> Email | None:
    context = build_voting_credential_email_context(
        election=election,
        username=username,
        credential_public_id=credential_public_id,
        tz_name=tz_name,
        user=user,
    )

    if not include_credentials:
        context.pop("credential_public_id", None)
        context.pop("vote_url_with_credential_fragment", None)

    if subject_template is not None or html_template is not None or text_template is not None:
        queued_email = queue_composed_email(
            recipients=[email],
            sender=settings.DEFAULT_FROM_EMAIL,
            subject_source=subject_template or "",
            html_source=html_template or "",
            text_source=text_template or "",
            context=context,
            reply_to=[settings.ELECTION_COMMITTEE_EMAIL],
            priority=priority,
            commit=commit,
        )
        # Keep the delivery context minimal (the rendered body already holds the
        # credential) but record who it went to, so a half-finished run can be
        # completed without emailing anyone twice.
        queued_email.context = _json_safe({"election_id": election.id, "username": username})
        if commit:
            queued_email.save(update_fields=["context"])
        return queued_email

    context = _json_safe({**context, "election_id": election.id, "username": username})
    queued_email = queue_templated_email(
        recipients=[email],
        sender=settings.DEFAULT_FROM_EMAIL,
        template_name=settings.ELECTION_VOTING_CREDENTIAL_EMAIL_TEMPLATE_NAME,
        context=context,
        reply_to=[settings.ELECTION_COMMITTEE_EMAIL],
        priority=priority,
        commit=commit,
    )
    return queued_email


def build_voting_credential_email_context(
    *,
    election: Election,
    username: str,
    credential_public_id: str,
    tz_name: str | None = None,
    user: FreeIPAUser | None = None,
) -> dict[str, object]:
    """Build template context for the emails to an election's voters."""

    return {
        **user_email_context(username=username, user=user),
        **election_committee_email_context(),
        **_election_email_context(election=election, tz_name=tz_name),
        **election_results_email_context(election=election),
        "credential_public_id": credential_public_id,
        "vote_url": election_vote_url(election=election),
        "vote_url_with_credential_fragment": election_vote_url_with_credential_fragment(
            election=election,
            credential_public_id=credential_public_id,
        ),
    }


@dataclass(frozen=True, slots=True)
class ElectionEmailRecipient:
    """One resolved recipient of an election email."""

    username: str
    email: str
    credential_public_id: str = ""
    tz_name: str | None = None
    # Loaded without privacy, so the email names a private voter even when built in a request
    # whose viewer could not see them.
    user: FreeIPAUser | None = None


def resolve_election_email_recipients(
    *,
    targets: Sequence[VotingCredential] | Sequence[object],
) -> tuple[list[ElectionEmailRecipient], int]:
    """Resolve FreeIPA accounts and addresses for credential-shaped targets.

    Returns the deliverable recipients and how many targets were skipped for
    lacking a resolvable account or email address.
    """
    usernames = [target.freeipa_username for target in targets if target.freeipa_username]
    # Pre-warm individual FreeIPA user cache entries from the all-users list so
    # that the per-voter get() calls below are instant cache hits instead of N
    # individual IPA RPC calls.
    FreeIPAUser.warm_user_cache(usernames)

    recipients: list[ElectionEmailRecipient] = []
    skipped = 0
    for target in targets:
        username = target.freeipa_username
        if not username:
            skipped += 1
            continue
        try:
            user = FreeIPAUser.get(username, respect_privacy=False)
        except Exception as exc:
            # An outage is not "no address": skipping is final, so the caller must retry instead.
            if is_freeipa_availability_error(exc):
                raise
            logger.exception(
                "election email: user lookup failed username=%s",
                username,
                extra=current_exception_log_fields(),
            )
            user = None
        if user is None or not user.email:
            skipped += 1
            continue
        recipients.append(
            ElectionEmailRecipient(
                username=username,
                email=user.email,
                credential_public_id=target.public_id,
                tz_name=user.timezone,
                user=user,
            )
        )
    return recipients, skipped


def election_run_recipients(usernames: Iterable[str]) -> list[dict[str, str]]:
    """Recipient rows of an election mail run, in username order.

    The rows' ids would otherwise keep the (shuffled) order of the credentials or of a
    "pending voters" query, which pairs a run's recipients with ballots wherever the run outlives
    the anonymization. The usernames are scrubbed at close as well; this is the second barrier.
    """
    return [{"username": username} for username in sorted(usernames)]


def election_email_spec(
    *,
    subject_template: str | None,
    html_template: str | None,
    text_template: str | None,
    include_credentials: bool,
    priority: MailPriority,
) -> dict[str, object]:
    """What the mail runner needs to render an election run's emails (see ``core.mail_runner``).

    A template of None means the default credential template.
    """
    return {
        "subject_template": subject_template,
        "html_template": html_template,
        "text_template": text_template,
        "include_credentials": include_credentials,
        "priority": priority,
    }


def resolve_election_email_template(*, election: Election) -> tuple[str, str, str]:
    """Return (subject, html, text) for the election's voting credential email.

    Uses the election's snapshot fields when populated, otherwise falls back to
    the linked EmailTemplate FK or the default named template.
    """
    if (
        election.voting_email_subject.strip()
        or election.voting_email_html.strip()
        or election.voting_email_text.strip()
    ):
        return (
            election.voting_email_subject,
            election.voting_email_html,
            election.voting_email_text,
        )

    template: EmailTemplate | None = None
    if election.voting_email_template_id is not None:
        template = election.voting_email_template
    else:
        template = EmailTemplate.objects.filter(
            name=settings.ELECTION_VOTING_CREDENTIAL_EMAIL_TEMPLATE_NAME,
        ).first()

    if template is not None:
        return (
            template.subject or "",
            template.html_content or "",
            template.content or "",
        )

    return ("", "", "")


class ElectionEmailKind(StrEnum):
    """Astra's own emails to an election's voters."""

    invitation = "invitation"
    reminder = "reminder"
    results = "results"


# A closed election has none until it is counted: the others promise a credential, and results don't exist.
_EMAIL_KINDS_BY_STATUS: dict[str, tuple[ElectionEmailKind, ...]] = {
    Election.Status.open: (ElectionEmailKind.invitation, ElectionEmailKind.reminder),
    Election.Status.tallied: (ElectionEmailKind.results,),
}

# The template variables that carry a voter's secret.
CREDENTIAL_EMAIL_SECRET_VARIABLES: frozenset[str] = frozenset(
    {"credential_public_id", "vote_url_with_credential_fragment"}
)

type EmailContent = tuple[str, str, str]  # subject, HTML, text


@dataclass(frozen=True, slots=True)
class ElectionEmail:
    kind: ElectionEmailKind
    template_id: int
    subject: str
    html_content: str
    text_content: str

    @property
    def content(self) -> EmailContent:
        return (self.subject, self.html_content, self.text_content)


def _template_content(template: EmailTemplate) -> EmailContent:
    return (template.subject or "", template.html_content or "", template.content or "")


def _normalized(content: EmailContent) -> tuple[str, ...]:
    # Browsers fold textarea newlines to CRLF, and the form strips the ends.
    return tuple(part.replace("\r\n", "\n").strip() for part in content)


def _own_email_templates() -> dict[ElectionEmailKind, EmailTemplate]:
    kind_by_name = {
        settings.ELECTION_VOTING_CREDENTIAL_EMAIL_TEMPLATE_NAME: ElectionEmailKind.invitation,
        settings.ELECTION_VOTING_REMINDER_EMAIL_TEMPLATE_NAME: ElectionEmailKind.reminder,
        settings.ELECTION_CONCLUDED_EMAIL_TEMPLATE_NAME: ElectionEmailKind.results,
    }
    templates = EmailTemplate.objects.filter(name__in=kind_by_name, default_template__isnull=True)
    return {kind_by_name[template.name]: template for template in templates}


def stored_invitation_content() -> EmailContent:
    """The default invitation as stored; empty where the database has none."""
    template = _own_email_templates().get(ElectionEmailKind.invitation)
    return ("", "", "") if template is None else _template_content(template)


def election_voter_emails(election: Election) -> list[ElectionEmail]:
    """Astra's own emails that fit the election's status, as stored.

    The invitation is the election's saved voting email, where it has one.
    """
    templates = _own_email_templates()
    saved = (election.voting_email_subject, election.voting_email_html, election.voting_email_text)
    offered: list[ElectionEmail] = []
    for kind in _EMAIL_KINDS_BY_STATUS.get(election.status, ()):
        template = templates.get(kind)
        if template is None:
            continue
        is_saved = kind == ElectionEmailKind.invitation and any(part.strip() for part in saved)
        offered.append(ElectionEmail(kind, template.pk, *(saved if is_saved else _template_content(template))))
    return offered


@dataclass(frozen=True, slots=True)
class EmailRefusal:
    message: str
    status_code: int


def voter_email_refusal(
    user: object,
    election: Election,
    *,
    template_id: int | None,
    content: EmailContent,
) -> EmailRefusal | None:
    """Why `user` may not send `content` to `election`'s voters; None if they may.

    The email may render each voter's credential, so without the system email template permission
    only a stored, unchanged text goes out: one of Astra's own that fits the election's status, or
    while open the election's saved email. Any Send Mail holder can create a template, so a
    selected template must be the one the text is stored in, and the text may only extend
    templates that are protected from such holders.
    """
    templates = _own_email_templates()
    fitting = _EMAIL_KINDS_BY_STATUS.get(election.status, ())
    if any(template.pk == template_id for kind, template in templates.items() if kind not in fitting):
        return EmailRefusal("This email doesn't fit the election's status.", 400)
    if election.status != Election.Status.open and any(
        variable in part for part in content for variable in CREDENTIAL_EMAIL_SECRET_VARIABLES
    ):
        return EmailRefusal("After the close no email may contain or promise a voting credential.", 400)
    if user.has_perm(ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE):
        return None

    stored = [(email.template_id, email.content) for email in election_voter_emails(election)]
    if election.status == Election.Status.open:
        default = templates.get(ElectionEmailKind.invitation)
        # The default text stays sendable where the election saved another, and the saved one
        # where the default template is missing.
        if default is not None:
            stored.append((default.pk, _template_content(default)))
        saved = (election.voting_email_subject, election.voting_email_html, election.voting_email_text)
        if any(part.strip() for part in saved):
            stored.append((None if default is None else default.pk, saved))
    if not any(
        _normalized(content) == _normalized(stored_content) and template_id in (None, stored_id)
        for stored_id, stored_content in stored
    ):
        return EmailRefusal("Writing a custom voting email needs the system email template permission.", 403)
    # An unchanged text still carries someone else's words if its parent can be edited.
    for part in content:
        if (parent := editable_parent(part)) is not None:
            return EmailRefusal(
                f"This email extends {parent}, which is not one of the templates Astra is set up with, "
                "so sending it needs the system email template permission.",
                403,
            )
    return None


def email_edit_allowed(
    user: object,
    election: Election | None,
    *,
    template_id: int | None,
    subject: str,
    html_content: str,
    text_content: str,
) -> bool:
    """Whether `user` may save this content as `election`'s voting email.

    The email renders each voter's credential, so writing its content needs the system email
    template permission. Without it only what is already stored may be saved: nothing, the default
    credential template, or the election's saved email. A selected template other than the
    credential template is refused, since any Send Mail holder can create one. Sending is held to
    `voter_email_refusal`, which also allows texts that would leave an invitation without credential.
    """
    if user.has_perm(ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE):
        return True

    default = EmailTemplate.objects.filter(name=settings.ELECTION_VOTING_CREDENTIAL_EMAIL_TEMPLATE_NAME).first()
    if template_id and (default is None or default.pk != template_id):
        return False

    stored = [("", "", "")]
    if default is not None:
        stored.append((default.subject or "", default.html_content or "", default.content or ""))
    if election is not None:
        stored.append((election.voting_email_subject, election.voting_email_html, election.voting_email_text))

    return _normalized((subject, html_content, text_content)) in {_normalized(parts) for parts in stored}
