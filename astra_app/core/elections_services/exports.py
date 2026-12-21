import json

from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.db.models import Count, Max, Q
from django.utils import timezone

from core.election_chain import (
    CHAIN_VERSION_CONFIG_ANCHOR,
    config_manifest_sha256,
    election_root_metadata,
)
from core.elections_services.manifest import candidate_username_by_id_map, election_count_config
from core.elections_timestamping import get_public_payload
from core.models import AuditLogEntry, Ballot, Election

# The names verify-ballot-chain.py and verify-tally.py read the downloads under.
PUBLIC_BALLOTS_FILE_NAME = "public-ballots.json"
PUBLIC_AUDIT_FILE_NAME = "public-audit.json"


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
    election.public_ballots_file.save(PUBLIC_BALLOTS_FILE_NAME, content, save=False)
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
