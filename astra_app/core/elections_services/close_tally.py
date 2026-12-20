import datetime
import logging
from hashlib import sha256

from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from core import signals as astra_signals
from core.election_chain import (
    CHAIN_VERSION_CONFIG_ANCHOR,
    config_manifest_sha256,
    election_genesis_hash,
)
from core.elections_services import ElectionError, ElectionNotOpenError
from core.elections_services._helpers import _json_safe, _record_election_failure
from core.elections_services.ballots import (
    anonymize_election,
    count_undelivered_credential_emails,
    require_quorum_or_confirmation,
)
from core.elections_services.exports import persist_public_ballots_file_on_commit
from core.elections_services.manifest import (
    ELECTION_TALLY_ALGORITHM_NAME,
    ELECTION_TALLY_ALGORITHM_SPEC_DOC,
    ELECTION_TALLY_ALGORITHM_VERSION,
    election_count_config,
)
from core.elections_timestamping import (
    get_canonical_bytes,
    schedule_attestation,
)
from core.models import (
    AuditLogEntry,
    Ballot,
    Election,
    MailRun,
    MailRunKind,
)
from core.signals import send_on_commit

logger = logging.getLogger(__name__)

# Why a credential mail run ends when its election is no longer open (see core.mail_runner).
CLOSED_BEFORE_DELIVERY_FAILURE = "The election closed before every email was sent."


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
       ``credentials_affected``, ``emails_scrubbed`` and ``credential_emails_undelivered`` counts.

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

            # Counted before the scrub deletes the emails: it is the only trace of voters who were
            # never reached, and a count reveals no voter.
            undelivered = count_undelivered_credential_emails(election=election)
            anonymize = anonymize_election(election=election)

            payload = {
                "chain_head": chain_head,
                "credentials_affected": anonymize["credentials_affected"],
                "emails_scrubbed": anonymize["emails_scrubbed"],
                "credential_emails_undelivered": undelivered,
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

            if undelivered:
                logger.error(
                    "Election closed with undelivered credential emails",
                    extra={
                        "event": "astra.election.undelivered_credentials",
                        "component": "election",
                        "outcome": "failed",
                        "election_id": election.id,
                        "undelivered_emails": undelivered,
                    },
                )

            # Ballots are final at close, so publish the file now rather than rebuilding it per request.
            persist_public_ballots_file_on_commit(election_id=election.id)

            send_on_commit(
                astra_signals.election_closed, sender=Election, instance_kwarg="election", pk=election.id, actor=actor
            )
    except ElectionError:
        raise
    except Exception as exc:
        _record_election_failure(
            election=election,
            event_type="election_close_failed",
            exc=exc,
            actor=actor,
            scheduled_for=scheduled_for,
        )
        raise ElectionError(
            "Failed to close election. "
            "Recovery: Verify database connectivity and election state, then retry. "
            "Contact an administrator if the issue persists"
            f": {exc}"
        ) from exc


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

            # The totals are integer sums and do not depend on the order; id order is the public export's,
            # which `truncated_ballots` indices and the verifier's .blt file follow.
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
                max_iterations=rule["max_iterations"],
            )
            result = _json_safe(raw_result)

            result["algorithm"] = {
                "name": ELECTION_TALLY_ALGORITHM_NAME,
                "version": ELECTION_TALLY_ALGORITHM_VERSION,
                "specification": {
                    "doc": ELECTION_TALLY_ALGORITHM_SPEC_DOC,
                    "url_path": reverse("election-algorithm-version", args=[ELECTION_TALLY_ALGORITHM_VERSION]),
                },
                "max_iterations": rule["max_iterations"],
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
