import datetime
import logging
import secrets
from collections.abc import Iterable

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Count, Q, QuerySet, Sum
from django.db.models.functions import TruncDay
from post_office.models import STATUS as POST_OFFICE_STATUS
from post_office.models import Email, RecipientDeliveryStatus

from core import signals as astra_signals
from core.election_chain import (
    election_genesis_hash,
    next_chain_hash,
)
from core.elections_eligibility import eligible_voters_from_memberships
from core.elections_services import (
    BallotReceipt,
    ElectionError,
    ElectionNotClosedError,
    ElectionNotOpenError,
    InvalidBallotError,
    InvalidCredentialError,
)
from core.elections_services.manifest import candidate_username_by_id_map, election_count_config
from core.logging_extras import current_exception_log_fields
from core.models import (
    AuditLogEntry,
    Ballot,
    Election,
    ElectionRoll,
    MailRunKind,
    MailRunRecipient,
    VotingCredential,
)
from core.rate_limit import clear_rate_limit

_MAX_RANKING_SIZE = 500
VOTE_SUBMIT_RATE_LIMIT_SCOPE = "elections.vote_submit"

logger = logging.getLogger(__name__)

START_TRANSITION_CREDENTIAL_ISSUANCE_ERROR = (
    "Voting credentials can only be issued during election start (draft -> open)."
)


def _sanitize_ranking(*, election: Election, ranking: list[int]) -> list[int]:
    if not ranking:
        raise InvalidBallotError("Invalid ballot: ranking is required")

    if len(ranking) > _MAX_RANKING_SIZE:
        raise InvalidBallotError(f"Ranking too long ({len(ranking)} entries; max {_MAX_RANKING_SIZE}).")

    # The slate the election started with: a candidate row added since is not on the ballot.
    allowed = set(candidate_username_by_id_map(election=election))

    seen: set[int] = set()
    duplicates: set[int] = set()
    invalid: set[int] = set()

    for cid in ranking:
        if cid in seen:
            duplicates.add(cid)
        else:
            seen.add(cid)

        if cid not in allowed:
            invalid.add(cid)

    if invalid:
        raise InvalidBallotError("Invalid ballot: contains candidates not in this election")

    if duplicates:
        raise InvalidBallotError("Invalid ballot: duplicate candidates")

    return ranking


def election_quorum_status(*, election: Election) -> dict[str, int | bool]:
    """Return the election's current quorum/turnout status.

    Prefer issued credentials when they exist, since they represent the
    election's frozen eligibility snapshot.
    """

    quorum_percent = int(election_count_config(election=election)["quorum"] or 0)

    credentials_qs = VotingCredential.objects.filter(election=election, weight__gt=0)
    if election.status != Election.Status.draft:
        cred_agg = credentials_qs.aggregate(voters=Count("id"), votes=Sum("weight"))
        eligible_voter_count = int(cred_agg.get("voters") or 0)
        eligible_vote_weight_total = int(cred_agg.get("votes") or 0)
    else:
        eligible = eligible_voters_from_memberships(election=election)
        eligible_voter_count = len(eligible)
        eligible_vote_weight_total = sum(v.weight for v in eligible)

    ballot_agg = Ballot.objects.for_election(election=election).final().aggregate(
        ballots=Count("id"),
        weight_total=Sum("weight"),
    )
    participating_voter_count = int(ballot_agg.get("ballots") or 0)
    participating_vote_weight_total = int(ballot_agg.get("weight_total") or 0)

    required_participating_voter_count = 0
    required_participating_vote_weight_total = 0
    if quorum_percent > 0 and eligible_voter_count > 0:
        # Ceil(eligible * pct / 100) with integer arithmetic.
        required_participating_voter_count = (
            eligible_voter_count * quorum_percent + 99
        ) // 100
    if quorum_percent > 0 and eligible_vote_weight_total > 0:
        required_participating_vote_weight_total = (
            eligible_vote_weight_total * quorum_percent + 99
        ) // 100

    quorum_met = bool(
        required_participating_voter_count
        and required_participating_vote_weight_total
        and participating_voter_count >= required_participating_voter_count
        and participating_vote_weight_total >= required_participating_vote_weight_total
    )

    return {
        "quorum_percent": quorum_percent,
        "quorum_required": bool(quorum_percent > 0),
        "quorum_met": quorum_met,
        "required_participating_voter_count": required_participating_voter_count,
        "required_participating_vote_weight_total": required_participating_vote_weight_total,
        "eligible_voter_count": eligible_voter_count,
        "eligible_vote_weight_total": eligible_vote_weight_total,
        "participating_voter_count": participating_voter_count,
        "participating_vote_weight_total": participating_vote_weight_total,
    }


def require_quorum_or_confirmation(*, election: Election, confirm_without_quorum: bool) -> None:
    """Refuse to end or count an election whose quorum is unmet unless the caller confirmed it."""
    quorum = election_quorum_status(election=election)
    if quorum["quorum_required"] and not quorum["quorum_met"] and not confirm_without_quorum:
        raise ElectionError(
            f"Quorum is not met: {quorum['participating_voter_count']} of "
            f"{quorum['required_participating_voter_count']} required voters have voted. "
            "Confirm that you want to proceed without quorum."
        )


def pending_voter_credentials(*, election: Election) -> QuerySet[VotingCredential]:
    """Credentials of pending voters: those who have not submitted any ballot yet.

    Only meaningful while the election is open: closing anonymizes the
    credentials, after which voters can no longer be told apart.
    """
    return (
        VotingCredential.objects.filter(election=election)
        .exclude(freeipa_username__isnull=True)
        .exclude(public_id__in=Ballot.objects.for_election(election=election).values("credential_public_id"))
    )


@transaction.atomic
def submit_ballot(*, election: Election, credential_public_id: str, ranking: list[int]) -> BallotReceipt:
    """Record a voter's ranking for an election.

    Status enforcement: the election row is fetched under SELECT FOR UPDATE so
    that a concurrent `close_election()` call cannot race past this check.  Any
    status other than ``open`` raises `ElectionNotOpenError` and no Ballot row
    is created or modified.

    Receipt / coercion-resistance note:
    The returned `BallotReceipt` contains `(ballot_hash, nonce, chain_hash)`.  A
    voter who discloses their ranking, credential public ID, and nonce to a third
    party allows that party to recompute the hash and confirm consistency with the
    published receipt.  This provides *inclusion verifiability*, not coercion
    resistance: receipts can be used to prove how a specific ballot was ranked.
    The system does not implement mechanisms to deny or obscure a submitted ranking.
    """
    election = Election.objects.select_for_update().get(pk=election.pk)
    if election.status != Election.Status.open:
        raise ElectionNotOpenError("election is not open")

    try:
        credential = VotingCredential.objects.select_for_update().get(
            election=election,
            public_id=credential_public_id,
        )
    except VotingCredential.DoesNotExist as exc:
        raise InvalidCredentialError("invalid credential") from exc

    sanitized_ranking = _sanitize_ranking(election=election, ranking=ranking)
    weight = int(credential.weight)

    # Include a random nonce in the hash input so identical re-submissions get
    # distinct receipts. This nonce is intentionally not stored.
    nonce = secrets.token_hex(16)
    ballot_hash = Ballot.compute_hash(
        election_id=election.id,
        credential_public_id=credential_public_id,
        ranking=sanitized_ranking,
        weight=weight,
        nonce=nonce,
    )

    current = (
        Ballot.objects.select_for_update()
        .for_election(election=election)
        .final()
        .filter(credential_public_id=credential_public_id)
        .order_by("-id")
        .first()
    )
    # The replaced receipt goes into the chain hash, so the counted set is fixed by the chain.
    supersedes_ballot_hash = current.ballot_hash if current is not None else ""

    last_chain_hash = Ballot.objects.latest_chain_head_hash_for_election(election=election)
    previous_chain_hash = str(last_chain_hash or election_genesis_hash(election=election))
    chain_hash = next_chain_hash(
        election=election,
        previous_chain_hash=previous_chain_hash,
        ballot_hash=ballot_hash,
        ranking=sanitized_ranking,
        weight=weight,
        supersedes=supersedes_ballot_hash,
    )

    if current is None:
        ballot = Ballot.objects.create(
            election=election,
            credential_public_id=credential_public_id,
            ranking=sanitized_ranking,
            weight=weight,
            ballot_hash=ballot_hash,
            previous_chain_hash=previous_chain_hash,
            chain_hash=chain_hash,
        )
    else:
        # We need to avoid violating the partial unique constraint on
        # (election, credential_public_id) where superseded_by IS NULL.
        # Create the new ballot in a temporary state, then flip the pointers.
        ballot = Ballot.objects.create(
            election=election,
            credential_public_id=credential_public_id,
            ranking=sanitized_ranking,
            weight=weight,
            ballot_hash=ballot_hash,
            previous_chain_hash=previous_chain_hash,
            chain_hash=chain_hash,
            superseded_by=current,
        )

        Ballot.objects.filter(pk=current.pk).update(superseded_by=ballot)
        Ballot.objects.filter(pk=ballot.pk).update(superseded_by=None)
        ballot.refresh_from_db(fields=["superseded_by"])

    payload: dict[str, object] = {"ballot_hash": ballot_hash}
    if supersedes_ballot_hash:
        payload["supersedes_ballot_hash"] = supersedes_ballot_hash

    AuditLogEntry.objects.create(
        election=election,
        event_type="ballot_submitted",
        payload=payload,
        is_public=False,
    )

    def _evaluate_quorum_after_commit() -> None:
        try:
            # Under the election lock, so a close either finished (and the row below gets the
            # date only, like the ones it scrubbed) or waits until this entry exists.
            with transaction.atomic():
                committed_election = (
                    Election.objects.select_for_update()
                    .only("id", "status", "quorum", "number_of_seats", "chain_version", "config_manifest")
                    .get(pk=election.id)
                )
                status = election_quorum_status(election=committed_election)
                required_participating_voter_count = int(status["required_participating_voter_count"])
                required_participating_vote_weight_total = int(status["required_participating_vote_weight_total"])
                quorum_met = bool(status["quorum_met"])
                created = False
                if required_participating_voter_count and required_participating_vote_weight_total and quorum_met:
                    # Never attested: Rekor is public, and the product hides quorum until the election closes.
                    entry, created = AuditLogEntry.objects.get_or_create(
                        election=committed_election,
                        event_type="quorum_reached",
                        defaults={"payload": status, "is_public": True},
                    )
                    if created and committed_election.status != Election.Status.open:
                        AuditLogEntry.objects.filter(pk=entry.pk).update(
                            timestamp=TruncDay("timestamp", tzinfo=datetime.UTC)
                        )
            if created and committed_election.status == Election.Status.open:
                astra_signals.election_quorum_met.send(
                    sender=Election,
                    election=committed_election,
                )
        except Exception:
            logger.exception(
                "Deferred quorum evaluation failed for election_id=%s",
                election.id,
                extra=current_exception_log_fields(),
            )

    transaction.on_commit(_evaluate_quorum_after_commit)

    return BallotReceipt(
        ballot=ballot,
        nonce=nonce,
    )


@transaction.atomic
def _issue_voting_credential(
    *,
    election: Election,
    freeipa_username: str,
    weight: int,
) -> VotingCredential:
    if not freeipa_username.strip():
        raise ElectionError("freeipa_username is required")
    if weight <= 0:
        raise ElectionError("weight must be positive")
    if election.status != Election.Status.open:
        raise ElectionError("cannot issue credentials unless election is open")

    try:
        credential = VotingCredential.objects.select_for_update().get(
            election=election,
            freeipa_username=freeipa_username,
        )
    except VotingCredential.DoesNotExist:
        credential = None

    if credential is not None:
        if credential.weight != weight:
            logger.warning(
                "Election %s credential weight is immutable after issuance: username=%s existing=%s requested=%s",
                election.id,
                freeipa_username,
                credential.weight,
                weight,
            )
        return credential

    while True:
        public_id = VotingCredential.generate_public_id()
        try:
            return VotingCredential.objects.create(
                election=election,
                public_id=public_id,
                freeipa_username=freeipa_username,
                weight=weight,
            )
        except IntegrityError:
            # Another process may have created the credential concurrently, or we hit a
            # (very unlikely) public_id collision. In either case, retry by fetching.
            try:
                credential = VotingCredential.objects.get(
                    election=election,
                    freeipa_username=freeipa_username,
                )
            except VotingCredential.DoesNotExist:
                continue

            if credential.weight != weight:
                logger.warning(
                    "Election %s credential weight is immutable after issuance: username=%s existing=%s requested=%s",
                    election.id,
                    freeipa_username,
                    credential.weight,
                    weight,
                )
            return credential


# Stable, non-sensitive list of what anonymize_election() scrubs.
# Included verbatim in the election_anonymized AuditLogEntry so auditors
# can determine which fields were removed without reading source code.
_ANONYMIZE_SCRUBBED_FIELDS: list[str] = [
    # Username-to-credential mapping removed for all election credentials.
    "VotingCredential.freeipa_username",
    # Credential delivery and vote-receipt emails deleted from mail store.
    "Email:election_credentials_and_receipts",
    # Per-voter submit throttle rows (they carry the first submit time).
    f"RateLimitCounter:{VOTE_SUBMIT_RATE_LIMIT_SCOPE}",
    # Exact submit time of every ballot, reduced to its date.
    "Ballot.created_at",
    # The private ballot_submitted rows carry the same submit times.
    "AuditLogEntry.timestamp:ballot_submitted",
    "AuditLogEntry.timestamp:quorum_reached",
    # Who each start and reminder email went to, which (with the run's order or its "pending
    # voters only" filter) would re-link voters to ballots.
    "MailRunRecipient.recipient",
]


def scrub_election_mail_run_recipients(*, election_ids: Iterable[int]) -> int:
    """Empty the recipient rows of the elections' start and reminder runs; returns how many.

    The rows stay (the run's progress counts them), only who they were for goes.
    """
    return MailRunRecipient.objects.filter(
        run__kind__in=[MailRunKind.election_start, MailRunKind.election_reminder],
        run__scope__in=[str(election_id) for election_id in election_ids],
    ).update(recipient={})


@transaction.atomic
def anonymize_election(*, election: Election) -> dict[str, int]:
    """Anonymize election credentials and scrub sensitive emails at close time.

    What IS scrubbed:
    - ``VotingCredential.freeipa_username``: set to NULL for every credential
      associated with the election.  The credential row itself is retained to
      preserve chain-of-custody for the credential public ID.
    - Election-related emails: deleted from the mail store.  This covers
      credential-delivery and vote-receipt emails (matched by ``context["election_id"]``).
    - Vote-submit throttle rows for each credential holder.
    - ``Ballot.created_at``: truncated to the UTC date.

    What is NOT scrubbed:
    - ``VotingCredential`` rows (public_id, weight) — retained.
    - ``Ballot`` rows (ranking, hashes, chain) — retained for audit/tally.
    - ``AuditLogEntry`` records — retained in full.

    The ``election_anonymized`` AuditLogEntry (non-public) records affected counts
    and the ``scrubbed_fields`` list so auditors can verify completeness.

    Returns a dict with ``credentials_affected`` and ``emails_scrubbed`` counts.
    """
    if election.status not in {Election.Status.closed, Election.Status.tallied}:
        raise ElectionNotClosedError("election must be closed or tallied to anonymize")

    credentials_affected = VotingCredential.objects.filter(election=election).count()

    # Throttle rows are keyed on (election, username) and carry the voter's first submit time, so
    # they would re-link voters to ballots after the usernames below are nulled.
    for username in VotingCredential.objects.filter(
        election=election, freeipa_username__isnull=False
    ).values_list("freeipa_username", flat=True):
        clear_rate_limit(scope=VOTE_SUBMIT_RATE_LIMIT_SCOPE, key_parts=[str(election.id), username])

    VotingCredential.objects.filter(
        election=election,
        freeipa_username__isnull=False,
    ).update(freeipa_username=None)

    # The exact submit time would let anyone with an outside record of when a voter was active
    # match them to a ballot. Nothing reads more than the date; the append-only trigger allows
    # exactly this truncation once the election is closed.
    Ballot.objects.filter(election=election).update(created_at=TruncDay("created_at", tzinfo=datetime.UTC))
    # The private ballot_submitted rows would give the exact time again, next to the ballot hash, and
    # quorum_reached the exact time of the ballot that tipped it.
    AuditLogEntry.objects.filter(election=election, event_type__in=["ballot_submitted", "quorum_reached"]).update(
        timestamp=TruncDay("timestamp", tzinfo=datetime.UTC)
    )
    scrub_election_mail_run_recipients(election_ids=[election.id])

    emails_scrubbed = scrub_election_emails(election=election)

    scrub_anomaly = emails_scrubbed < credentials_affected
    if scrub_anomaly:
        logger.warning(
            "Election %s: emails_scrubbed=%d < credentials_affected=%d — possible scrub anomaly",
            election.id,
            emails_scrubbed,
            credentials_affected,
        )

    AuditLogEntry.objects.create(
        election=election,
        event_type="election_anonymized",
        payload={
            "credentials_affected": credentials_affected,
            "emails_scrubbed": emails_scrubbed,
            "scrub_anomaly": scrub_anomaly,
            "scrubbed_fields": _ANONYMIZE_SCRUBBED_FIELDS,
        },
        is_public=False,
    )

    return {"credentials_affected": credentials_affected, "emails_scrubbed": emails_scrubbed}


@transaction.atomic
def _issue_voting_credentials_from_memberships(
    *,
    election: Election,
) -> list[VotingCredential]:
    if election.status != Election.Status.open:
        raise ElectionError("cannot issue credentials unless election is open")

    # Guard once — this is the only check VotingCredential.save() performs, so
    # we can safely bypass per-row save() and use bulk_create() below.
    if AuditLogEntry.objects.filter(election=election, event_type="election_anonymized").exists():
        raise ElectionError("cannot issue credentials for an anonymized election")

    eligible = eligible_voters_from_memberships(
        election=election,
        require_fresh=True,
    )
    # The list is sorted by username, and credential id/created_at would keep that order after
    # the usernames are nulled at close, re-linking every voter to their ballots.
    secrets.SystemRandom().shuffle(eligible)

    # Re-issue guard: if any credentials already exist (e.g. partial retry),
    # fall back to the safe per-row path that handles duplicates.
    existing_count = VotingCredential.objects.filter(election=election).count()
    if existing_count > 0:
        issued: list[VotingCredential] = []
        for voter in eligible:
            credential = _issue_voting_credential(
                election=election,
                freeipa_username=voter.username,
                weight=voter.weight,
            )
            issued.append(credential)
        return issued

    # Fast path: no existing credentials, create in bulk.
    objs = [
        VotingCredential(
            election=election,
            public_id=VotingCredential.generate_public_id(),
            freeipa_username=voter.username,
            weight=voter.weight,
        )
        for voter in eligible
    ]
    return VotingCredential.objects.bulk_create(objs, batch_size=500)


@transaction.atomic
def issue_credentials_at_start_transition(*, election: Election) -> list[VotingCredential]:
    """Issue credentials for eligible voters as part of election start transition.

    This is the only public issuance entry point. Keeping issuance behind a
    single transition-named API prevents callers from bypassing lifecycle policy
    via intent flags.
    """
    if election.status != Election.Status.open:
        raise ElectionError(START_TRANSITION_CREDENTIAL_ISSUANCE_ERROR)

    credentials = _issue_voting_credentials_from_memberships(election=election)
    _populate_election_roll(election=election)
    return credentials


def _populate_election_roll(*, election: Election) -> None:
    """Copy eligible usernames from VotingCredential into ElectionRoll.

    Uses INSERT ... SELECT with ORDER BY RANDOM() so the roll row order
    cannot be correlated with the credential table order.
    """
    ElectionRoll.objects.filter(election=election).delete()

    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO core_electionroll (election_id, freeipa_username)
            SELECT election_id, freeipa_username
              FROM core_votingcredential
             WHERE election_id = %s
               AND freeipa_username IS NOT NULL
             ORDER BY RANDOM()
            """,
            [election.pk],
        )


def _voter_credential_emails(*, election: Election) -> QuerySet[Email]:
    """The election's stored credential emails, each naming its voter in ``context["username"]``.

    They are recognised by what ``Email.context`` keeps (see ``PERSISTED_CONTEXT_KEYS``): the templated
    path stores the credential ``template_name``, the composed path stores only
    ``{"election_id", "username"}``. Vote receipts also carry both keys but name the receipt template,
    so they are excluded; so is anything without a username. Credential-less sends only happen once the
    election is closed, so none exists while it is open.
    """
    # ``context__election_id`` uses the expression index of migration 0148.
    return Email.objects.filter(
        Q(context__template_name=settings.ELECTION_VOTING_CREDENTIAL_EMAIL_TEMPLATE_NAME)
        | ~Q(context__has_key="template_name"),
        context__election_id=election.id,
        context__has_key="username",
    )


def credential_sent_to(*, election: Election, username: str) -> str | None:
    """The address of the voter's newest credential email that was sent and did not bounce.

    While the election is open each of them carries the same credential, so an older one serves as
    well as the newest. Closing the election deletes them.
    """
    recipient_lists = (
        _voter_credential_emails(election=election)
        .filter(context__username=username, status=POST_OFFICE_STATUS.sent)
        # A bounce leaves ``status`` at sent.
        .exclude(
            recipient_delivery_status__in=[
                RecipientDeliveryStatus.SOFT_BOUNCED,
                RecipientDeliveryStatus.UNDETERMINED_BOUNCED,
                RecipientDeliveryStatus.HARD_BOUNCED,
            ]
        )
        .order_by("-pk")
        .values_list("to", flat=True)
    )
    # With several recipients there is no telling which is the voter's, and the rest are not theirs to see.
    return next((recipients[0] for recipients in recipient_lists if len(recipients) == 1), None)


def count_unreached_voters(*, election: Election) -> int:
    """Voters due a credential email who have no delivered one for this election.

    A voter is due one when any credential email names them (start, reminder or single resend) or
    when a start or reminder run could not queue theirs (recipient ``pending`` or ``failed``). One
    delivered email, from any path, reaches the voter. Voters skipped for having no address are not
    counted: the start record already reports them.
    """
    reached: set[str] = set()
    due: set[str] = set()
    for username, status in _voter_credential_emails(election=election).values_list("context__username", "status"):
        due.add(username)
        if status == POST_OFFICE_STATUS.sent:
            reached.add(username)
    due.update(
        MailRunRecipient.objects.filter(
            run__kind__in=[MailRunKind.election_start, MailRunKind.election_reminder],
            run__scope=str(election.id),
            state__in=[MailRunRecipient.State.pending, MailRunRecipient.State.failed],
        ).values_list("recipient__username", flat=True)
    )
    return len(due - reached)


@transaction.atomic
def scrub_election_emails(*, election: Election) -> int:
    """Delete sensitive emails associated with an election from the mail store.

    Removes every ``Email`` whose ``context`` carries this ``election_id`` (credential-delivery
    and vote-receipt mails). The key lookup is written as ``context -> 'election_id'`` so it
    uses the expression index created in migration 0148; ``context @>`` could not.

    Returns the count of deleted ``Email`` rows.
    """
    count, _ = Email.objects.filter(context__election_id=election.id).delete()
    return count
