import datetime
import logging
import uuid
from collections.abc import Iterable
from copy import copy
from dataclasses import dataclass

from django.db import transaction
from django.utils import timezone

from core import mail_runs
from core import signals as astra_signals
from core.election_chain import (
    CHAIN_VERSION_CONFIG_ANCHOR,
    config_manifest_sha256,
    election_genesis_hash,
)
from core.election_nominators import parse_nominator_identifier
from core.elections_eligibility import (
    CandidateValidationResult,
    ElectionEligibilityError,
    eligible_voters_from_memberships,
    validate_candidates_for_election,
)
from core.elections_meek import MEEK_MAX_SEATS, fillable_seats
from core.elections_services.ballots import issue_credentials_at_start_transition
from core.elections_services.emails import election_email_spec, election_run_recipients
from core.elections_services.manifest import build_config_manifest, election_exclusion_groups
from core.elections_timestamping import (
    attempt_attestation,
    attestation_configured,
    signer_public_key_pem,
)
from core.forms_elections import (
    END_IN_THE_PAST_ERROR,
    EXCLUSION_GROUP_CAP_ERROR,
    EXCLUSION_GROUP_OVERLAP_ERROR,
    end_is_over,
    is_self_nomination,
)
from core.logging_extras import current_exception_log_fields
from core.mail_runs import MailRunProgress
from core.models import (
    AuditLogEntry,
    Candidate,
    Election,
    ExclusionGroup,
    ExclusionGroupCandidate,
    MailRunKind,
    Organization,
    VotingCredential,
)
from core.signals import send_on_commit
from core.templated_email import validate_election_email_html

logger = logging.getLogger(__name__)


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
    # The planned start; a manual start opens the election now instead.
    start_datetime: datetime.datetime
    end_datetime: datetime.datetime
    number_of_seats: int
    quorum: int
    candidate_count: int
    eligible_voter_count: int
    # How many seats the exclusion group caps allow to be filled; the rest would stay vacant.
    fillable_seat_count: int


def election_start_preview(*, election: Election) -> ElectionStartPreview:
    """Summarize an election for the start confirmation dialog.

    Uses the cached electorate: this only informs the operator, while
    ``open_election_for_start`` re-reads eligibility fresh before committing. A start opens the
    election now, so the electorate is counted as of now, not as of a later configured date.
    """
    planned_start = election.start_datetime
    election = copy(election)
    election.start_datetime = timezone.now()
    candidate_ids = set(Candidate.objects.filter(election=election).values_list("id", flat=True))
    groups = [
        (group["max_elected"], set(group["candidate_ids"])) for group in election_exclusion_groups(election=election)
    ]
    grouped = set().union(*(members for _, members in groups))
    return ElectionStartPreview(
        election_name=election.name,
        start_datetime=planned_start,
        end_datetime=election.end_datetime,
        number_of_seats=election.number_of_seats,
        quorum=election.quorum,
        candidate_count=len(candidate_ids),
        eligible_voter_count=len(eligible_voters_from_memberships(election=election)),
        fillable_seat_count=fillable_seats(
            open_seats=election.number_of_seats,
            ungrouped=len(candidate_ids - grouped),
            groups=((cap, len(members)) for cap, members in groups),
        ),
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

    # The election starts when it opens, however late or early that is against the configured date, so
    # validation, issuance and every later reader of the eligibility reference date see the same
    # electorate. The configured date survives as `scheduled_for` in the start entry. A refused start
    # returns before saving, which discards this in-memory change.
    scheduled_for = election.start_datetime
    election.start_datetime = now

    # Everything the tally would reject must be refused here: once voting has happened a tally
    # that raises cannot be fixed without editing a started election. A manual start restarts the
    # election at `now`, so its end must be later than that.
    definition_errors: list[str] = []
    if end_is_over(election.end_datetime, now=now):
        definition_errors.append(END_IN_THE_PAST_ERROR)
    if election.number_of_seats > MEEK_MAX_SEATS:
        definition_errors.append(f"An election cannot have more than {MEEK_MAX_SEATS:,} seats.")
    definition_errors.extend(
        f"{EXCLUSION_GROUP_CAP_ERROR} ({name})"
        for name in ExclusionGroup.objects.filter(
            election=election, max_elected__gt=election.number_of_seats
        ).values_list("name", flat=True)
    )
    # The form and the model validator refuse a cap of 0, but the column allows it.
    definition_errors.extend(
        f"An exclusion group must allow at least one winner. ({name})"
        for name in ExclusionGroup.objects.filter(election=election, max_elected__lt=1).values_list("name", flat=True)
    )
    # Only the editor checks for overlaps; groups written any other way may overlap, which the tally refuses.
    groups_of_candidate: dict[str, list[str]] = {}
    for username, group_name in ExclusionGroupCandidate.objects.filter(exclusion_group__election=election).order_by(
        "candidate__freeipa_username", "exclusion_group__name"
    ).values_list("candidate__freeipa_username", "exclusion_group__name"):
        groups_of_candidate.setdefault(username, []).append(group_name)
    definition_errors.extend(
        f"{EXCLUSION_GROUP_OVERLAP_ERROR} ({username}: {', '.join(group_names)})"
        for username, group_names in groups_of_candidate.items()
        if len(group_names) > 1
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

    credentials = issue_credentials_at_start_transition_for_scheduled_election(election=election)
    # The tie-break lot is drawn here, after every check has passed and under the row lock, so nothing done
    # while the election was a draft can choose it; the manifest below attests it. A raise rolls it back.
    lot_candidates = list(Candidate.objects.filter(election=election).only("id", "tiebreak_uuid"))
    for lot_candidate in lot_candidates:
        lot_candidate.tiebreak_uuid = uuid.uuid4()
    Candidate.objects.bulk_update(lot_candidates, ["tiebreak_uuid"])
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
    # Last, because a Rekor entry is permanent: nothing after it may roll the start back (the run above
    # can raise). The run is invisible to the runner until this transaction commits, so no credential
    # email can precede the recorded and attested start.
    record_election_started(
        election=election,
        scheduled_for=scheduled_for if scheduled else None,
        eligible_voters=len(credentials),
        scheduled=scheduled,
        opened_at=now,
        actor=actor,
    )
    return ElectionStartOpenResult(status="opened", credential_count=len(credentials), opened_at=now)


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
