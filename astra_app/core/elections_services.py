import datetime
import json
import logging
import secrets
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
from urllib.parse import quote

from django.conf import settings
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.serializers.json import DjangoJSONEncoder
from django.db import IntegrityError, transaction
from django.db.models import Count, Max, Q, QuerySet, Sum
from django.db.models.functions import TruncDay
from django.urls import reverse
from django.utils import timezone
from post_office.models import Email, EmailTemplate

from core import mail_runs
from core import signals as astra_signals
from core.election_chain import (
    CHAIN_VERSION_CONFIG_ANCHOR,
    CONFIG_MANIFEST_VERSION,
    config_manifest_sha256,
    election_genesis_hash,
    election_root_metadata,
    next_chain_hash,
)
from core.election_nominators import parse_nominator_identifier
from core.elections_eligibility import (
    CandidateValidationResult,
    ElectionEligibilityError,
    eligible_voters_from_memberships,
    validate_candidates_for_election,
)
from core.elections_meek import (
    MEEK_DEFAULT_EPSILON,
    MEEK_DEFAULT_MAX_ITERATIONS,
    MEEK_DEFAULT_TIE_TOLERANCE,
    MEEK_MAX_SEATS,
)
from core.elections_timestamping import (
    attempt_attestation,
    attestation_configured,
    get_canonical_bytes,
    get_public_payload,
    schedule_attestation,
    signer_public_key_pem,
)
from core.email_context import (
    election_committee_email_context,
    format_email_datetime,
    user_email_context,
)
from core.forms_elections import EXCLUSION_GROUP_CAP_ERROR, is_self_nomination
from core.freeipa.user import DegradedFreeIPAUser, FreeIPAUser
from core.logging_extras import current_exception_log_fields
from core.mail_runs import MailRunProgress
from core.models import (
    AuditLogEntry,
    Ballot,
    Candidate,
    Election,
    ExclusionGroup,
    ExclusionGroupCandidate,
    MailRun,
    MailRunKind,
    MailRunRecipient,
    Organization,
    VotingCredential,
)
from core.public_urls import build_public_absolute_url
from core.rate_limit import clear_rate_limit
from core.signals import send_on_commit
from core.templated_email import (
    MailPriority,
    queue_composed_email,
    queue_templated_email,
    validate_election_email_html,
)

ELECTION_TALLY_ALGORITHM_NAME = "Meek STV (High-Precision Variant)"
# 2.0: exact fit and elimination respect exclusion group caps (083); reference Meek quota and
# surplus stopping rule (084). Tallies stored under 1.0 are not reproducible with this code.
ELECTION_TALLY_ALGORITHM_VERSION = "2.0"
ELECTION_TALLY_ALGORITHM_SPEC_DOC = "docs/runbooks/meek-stv-elections.md"
# Versions with a page at /elections/algorithm/<version>/. Elections counted with 1.0 stay published.
ELECTION_ALGORITHM_VERSIONS = ("1.0", "2.0")
_MAX_RANKING_SIZE = 500
VOTE_SUBMIT_RATE_LIMIT_SCOPE = "elections.vote_submit"

logger = logging.getLogger(__name__)

START_TRANSITION_CREDENTIAL_ISSUANCE_ERROR = (
    "Voting credentials can only be issued during election start (draft -> open)."
)


# Why a credential mail run ends when its election is no longer open (see core.mail_runner).
CLOSED_BEFORE_DELIVERY_FAILURE = "The election closed before every email was sent."


class ElectionError(Exception):
    pass


class ElectionNotOpenError(ElectionError):
    pass


class InvalidCredentialError(ElectionError):
    pass


class InvalidBallotError(ElectionError):
    pass


class ElectionNotClosedError(ElectionError):
    pass


@transaction.atomic
def extend_election_end_datetime(
    *,
    election: Election,
    new_end_datetime: datetime.datetime,
    actor: str | None = None,
) -> None:
    # IMPORTANT: ModelForms populate their instance during validation. Views that
    # validate end_datetime via a ModelForm may pass an already-mutated instance.
    # Re-load under a row lock so validation compares against the persisted end.
    locked = Election.objects.select_for_update().only("id", "status", "end_datetime").get(pk=election.pk)

    if locked.status != Election.Status.open:
        raise ElectionNotOpenError("election is not open")

    old_end = locked.end_datetime
    now = timezone.now()

    if new_end_datetime <= old_end:
        raise ElectionError("End datetime must be later than the current end.")
    if new_end_datetime <= now:
        raise ElectionError("End datetime must be in the future.")

    locked.end_datetime = new_end_datetime
    locked.save(update_fields=["end_datetime", "updated_at"])

    # Datetimes only: the entry is public and its digest lands in Rekor, so anything else in it
    # (turnout above all, while voting is open) could be brute-forced out of the digest.
    payload = {
        "previous_end_datetime": old_end.isoformat(),
        "new_end_datetime": new_end_datetime.isoformat(),
    }
    if actor:
        payload["actor"] = actor

    audit_entry = AuditLogEntry.objects.create(
        election=locked,
        event_type="election_end_extended",
        payload=payload,
        is_public=True,
    )
    schedule_attestation(audit_entry)

    send_on_commit(
        astra_signals.election_deadline_extended,
        sender=Election,
        instance_kwarg="election",
        pk=locked.id,
        actor=actor,
        previous_end_datetime=old_end,
        new_end_datetime=new_end_datetime,
    )


@dataclass(frozen=True)
class BallotReceipt:
    ballot: Ballot
    nonce: str


def _json_safe(value: Mapping[str, object]) -> dict[str, object]:
    """*value* with Decimals, datetimes and tuples turned into JSON types, as stored in
    JSONFields (post-office email contexts, tally results)."""
    return json.loads(json.dumps(value, cls=DjangoJSONEncoder))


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


def candidate_username_by_id_map(*, election: Election) -> dict[int, str]:
    """{candidate_id: username} as the count sees it (the manifest for a version 2 election), skipping blanks.

    Every page and export that names the candidates of a result uses this, so none of them can
    show a name the attested manifest does not carry.
    """
    return {
        candidate["id"]: candidate["freeipa_username"]
        for candidate in election_count_config(election=election)["candidates"]
        if candidate["freeipa_username"]
    }


def current_tally_rule() -> dict[str, object]:
    """The tally rule this code implements: what a new manifest attests and what older elections count with."""
    return {
        "algorithm": ELECTION_TALLY_ALGORITHM_NAME,
        "algorithm_version": ELECTION_TALLY_ALGORITHM_VERSION,
        "specification": ELECTION_TALLY_ALGORITHM_SPEC_DOC,
        "epsilon": str(MEEK_DEFAULT_EPSILON),
        "max_iterations": MEEK_DEFAULT_MAX_ITERATIONS,
        "tie_tolerance": str(MEEK_DEFAULT_TIE_TOLERANCE),
    }


def election_algorithm(*, election: Election) -> dict[str, str]:
    """The name, version and (when it has one) tie tolerance of the rules that count or will count this election.

    A tallied election reports what its stored result says; one tallied before results carried a
    version was counted with 1.0. Every other election reports its count configuration's rule.
    """
    if election.status == Election.Status.tallied:
        stored = (election.tally_result or {}).get("algorithm") or {}
        info = {
            "name": stored.get("name") or ELECTION_TALLY_ALGORITHM_NAME,
            "version": stored.get("version") or "1.0",
        }
        if stored.get("tie_tolerance"):
            info["tie_tolerance"] = stored["tie_tolerance"]
        return info
    rule = election_count_config(election=election)["tally_rule"]
    info = {"name": rule["algorithm"], "version": rule["algorithm_version"]}
    if rule.get("tie_tolerance"):
        info["tie_tolerance"] = rule["tie_tolerance"]
    return info


def build_config_manifest(*, election: Election, credentials: Sequence[VotingCredential]) -> dict[str, object]:
    """The count configuration an election's chain is anchored to.

    Committed in the attested ``election_started`` entry (so the DB alone cannot change it
    afterwards) and stored on the election; the tally and the exports read it back from there.
    ``credential_count`` and ``eligible_weight_total`` bound what the chain may hold: a verifier
    rejects more counted ballots, or more counted weight, than were issued. Deliberately
    left out: the name, description and url (editable after the start, so a binding commitment to
    them would go stale) and everything that does not decide the count (dates, nominators).
    """
    return {
        "version": CONFIG_MANIFEST_VERSION,
        "election_id": election.id,
        "number_of_seats": election.number_of_seats,
        "quorum": election.quorum,
        "credential_count": len(credentials),
        "eligible_weight_total": sum(credential.weight for credential in credentials),
        "tally_rule": current_tally_rule(),
        "candidates": [
            {"id": candidate.id, "freeipa_username": candidate.freeipa_username, "tiebreak_uuid": str(candidate.tiebreak_uuid)}
            for candidate in Candidate.objects.filter(election=election).order_by("id")
        ],
        "exclusion_groups": election_exclusion_groups(election=election),
    }


def election_count_config(*, election: Election) -> dict[str, object]:
    """The seats, quorum, candidates and exclusion groups the tally counts and the exports publish.

    A version 2 election reads them from its stored manifest, so the count, the exports and the
    pages show what the chain was anchored to rather than whatever the rows say now (a database
    writer could change the rows, not the attested manifest). The earlier ones read the rows and
    count with the current tally rule.
    """
    if election.chain_version == CHAIN_VERSION_CONFIG_ANCHOR:
        return election.config_manifest
    return {
        "number_of_seats": election.number_of_seats,
        "quorum": election.quorum,
        "candidates": [
            {
                "id": candidate.id,
                "freeipa_username": candidate.freeipa_username,
                "tiebreak_uuid": str(candidate.tiebreak_uuid),
            }
            for candidate in Candidate.objects.filter(election=election).order_by("id")
        ],
        "exclusion_groups": election_exclusion_groups(election=election),
        "tally_rule": current_tally_rule(),
    }


def build_public_ballots_export(*, election: Election) -> dict[str, object]:
    candidate_name_by_id = candidate_username_by_id_map(election=election)

    ballots_qs = (
        Ballot.objects.filter(election=election)
        .select_related("superseded_by")
        .only(
            "ranking",
            "weight",
            "ballot_hash",
            "chain_hash",
            "previous_chain_hash",
            "superseded_by__ballot_hash",
        )
        .order_by("id")
    )
    ballots = list(ballots_qs)
    # The inverse of superseded_by, so it publishes nothing new; the version 2 chain commits to it.
    replaced_receipt_by_replacer_id = {
        ballot.superseded_by_id: ballot.ballot_hash for ballot in ballots if ballot.superseded_by_id is not None
    }

    ballots_payload: list[dict[str, object]] = []
    for ballot in ballots:
        ranking_usernames: list[str] = []
        for cid in ballot.ranking or []:
            try:
                candidate_id = int(cid)
            except (TypeError, ValueError, OverflowError):
                continue
            name = candidate_name_by_id.get(candidate_id)
            ranking_usernames.append(name if name else str(candidate_id))

        row: dict[str, object] = {
            "ranking": ranking_usernames,
            # What the version 2 chain hash commits to (with the weight); the verifier maps the
            # ids to the usernames above through the manifest.
            "ranking_candidate_ids": list(ballot.ranking or []),
            "weight": int(ballot.weight or 0),
            "ballot_hash": ballot.ballot_hash,
            "is_counted": ballot.is_counted,
            "chain_hash": ballot.chain_hash,
            "previous_chain_hash": ballot.previous_chain_hash,
            "superseded_by": (
                str(ballot.superseded_by.ballot_hash)
                if ballot.superseded_by and ballot.superseded_by.ballot_hash
                else None
            ),
        }
        if election.chain_version == CHAIN_VERSION_CONFIG_ANCHOR:
            row["supersedes"] = replaced_receipt_by_replacer_id.get(ballot.id, "")
        ballots_payload.append(row)

    return {
        **election_root_metadata(
            election=election,
            chain_head=Ballot.objects.latest_chain_head_hash_for_election(election=election),
            published_at=timezone.now(),
        ),
        "ballots": ballots_payload,
    }


def election_exclusion_groups(*, election: Election) -> list[dict[str, object]]:
    """Exclusion groups as the tally consumes them and the audit export publishes them."""
    candidate_ids_by_group_id: dict[int, list[int]] = {}
    for group_id, candidate_id in ExclusionGroupCandidate.objects.filter(
        exclusion_group__election=election
    ).order_by("id").values_list("exclusion_group_id", "candidate_id"):
        candidate_ids_by_group_id.setdefault(group_id, []).append(candidate_id)

    return [
        {
            "public_id": str(group.public_id),
            "name": group.name,
            "max_elected": group.max_elected,
            "candidate_ids": candidate_ids_by_group_id.get(group.id, []),
        }
        for group in ExclusionGroup.objects.filter(election=election).order_by("id")
    ]


def build_public_audit_export(*, election: Election) -> dict[str, object]:
    entries = (
        AuditLogEntry.objects.filter(election=election, is_public=True)
        .exclude(event_type="quorum_reached")
        .only(
            "timestamp",
            "event_type",
            "payload",
            "rekor_log_id",
            "rekor_endpoint",
            "rekor_log_index",
            "rekor_integrated_time",
            "rekor_message_digest_hex",
            "rekor_canonical_message_version",
        )
        # Id order is the order the attestations chain in; the timestamp could differ for rows written concurrently.
        .order_by("id")
    )

    audit_log: list[dict[str, object]] = []
    for entry in entries:
        event: dict[str, object] = {
            "timestamp": entry.timestamp.date().isoformat(),
            "event_type": str(entry.event_type),
            "payload": get_public_payload(entry),
        }

        if entry.rekor_log_id:
            event["timestamping"] = {
                "version": 1,
                "rekor_log_id": entry.rekor_log_id,
                "rekor_log_index": entry.rekor_log_index,
                "rekor_integrated_time": (
                    entry.rekor_integrated_time.isoformat().replace("+00:00", "Z")
                    if entry.rekor_integrated_time
                    else None
                ),
                "rekor_entry_url": f"{entry.rekor_endpoint}/api/v1/log/entries/{entry.rekor_log_id}",
                "message_digest_hex": entry.rekor_message_digest_hex,
                "canonical_message_version": entry.rekor_canonical_message_version,
            }

        audit_log.append(event)

    algorithm = {}
    if isinstance(election.tally_result, dict):
        algo = election.tally_result.get("algorithm")
        if isinstance(algo, dict):
            algorithm = algo

    count_config = election_count_config(election=election)
    election_payload: dict[str, object] = {
        # Attestation digests (message version 2) are bound to this id.
        "id": election.id,
        "number_of_seats": count_config["number_of_seats"],
        "quorum": count_config["quorum"],
        "exclusion_groups": count_config["exclusion_groups"],
    }
    if election.chain_version == CHAIN_VERSION_CONFIG_ANCHOR:
        # The verifier recomputes the digest and compares both with the attested election_started entry.
        election_payload["config_manifest"] = election.config_manifest
        election_payload["config_manifest_sha256"] = config_manifest_sha256(election.config_manifest)

    return {
        **election_root_metadata(
            election=election,
            chain_head=Ballot.objects.latest_chain_head_hash_for_election(election=election),
            published_at=timezone.now(),
        ),
        "algorithm": algorithm,
        # The count inputs that are not derivable from the audit log, so a third party can rerun the tally.
        "election": election_payload,
        "audit_log": audit_log,
    }


def cached_public_audit_export(*, election: Election) -> dict[str, object]:
    """Serve the audit export from the cache until the public log changes.

    The key carries the newest public row id (new events) and the number of attested rows
    (an attestation updates an existing row, so the id alone would not change).
    """
    stats = AuditLogEntry.objects.filter(election=election, is_public=True).aggregate(
        last_id=Max("id"),
        attested=Count("id", filter=Q(rekor_log_id__isnull=False)),
    )
    key = f"public-audit-export:{election.id}:{stats['last_id']}:{stats['attested']}"
    return cache.get_or_set(key, lambda: build_public_audit_export(election=election))


def persist_public_ballots_file(*, election: Election) -> None:
    """Build and store the public ballots file; the only place that writes it."""
    content = ContentFile(
        json.dumps(build_public_ballots_export(election=election), cls=DjangoJSONEncoder, sort_keys=True).encode(
            "utf-8"
        )
    )
    election.public_ballots_file.save("public-ballots.json", content, save=False)
    election.artifacts_generated_at = timezone.now()
    election.save(update_fields=["public_ballots_file", "artifacts_generated_at"])


def persist_public_ballots_file_on_commit(*, election_id: int) -> None:
    """Store the ballots file once the caller's transaction commits.

    A storage error must not roll back or fail the lifecycle step, so it is only logged
    (``robust``); the endpoint then falls back to the cached live export.
    """
    transaction.on_commit(
        lambda: persist_public_ballots_file(election=Election.objects.get(pk=election_id)),
        robust=True,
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


def send_vote_receipt_email(
    *,
    election: Election,
    username: str,
    email: str,
    receipt: BallotReceipt,
    tz_name: str | None = None,
    user: FreeIPAUser | DegradedFreeIPAUser | None = None,
) -> None:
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

    queue_templated_email(
        recipients=[email],
        sender=settings.DEFAULT_FROM_EMAIL,
        template_name=settings.ELECTION_VOTE_RECEIPT_EMAIL_TEMPLATE_NAME,
        context=context,
        reply_to=[settings.ELECTION_COMMITTEE_EMAIL],
    )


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
    """Build template context for election voting credential emails.

    This is shared by direct credential delivery and by the Send Mail tool deep-link
    used for reminder/extension announcements.
    """

    return {
        **user_email_context(username=username, user=user),
        **election_committee_email_context(),
        **_election_email_context(election=election, tz_name=tz_name),
        "credential_public_id": credential_public_id,
        "vote_url": election_vote_url(election=election),
        "vote_url_with_credential_fragment": election_vote_url_with_credential_fragment(
            election=election,
            credential_public_id=credential_public_id,
        ),
    }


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
            committed_election = Election.objects.only(
                "id", "status", "quorum", "number_of_seats", "chain_version", "config_manifest"
            ).get(pk=election.id)
            status = election_quorum_status(election=committed_election)
            required_participating_voter_count = int(status["required_participating_voter_count"])
            required_participating_vote_weight_total = int(status["required_participating_vote_weight_total"])
            quorum_met = bool(status["quorum_met"])
            if required_participating_voter_count and required_participating_vote_weight_total and quorum_met:
                # Never attested: Rekor is public, and the product hides quorum until the election closes.
                _, created = AuditLogEntry.objects.get_or_create(
                    election=committed_election,
                    event_type="quorum_reached",
                    defaults={"payload": status, "is_public": True},
                )
                if created:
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
      credential-delivery emails (matched by ``context["election_id"]``) and
      legacy composed credential emails (matched by vote-path + credential
      fragment in message body).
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
    from core.models import ElectionRoll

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


@transaction.atomic
def scrub_election_emails(*, election: Election) -> int:
    """Delete sensitive emails associated with an election from the mail store.

    Two categories are removed:
    1. **Context-keyed emails** — any ``Email`` whose ``context`` JSON includes
       ``{"election_id": <election.id>}``.  This covers credential-delivery and
       vote-receipt emails created by the current implementation.
    2. **Legacy composed emails** — emails whose ``message`` or ``html_message``
       body contains both the election vote-URL path and the ``#credential=``
       fragment.  This covers credential emails composed before the context-keyed
       approach was introduced.

    Returns the count of deleted ``Email`` rows.
    """
    vote_path = reverse("election-vote", args=[election.id])
    credential_fragment = "#credential="

    legacy_composed_credential_match = (
        (Q(message__contains=vote_path) | Q(html_message__contains=vote_path))
        & (Q(message__contains=credential_fragment) | Q(html_message__contains=credential_fragment))
    )

    count, _ = Email.objects.filter(
        Q(context__contains={"election_id": election.id})
        | legacy_composed_credential_match
    ).delete()
    return count


def _record_election_failure(*, election: Election, event_type: str, exc: Exception, actor: str | None) -> None:
    """Write the failure audit entry outside the failed transaction.

    A failing audit write is logged and swallowed so the caller can still raise the original error.
    """
    payload: dict[str, object] = {"error": str(exc), "error_type": type(exc).__name__}
    if actor:
        payload["actor"] = actor
    try:
        AuditLogEntry.objects.create(election=election, event_type=event_type, payload=payload, is_public=False)
    except Exception:
        logger.exception(
            "Recording %s failed for election id=%s",
            event_type,
            election.id,
            extra=current_exception_log_fields(),
        )


def hide_election(*, election: Election, actor: str) -> None:
    """Hide an election from every user-facing page and API (the ``deleted`` status).

    Nothing is removed: ballots, credentials, stored artefacts and the audit log stay, so the
    count remains verifiable and the hiding is reversible by a database edit. An open election
    is refused because hiding it would strand voters mid-vote with no close or tally.
    """
    with transaction.atomic():
        election = Election.objects.select_for_update().get(pk=election.pk)
        if election.status == Election.Status.deleted:
            raise ElectionError("election is already hidden")
        if election.status == Election.Status.open:
            raise ElectionError("Close the election before hiding it")
        previous_status = election.status
        election.status = Election.Status.deleted
        election.save(update_fields=["status"])
        AuditLogEntry.objects.create(
            election=election,
            event_type="election_hidden",
            payload={"actor": actor, "previous_status": previous_status},
            is_public=False,
        )


def close_election(
    *,
    election: Election,
    actor: str | None = None,
    scheduled_for: datetime.datetime | None = None,
    confirm_without_quorum: bool = False,
) -> None:
    """Close an open election, anonymize credentials, and record a public audit event.

    Sequence (all within a single transaction):
    1. Lock the election row (SELECT FOR UPDATE), verify status is ``open`` and that quorum is met
       or ``confirm_without_quorum`` was given.
    2. Set ``status = closed`` and ``end_datetime = now``.
    3. Call :func:`anonymize_election`, which:
       - Nulls ``VotingCredential.freeipa_username`` for all election credentials.
       - Deletes credential-delivery and vote-receipt emails from the mail store.
       - Records a private ``election_anonymized`` AuditLogEntry with affected counts
         and ``scrubbed_fields``.
    4. Create a public ``election_closed`` AuditLogEntry with ``chain_head``,
       ``credentials_affected``, and ``emails_scrubbed`` counts.

    Lifecycle invariant: when an election closes, credential rows are retained for
    chain-of-custody but anonymized by setting ``freeipa_username = NULL``.
    """
    try:
        with transaction.atomic():
            election = Election.objects.select_for_update().get(pk=election.pk)
            if election.status != Election.Status.open:
                raise ElectionError("election must be open to close")
            require_quorum_or_confirmation(election=election, confirm_without_quorum=confirm_without_quorum)

            ended_at = timezone.now()
            last_chain_hash = Ballot.objects.latest_chain_head_hash_for_election(election=election)
            chain_head = str(last_chain_hash or election_genesis_hash(election=election))

            election.status = Election.Status.closed
            if scheduled_for is None:
                election.end_datetime = ended_at
                election.save(update_fields=["status", "end_datetime"])
            else:
                election.save(update_fields=["status"])

            # Under the election lock the runner takes before every credential batch, so no
            # credential email is written after the scrub below.
            MailRun.objects.filter(
                kind__in=[MailRunKind.election_start, MailRunKind.election_reminder],
                scope=str(election.id),
                finished_at__isnull=True,
            ).update(finished_at=ended_at, failure=CLOSED_BEFORE_DELIVERY_FAILURE)

            anonymize = anonymize_election(election=election)

            payload = {
                "chain_head": chain_head,
                "credentials_affected": anonymize["credentials_affected"],
                "emails_scrubbed": anonymize["emails_scrubbed"],
                # Always present: the verifier compares it with when Rekor logged the signature.
                "transitioned_at": ended_at.isoformat(),
            }
            if actor:
                payload["actor"] = actor
            if scheduled_for is not None:
                payload["automation"] = True
                payload["scheduled_for"] = scheduled_for.isoformat()

            audit_entry = AuditLogEntry.objects.create(
                election=election,
                event_type="election_closed",
                payload=payload,
                is_public=True,
            )
            schedule_attestation(audit_entry)

            # Ballots are final at close, so publish the file now rather than rebuilding it per request.
            persist_public_ballots_file_on_commit(election_id=election.id)

            send_on_commit(
                astra_signals.election_closed, sender=Election, instance_kwarg="election", pk=election.id, actor=actor
            )
    except ElectionError:
        raise
    except Exception as exc:
        _record_election_failure(election=election, event_type="election_close_failed", exc=exc, actor=actor)
        raise ElectionError(
            "Failed to close election. "
            "Recovery: Verify database connectivity and election state, then retry. "
            "Contact an administrator if the issue persists"
            f": {exc}"
        ) from exc


@dataclass(frozen=True, slots=True)
class ElectionStartOpenResult:
    """Outcome of the draft -> open half of an election start."""

    status: str
    reasons: tuple[str, ...] = ()
    credential_count: int = 0
    opened_at: datetime.datetime | None = None


@dataclass(frozen=True, slots=True)
class ElectionStartPreview:
    """Facts an operator confirms before starting an election."""

    election_name: str
    number_of_seats: int
    candidate_count: int
    eligible_voter_count: int


def election_start_preview(*, election: Election) -> ElectionStartPreview:
    """Summarize an election for the start confirmation dialog.

    Uses the cached electorate: this only informs the operator, while
    ``open_election_for_start`` re-reads eligibility fresh before committing.
    """
    return ElectionStartPreview(
        election_name=election.name,
        number_of_seats=election.number_of_seats,
        candidate_count=Candidate.objects.filter(election=election).count(),
        eligible_voter_count=len(eligible_voters_from_memberships(election=election)),
    )


def _ineligible_nominator_labels(nominators: Iterable[str]) -> list[str]:
    """Name ineligible nominators without leaking raw organization identifiers."""
    parsed = [(nominator, parse_nominator_identifier(nominator).organization_id) for nominator in nominators]
    organization_names = {
        organization.id: organization.name
        for organization in Organization.objects.filter(
            pk__in={organization_id for _, organization_id in parsed if organization_id is not None}
        ).only("id", "name")
    }
    return [
        nominator if organization_id is None else organization_names.get(organization_id, "organization nominator")
        for nominator, organization_id in parsed
    ]


def _start_validation_reasons(
    *,
    validation: CandidateValidationResult,
    has_eligible_voters: bool,
) -> list[str]:
    """Build one operator-facing message per blocking eligibility problem."""
    reasons: list[str] = []
    if validation.disqualified_candidates:
        names = ", ".join(sorted(validation.disqualified_candidates, key=str.lower))
        reasons.append("Election committee members cannot be candidates for this election: " + names)
    if validation.disqualified_nominators:
        names = ", ".join(sorted(validation.disqualified_nominators, key=str.lower))
        reasons.append("Election committee members cannot nominate candidates for this election: " + names)
    if validation.ineligible_candidates:
        names = ", ".join(sorted(validation.ineligible_candidates, key=str.lower))
        reasons.append("Candidate is not eligible: " + names)
    if validation.ineligible_nominators:
        names = ", ".join(_ineligible_nominator_labels(sorted(validation.ineligible_nominators, key=str.lower)))
        reasons.append("One or more nominators are not eligible for this election: " + names)
    if not has_eligible_voters:
        reasons.append("No eligible voters were found for this election.")
    return reasons


@transaction.atomic
def open_election_for_start(*, election_id: int, scheduled: bool = True, actor: str = "") -> ElectionStartOpenResult:
    """Validate a draft election, issue its voting credentials and open it.

    Credential emails are deliberately *not* rendered here: that takes one
    email per voter. Instead the transaction records a mail run with every
    voter in it, so a start can never open the election without owing its
    emails; the runner delivers them and then announces the start
    (``finish_election_start``) exactly once. The ``election_started`` entry itself
    is written (and attested) here, before the runner can send any credential.
    """
    election = Election.objects.select_for_update().get(pk=election_id)
    now = timezone.now()
    if election.status != Election.Status.draft:
        return ElectionStartOpenResult(status="skipped")
    if scheduled and (not election.auto_start_enabled or election.start_datetime > now):
        return ElectionStartOpenResult(status="skipped")

    # Everything the tally would reject must be refused here: once voting has happened a tally
    # that raises cannot be fixed without editing a started election. A manual start restarts the
    # election at `now`, so its end must be later than that.
    definition_errors: list[str] = []
    if election.end_datetime <= now:
        definition_errors.append("The end date must be in the future. Extend it before starting the election.")
    if election.number_of_seats > MEEK_MAX_SEATS:
        definition_errors.append(f"An election cannot have more than {MEEK_MAX_SEATS:,} seats.")
    definition_errors.extend(
        f"{EXCLUSION_GROUP_CAP_ERROR} ({name})"
        for name in ExclusionGroup.objects.filter(
            election=election, max_elected__gt=election.number_of_seats
        ).values_list("name", flat=True)
    )
    # Snapshots saved before the save check existed are sent to every voter here.
    try:
        validate_election_email_html(election.voting_email_html)
    except ValueError as exc:
        definition_errors.append(str(exc))
    if definition_errors:
        return ElectionStartOpenResult(status="invalid", reasons=tuple(definition_errors))

    candidates = list(Candidate.objects.filter(election=election).only("freeipa_username", "nominated_by"))
    if not candidates:
        return ElectionStartOpenResult(
            status="invalid",
            reasons=("Add at least one candidate before starting the election.",),
        )

    self_nominations = sorted(
        {
            candidate.freeipa_username
            for candidate in candidates
            if is_self_nomination(
                candidate_username=candidate.freeipa_username,
                nominator_username=candidate.nominated_by,
            )
        },
        key=str.lower,
    )
    if self_nominations:
        return ElectionStartOpenResult(
            status="invalid",
            reasons=("Candidates cannot nominate themselves: " + ", ".join(self_nominations),),
        )

    candidate_usernames = [candidate.freeipa_username for candidate in candidates]
    nominator_usernames = [candidate.nominated_by for candidate in candidates]
    try:
        eligible_voters = eligible_voters_from_memberships(election=election, require_fresh=True)
        validation = validate_candidates_for_election(
            election=election,
            candidate_usernames=candidate_usernames,
            nominator_usernames=nominator_usernames,
            eligible_group_cn=election.eligible_group_cn,
            require_fresh=True,
        )
    except ElectionEligibilityError as exc:
        return ElectionStartOpenResult(status="invalid", reasons=(str(exc),))

    reasons = _start_validation_reasons(validation=validation, has_eligible_voters=bool(eligible_voters))
    if reasons:
        return ElectionStartOpenResult(status="invalid", reasons=tuple(reasons))

    # The election starts when it opens, however late or early that is against the configured date, so
    # issuance and every later reader of the eligibility reference date see the electorate it was
    # issued for. The configured date survives as `scheduled_for` in the start entry.
    scheduled_for = election.start_datetime
    election.start_datetime = now
    credentials = issue_credentials_at_start_transition_for_scheduled_election(election=election)
    # The chain root is fixed here, under the row lock, after the electorate is known (the manifest
    # counts it) and before any ballot. One write opens the election and sets the manifest, so the
    # database can freeze both from the moment the election leaves draft, with no exception.
    election.chain_version = CHAIN_VERSION_CONFIG_ANCHOR
    election.config_manifest = build_config_manifest(election=election, credentials=credentials)
    election.status = Election.Status.open
    election.auto_start_enabled = False
    election.save(
        update_fields=["status", "start_datetime", "chain_version", "config_manifest", "auto_start_enabled", "updated_at"]
    )

    # Before the run exists, so no credential email can precede the recorded (and attested) start.
    record_election_started(
        election=election,
        scheduled_for=scheduled_for if scheduled else None,
        eligible_voters=len(credentials),
        scheduled=scheduled,
        opened_at=now,
        actor=actor,
    )

    # The snapshot is what the election was configured with; without one the default template applies.
    use_snapshot = bool(
        election.voting_email_subject.strip()
        or election.voting_email_html.strip()
        or election.voting_email_text.strip()
    )
    mail_runs.start(
        kind=MailRunKind.election_start,
        scope=str(election.id),
        actor=actor,
        spec={
            **election_email_spec(
                subject_template=election.voting_email_subject if use_snapshot else None,
                html_template=election.voting_email_html if use_snapshot else None,
                text_template=election.voting_email_text if use_snapshot else None,
                include_credentials=True,
                priority="high",
            ),
        },
        recipients=election_run_recipients(credential.freeipa_username for credential in credentials),
    )
    return ElectionStartOpenResult(status="opened", credential_count=len(credentials), opened_at=now)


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
        except Exception:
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


def record_election_started(
    *,
    election: Election,
    eligible_voters: int,
    scheduled: bool,
    scheduled_for: datetime.datetime | None,
    opened_at: datetime.datetime,
    actor: str = "",
) -> None:
    """Write the public ``election_started`` entry and attest it, before any credential email goes out.

    ``open_election_for_start`` calls this in the transaction that opens the election and queues
    the start mail run, so the commitment to the candidate set and the chain origin is made
    (and attested) before the runner can email a single credential. The attempt is best
    effort: a Rekor outage never blocks the start, it is counted and the hourly sweep retries.
    When attestation is not configured a public ``rekor_attestation_disabled`` entry says so.
    """
    payload: dict[str, object] = {
        "eligible_voters": eligible_voters,
        "genesis_chain_hash": election_genesis_hash(election=election),
        "chain_version": election.chain_version,
        # What the genesis hash commits to; the attestation therefore commits to it too.
        "config_manifest": election.config_manifest,
        "config_manifest_sha256": config_manifest_sha256(election.config_manifest),
        "candidates": [
            {"id": candidate.id, "freeipa_username": candidate.freeipa_username, "tiebreak_uuid": str(candidate.tiebreak_uuid)}
            for candidate in Candidate.objects.filter(election=election).only("id", "freeipa_username", "tiebreak_uuid")
        ],
        "automation": scheduled,
        "actor": actor,
        "scheduled_for": scheduled_for.isoformat() if scheduled_for else None,
        "transitioned_at": opened_at.isoformat(),
    }
    if attestation_configured():
        # Commits the signer in the attested message; an unreadable key must not block the start.
        try:
            payload["rekor_signer_public_key"] = signer_public_key_pem()
        except Exception:
            logger.exception(
                "Rekor signer key unreadable; election_id=%s starts without it",
                election.id,
                extra=current_exception_log_fields(),
            )

    audit_entry = AuditLogEntry.objects.create(
        election=election,
        event_type="election_started",
        payload=payload,
        is_public=True,
    )
    if attestation_configured():
        # Not on commit: the attempt must finish before the transaction makes the run visible to the runner.
        attempt_attestation(audit_entry)
    else:
        logger.warning("Rekor attestation is not configured; election_id=%s starts unattested", election.id)
        AuditLogEntry.objects.create(
            election=election, event_type="rekor_attestation_disabled", payload={}, is_public=True
        )


def finish_election_start(*, election: Election, delivery: MailRunProgress, actor: str = "") -> None:
    """Record the start run's delivery counts and announce the open election.

    The mail runner calls this in the transaction that finishes the start run, so it happens
    once, and only after every voter has been handled. The counts live in a private entry
    because they are not part of the attested ``election_started``.
    """
    AuditLogEntry.objects.create(
        election=election,
        event_type="election_credentials_delivered",
        payload={
            "eligible_voters": delivery.total,
            "emailed": delivery.emailed,
            "skipped": delivery.skipped,
            "failures": delivery.failures,
        },
        is_public=False,
    )
    send_on_commit(
        astra_signals.election_opened,
        sender=Election,
        instance_kwarg="election",
        pk=election.id,
        actor=actor or None,
    )


# The daily checkpoint commits to the chain head as it stood at this UTC hour.
CHAIN_HEAD_CHECKPOINT_UTC_HOUR = 12
CHAIN_HEAD_CHECKPOINT_EDGE_MARGIN = datetime.timedelta(hours=24)


def record_chain_head_checkpoints() -> int:
    """Publish each open election's ballot chain head once a day, and only when it has moved.

    The first sweep at or after ``CHAIN_HEAD_CHECKPOINT_UTC_HOUR`` writes the day's checkpoint for the
    head as it was at that hour. Neither the head nor the time of the sweep depends on when anyone
    voted, so a checkpoint cannot pin a ballot to the hour it was cast (the first ballot included).
    Rekor attests these rows (via the hourly sweep, which keeps the work off the vote path), so a
    ballot rewritten between the start and close attestations is caught by the next checkpoint.
    A slot less than ``CHAIN_HEAD_CHECKPOINT_EDGE_MARGIN`` after the start or before the end writes
    nothing: it would pin the ballots of the first or last window of voting to a time of day.
    Does nothing when attestation is not configured. Returns how many were written.
    """
    if not attestation_configured():
        return 0
    now = timezone.now().astimezone(datetime.UTC)
    slot = now.replace(hour=CHAIN_HEAD_CHECKPOINT_UTC_HOUR, minute=0, second=0, microsecond=0)
    if slot > now:
        slot -= datetime.timedelta(days=1)
    written = 0
    elections = Election.objects.filter(
        status=Election.Status.open,
        start_datetime__lte=slot - CHAIN_HEAD_CHECKPOINT_EDGE_MARGIN,
        end_datetime__gte=slot + CHAIN_HEAD_CHECKPOINT_EDGE_MARGIN,
    ).only("id")
    for election in elections:
        chain_head = (
            Ballot.objects.for_election(election=election)
            .filter(created_at__lt=slot)
            .order_by("-id")
            .values_list("chain_hash", flat=True)
            .first()
        )
        if chain_head is None:
            continue
        last = (
            AuditLogEntry.objects.filter(election=election, event_type="chain_head_checkpoint")
            .only("timestamp", "payload")
            .order_by("-id")
            .first()
        )
        if last is not None and (last.payload["chain_head"] == chain_head or last.timestamp >= slot):
            continue
        AuditLogEntry.objects.create(
            election=election,
            event_type="chain_head_checkpoint",
            payload={"chain_head": chain_head},
            is_public=True,
        )
        written += 1
    return written


def start_scheduled_election(*, election_id: int, scheduled: bool = True) -> dict[str, int | str]:
    """Open one due opted-in draft election; the mail runner then emails its voters and records the start."""
    opened = open_election_for_start(
        election_id=election_id,
        scheduled=scheduled,
        actor="operations_hourly" if scheduled else "",
    )
    if opened.status != "opened":
        result: dict[str, int | str] = {"status": opened.status}
        if opened.reasons:
            result["reason"] = "; ".join(opened.reasons)
        return result

    return {"status": "started", "recipients": opened.credential_count}


def issue_credentials_at_start_transition_for_scheduled_election(*, election: Election) -> list[VotingCredential]:
    # The issuance guards and the eligibility reference date look at the status in memory only. It is
    # not saved: the row opens in one write together with the manifest (see open_election_for_start).
    election.status = Election.Status.open
    try:
        return issue_credentials_at_start_transition(election=election)
    finally:
        election.status = Election.Status.draft


def _require_attested_manifest(*, election: Election) -> None:
    """Refuse to count an election whose stored manifest is not the one its start committed to.

    The count reads the manifest from the election row, which a database writer could have edited.
    The ``election_started`` entry carries the manifest's digest and genesis hash, and Rekor holds the
    digest of that entry as it was attested, so all three must still agree.
    """
    started = AuditLogEntry.objects.filter(election=election, event_type="election_started").order_by("id").first()
    if started is None:
        raise ElectionError("The election has no recorded start, so its manifest cannot be checked.")
    payload = started.payload
    committed_digest = payload.get("config_manifest_sha256")
    if (
        config_manifest_sha256(election.config_manifest) != committed_digest
        or config_manifest_sha256(payload.get("config_manifest") or {}) != committed_digest
        or payload.get("genesis_chain_hash") != election_genesis_hash(election=election)
    ):
        raise ElectionError("The election's manifest is not the one its start committed to; it will not be tallied.")
    if started.rekor_message_digest_hex and sha256(get_canonical_bytes(started)).hexdigest() != started.rekor_message_digest_hex:
        raise ElectionError("The election's start entry differs from what was attested; it will not be tallied.")


def tally_election(
    *, election: Election, actor: str | None = None, confirm_without_quorum: bool = False
) -> dict[str, object]:
    from core.elections_meek import tally_meek

    try:
        with transaction.atomic():
            election = Election.objects.select_for_update().get(pk=election.pk)
            if election.status != Election.Status.closed:
                raise ElectionError("Only closed elections can be tallied.")
            if election.chain_version == CHAIN_VERSION_CONFIG_ANCHOR:
                _require_attested_manifest(election=election)
            require_quorum_or_confirmation(election=election, confirm_without_quorum=confirm_without_quorum)

            # A version 2 election counts what the attested manifest says, not the live rows, which a
            # database writer could have edited. The username order is the one the rows used to come in.
            count_config = election_count_config(election=election)
            candidates: list[dict[str, object]] = [
                {"id": c["id"], "name": c["freeipa_username"], "tiebreak_uuid": c["tiebreak_uuid"]}
                for c in sorted(count_config["candidates"], key=lambda c: (c["freeipa_username"], c["id"]))
            ]

            # Totals are sums of rounded products, so the order is part of the result: id order is the
            # public export's, which lets a verifier reproduce the published round data exactly.
            ballots_qs = Ballot.objects.for_election(election=election).final().only("weight", "ranking").order_by("id")
            ballots: list[dict[str, object]] = [{"weight": b.weight, "ranking": list(b.ranking)} for b in ballots_qs]
            # With no ballots the seats would go to tie-break uuids and read as a mandate.
            if not ballots:
                raise ElectionError("The election has no ballots, so there is nothing to tally.")

            # The attested parameters, so a later release changing the constants cannot silently change
            # a recount. This code only implements the rules of its own algorithm and version.
            rule = count_config["tally_rule"]
            if (rule["algorithm"], rule["algorithm_version"]) != (
                ELECTION_TALLY_ALGORITHM_NAME,
                ELECTION_TALLY_ALGORITHM_VERSION,
            ):
                raise ElectionError(
                    f"The election was attested to the {rule['algorithm']} algorithm version "
                    f"{rule['algorithm_version']}, which this release does not implement; it will not be tallied."
                )

            raw_result = tally_meek(
                ballots=ballots,
                candidates=candidates,
                seats=int(count_config["number_of_seats"]),
                exclusion_groups=count_config["exclusion_groups"],
                epsilon=Decimal(rule["epsilon"]),
                max_iterations=rule["max_iterations"],
                tie_tolerance=Decimal(rule["tie_tolerance"]),
            )
            result = _json_safe(raw_result)

            result["algorithm"] = {
                "name": ELECTION_TALLY_ALGORITHM_NAME,
                "version": ELECTION_TALLY_ALGORITHM_VERSION,
                "specification": {
                    "doc": ELECTION_TALLY_ALGORITHM_SPEC_DOC,
                    "url_path": reverse("election-algorithm-version", args=[ELECTION_TALLY_ALGORITHM_VERSION]),
                },
                # Exact convergence parameters used — persisted for reproducibility.
                "epsilon": rule["epsilon"],
                "max_iterations": rule["max_iterations"],
                "tie_tolerance": rule["tie_tolerance"],
            }

            election.tally_result = result
            election.status = Election.Status.tallied
            election.save(update_fields=["tally_result", "status"])

            # Normally stored at close; this covers elections closed before that or whose close-time save failed.
            if not election.public_ballots_file:
                persist_public_ballots_file_on_commit(election_id=election.id)

            for idx, round_payload in enumerate(result.get("rounds") or [], start=1):
                AuditLogEntry.objects.create(
                    election=election,
                    event_type="tally_round",
                    payload={
                        "round": idx,
                        **(round_payload if isinstance(round_payload, dict) else {"data": round_payload}),
                    },
                    is_public=True,
                )

            tally_completed_payload = {
                "quota": result.get("quota"),
                "elected": result.get("elected"),
                "eliminated": result.get("eliminated"),
                "forced_excluded": result.get("forced_excluded"),
                "algorithm": result.get("algorithm"),
                "transitioned_at": timezone.now().isoformat(),
            }
            if actor:
                tally_completed_payload["actor"] = actor

            tally_completed_entry = AuditLogEntry.objects.create(
                election=election,
                event_type="tally_completed",
                payload=tally_completed_payload,
                is_public=True,
            )
            schedule_attestation(tally_completed_entry)

            send_on_commit(
                astra_signals.election_tallied, sender=Election, instance_kwarg="election", pk=election.id, actor=actor
            )

            return result
    except ElectionError:
        raise
    except Exception as exc:
        _record_election_failure(election=election, event_type="tally_failed", exc=exc, actor=actor)
        raise ElectionError(
            "Failed to tally election. "
            "Recovery: Review the ballot data integrity and candidate configuration, then retry from the election detail page. "
            "The election remains in the closed state and can be tallied again. "
            "Contact an administrator if the problem persists. "
            f"Details: {exc}"
        ) from exc
