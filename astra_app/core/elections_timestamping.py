from __future__ import annotations

import base64
import hashlib
import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from django.conf import settings
from django.db import transaction
from django.db.models import F, QuerySet
from django.utils import timezone

from core.logging_extras import current_exception_log_fields
from core.models import AuditLogEntry

logger = logging.getLogger(__name__)

ATTESTED_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "election_started",
        "election_end_extended",
        # Daily commitment to the ballot chain while voting is open; written by the hourly sweep.
        "chain_head_checkpoint",
        "election_closed",
        "tally_completed",
    }
)

# Signed within hours of happening or not at all: the sweep refuses to sign these once they are stale, and
# the verifier compares their signing time with the ``transitioned_at`` in their payload.
TIME_BOUND_EVENT_TYPES: frozenset[str] = frozenset({"election_started", "election_closed", "tally_completed"})

# Version 2 binds the message to its election and to the election's previous attested entry; version 1
# (neither) is still what older entries carry.
CANONICAL_MESSAGE_VERSION = 2

# Entries completed per sweep run, so a Rekor outage cannot stretch the hourly run.
_BACKFILL_BATCH_SIZE = 20


def get_public_payload(entry: AuditLogEntry) -> Any:
    if entry.event_type == "rekor_attestation_failed":
        return {}

    payload = entry.payload
    if isinstance(payload, dict):
        if entry.event_type == "election_started":
            public_payload: dict[str, object] = {}
            for key in (
                "genesis_chain_hash",
                "chain_version",
                "config_manifest",
                "config_manifest_sha256",
                "rekor_signer_public_key",
            ):
                if key in payload:
                    public_payload[key] = payload[key]
            candidates = payload.get("candidates")
            if isinstance(candidates, list):
                public_payload["candidates"] = [
                    {
                        "id": candidate.get("id"),
                        "freeipa_username": candidate.get("freeipa_username"),
                        "tiebreak_uuid": candidate.get("tiebreak_uuid"),
                    }
                    for candidate in candidates
                    if isinstance(candidate, dict)
                ]
            for key in ("automation", "scheduled_for", "transitioned_at"):
                if key in payload:
                    public_payload[key] = payload[key]
            if payload.get("actor") == "operations_hourly":
                public_payload["actor"] = "operations_hourly"
            return public_payload

        public_payload = dict(payload)
        if payload.get("actor") != "operations_hourly":
            public_payload.pop("actor", None)
        if entry.event_type == "election_closed":
            # Keep final chain head public while withholding sensitive close counters.
            public_payload.pop("credentials_affected", None)
            public_payload.pop("emails_scrubbed", None)
            public_payload.pop("voters_unreached", None)
        return public_payload
    return {"data": payload}


def _previous_attestation_digest(entry: AuditLogEntry) -> str | None:
    """Digest of the election's previous attested-type entry, or None for the first.

    "Previous" is the highest-id entry of an attested event type below this one, whether or not it
    got signed: an entry the sweep abandoned or refused stays in the chain, so the entries after it
    commit to the digest it will get if it is signed later, and the verifier can recompute that from
    the export. ``rekor_attestation_failed`` / ``_disabled`` rows are not attested types and do not
    take part. Once signed, the stored digest is used; otherwise the digest is derived the same way.
    """
    previous = (
        AuditLogEntry.objects.filter(
            election_id=entry.election_id, event_type__in=ATTESTED_EVENT_TYPES, id__lt=entry.id
        )
        .order_by("-id")
        .first()
    )
    if previous is None:
        return None
    if previous.rekor_log_id and previous.rekor_message_digest_hex:
        return previous.rekor_message_digest_hex
    return hashlib.sha256(get_canonical_bytes(previous)).hexdigest()


def get_canonical_bytes(entry: AuditLogEntry) -> bytes:
    canonical_obj = {
        "election_id": entry.election_id,
        "event_type": entry.event_type,
        "payload": get_public_payload(entry),
        # Fixed by the entry's position, so a forged entry cannot be slotted in without breaking the chain.
        "previous_digest": _previous_attestation_digest(entry),
    }
    return json.dumps(canonical_obj, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _load_private_key() -> ec.EllipticCurvePrivateKey:
    key_value = settings.ELECTION_REKOR_SIGNING_KEY.strip()
    if not key_value:
        raise ValueError("ELECTION_REKOR_SIGNING_KEY is not configured")

    if key_value.startswith("-----"):
        pem_bytes = key_value.encode("utf-8")
    else:
        with open(key_value, "rb") as key_file:
            pem_bytes = key_file.read()

    loaded_key = serialization.load_pem_private_key(pem_bytes, password=None)
    if not isinstance(loaded_key, ec.EllipticCurvePrivateKey):
        raise TypeError("ELECTION_REKOR_SIGNING_KEY must be an EC private key")
    if not isinstance(loaded_key.curve, ec.SECP256R1):
        raise ValueError("ELECTION_REKOR_SIGNING_KEY must use curve P-256")

    return loaded_key


def _public_key_pem(private_key: ec.EllipticCurvePrivateKey) -> bytes:
    return private_key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )


def signer_public_key_pem() -> str:
    """The key Rekor entries are signed with, for the attested ``election_started`` payload.

    Verifiers compare the key of each Rekor entry with it and with the fingerprint published
    in the repository, so a different key (anyone can create a valid Rekor entry) is rejected.
    """
    return _public_key_pem(_load_private_key()).decode("ascii")


def _extract_conflict_uuid(response: requests.Response) -> str:
    location = str(response.headers.get("Location") or "").strip()
    if location:
        return location.rstrip("/").split("/")[-1]

    body = response.json()
    if isinstance(body, dict):
        uuid_value = body.get("uuid")
        if isinstance(uuid_value, str) and uuid_value.strip():
            return uuid_value.strip()

        location_value = body.get("Location")
        if isinstance(location_value, str) and location_value.strip():
            return location_value.rstrip("/").split("/")[-1]

        if len(body) == 1:
            wrapper_uuid = next(iter(body.keys()))
            if isinstance(wrapper_uuid, str) and wrapper_uuid.strip():
                return wrapper_uuid.strip()

    raise ValueError("Unable to determine Rekor UUID from 409 response")


def _parse_log_entry(body: object) -> tuple[str, int, datetime]:
    """The id, log index and integrated time from Rekor's ``{uuid: entry}`` answer (201 and GET alike)."""
    if not isinstance(body, dict) or len(body) != 1:
        raise ValueError("Unexpected Rekor entry response shape")
    log_id, wrapper = next(iter(body.items()))
    if not isinstance(wrapper, dict):
        raise ValueError("Unexpected Rekor entry wrapper shape")
    return (
        str(log_id),
        int(wrapper["logIndex"]),
        datetime.fromtimestamp(int(wrapper["integratedTime"]), tz=UTC),
    )


def _fetch_log_position(*, endpoint: str, log_id: str) -> tuple[int, datetime]:
    """The log index and integrated time Rekor holds for an existing entry; raises if it cannot say."""
    response = requests.get(
        f"{endpoint}/api/v1/log/entries/{log_id}",
        timeout=int(settings.ELECTION_REKOR_TIMEOUT_SECONDS),
    )
    response.raise_for_status()
    fetched_id, log_index, integrated_time = _parse_log_entry(response.json())
    if fetched_id != log_id:
        raise ValueError(f"Rekor returned entry {fetched_id}, not {log_id}")
    return log_index, integrated_time


def _backfill_log_positions() -> None:
    """Fill the index and time of entries stored without them (the old 409 path), a few per run.

    Only the two metadata columns are written: the attested id, digest and message stay as signed.
    """
    incomplete = AuditLogEntry.objects.filter(
        event_type__in=ATTESTED_EVENT_TYPES, rekor_log_id__isnull=False, rekor_log_index__isnull=True
    ).order_by("id")[:_BACKFILL_BATCH_SIZE]
    for entry in incomplete:
        try:
            log_index, integrated_time = _fetch_log_position(
                endpoint=entry.rekor_endpoint or settings.ELECTION_REKOR_ENDPOINT.strip().rstrip("/"),
                log_id=entry.rekor_log_id,
            )
        except Exception:
            logger.exception(
                "Fetching the Rekor entry of audit entry id=%s failed",
                entry.id,
                extra=current_exception_log_fields(),
            )
            continue
        AuditLogEntry.objects.filter(pk=entry.pk).update(
            rekor_log_index=log_index, rekor_integrated_time=integrated_time
        )


def _attest_entry(entry: AuditLogEntry) -> None:
    if entry.rekor_log_id:
        return

    canonical_bytes = get_canonical_bytes(entry)
    digest_hex = hashlib.sha256(canonical_bytes).hexdigest()

    private_key = _load_private_key()
    signature_der_bytes = private_key.sign(canonical_bytes, ec.ECDSA(hashes.SHA256()))
    # Rekor hashedrekord requires base64(PEM), not base64(DER), for the public key.
    pubkey_pem_bytes = _public_key_pem(private_key)

    payload: dict[str, object] = {
        "apiVersion": "0.0.1",
        "kind": "hashedrekord",
        "spec": {
            "data": {
                "hash": {
                    "algorithm": "sha256",
                    "value": digest_hex,
                }
            },
            "signature": {
                "content": base64.b64encode(signature_der_bytes).decode("ascii"),
                "publicKey": {
                    "content": base64.b64encode(pubkey_pem_bytes).decode("ascii"),
                },
            },
        },
    }

    endpoint = settings.ELECTION_REKOR_ENDPOINT.strip().rstrip("/")
    timeout_seconds = settings.ELECTION_REKOR_TIMEOUT_SECONDS
    total_attempts = settings.ELECTION_REKOR_RETRY_COUNT + 1

    last_error: Exception | None = None
    for _ in range(max(total_attempts, 1)):
        try:
            response = requests.post(
                f"{endpoint}/api/v1/log/entries",
                json=payload,
                timeout=timeout_seconds,
            )

            if response.status_code == 201:
                rekor_log_id, rekor_log_index, rekor_integrated_time = _parse_log_entry(response.json())
            elif response.status_code == 409:
                # The entry already exists (for example a retry after a lost response). The verifier compares
                # Rekor's index and time of that entry with the stored ones, so fetch them.
                rekor_log_id = _extract_conflict_uuid(response)
                rekor_log_index, rekor_integrated_time = _fetch_log_position(endpoint=endpoint, log_id=rekor_log_id)
            else:
                response.raise_for_status()
                raise ValueError(f"Unexpected Rekor response status: {response.status_code}")

            entry.rekor_log_id = rekor_log_id
            entry.rekor_endpoint = endpoint
            entry.rekor_log_index = rekor_log_index
            entry.rekor_integrated_time = rekor_integrated_time
            entry.rekor_message_digest_hex = digest_hex
            entry.rekor_canonical_message_version = CANONICAL_MESSAGE_VERSION
            entry.save(
                update_fields=[
                    "rekor_log_id",
                    "rekor_endpoint",
                    "rekor_log_index",
                    "rekor_integrated_time",
                    "rekor_message_digest_hex",
                    "rekor_canonical_message_version",
                ]
            )
            return
        except Exception as exc:  # noqa: BLE001  retried; the last error is re-raised below
            last_error = exc

    if last_error is not None:
        raise last_error


def attestation_configured() -> bool:
    return bool(settings.ELECTION_REKOR_ENDPOINT.strip() and settings.ELECTION_REKOR_SIGNING_KEY.strip())


def _record_failure(entry: AuditLogEntry, error_type: str) -> None:
    """Count a failed attempt and publish ``rekor_attestation_failed`` on the entry's first failure only.

    Every public row carries a timestamp, so one row per attempt would publish when each retry ran. The
    compare-and-set keeps it to one row per entry even if the on-commit attempt and the sweep race.
    """
    first_failure = AuditLogEntry.objects.filter(pk=entry.pk, rekor_failure_count=0).update(rekor_failure_count=1)
    if first_failure:
        AuditLogEntry.objects.create(
            election_id=entry.election_id,
            event_type="rekor_attestation_failed",
            is_public=True,
            payload={"error_type": error_type},
        )
    else:
        AuditLogEntry.objects.filter(pk=entry.pk).update(rekor_failure_count=F("rekor_failure_count") + 1)


def attempt_attestation(entry: AuditLogEntry) -> bool:
    """One attestation attempt that never raises; failures are logged and counted."""
    try:
        # A savepoint, so a database error cannot poison a caller's transaction (the election start's).
        with transaction.atomic():
            _attest_entry(entry)
    except Exception as exc:
        logger.exception(
            "Rekor attestation failed for audit entry id=%s",
            entry.id,
            extra=current_exception_log_fields(),
        )
        try:
            _record_failure(entry, error_type=type(exc).__name__)
        except Exception:
            logger.exception(
                "Recording the Rekor attestation failure failed for audit entry id=%s",
                entry.id,
                extra=current_exception_log_fields(),
            )
        return False
    return True


def attest_pending_entries() -> int:
    """Retry every unattested entry once; run hourly by ``election_lifecycle_automation``.

    The vote path and the event writers make one attempt and leave the rest to this sweep, so a Rekor
    outage never slows a request. An entry is abandoned after ``ELECTION_REKOR_SWEEP_MAX_FAILURES``
    failed attempts. Returns how many entries were attested.

    A start, close or tally entry older than ``ELECTION_REKOR_MAX_ENTRY_AGE_SECONDS`` is not signed but
    reported at ERROR: the sweep signs whatever the database holds, so a row rewritten and re-queued
    long after the event would otherwise get a valid signature. The age is the row's own timestamp,
    which a database writer can also set; the verifier's check of Rekor's integrated time against
    ``transitioned_at`` is what holds up in that case.
    """
    if not attestation_configured():
        return 0
    cutoff = timezone.now() - timedelta(seconds=settings.ELECTION_REKOR_MAX_ENTRY_AGE_SECONDS)
    attested = 0
    for entry in _pending_entries().order_by("id"):
        if entry.event_type in TIME_BOUND_EVENT_TYPES and entry.timestamp < cutoff:
            logger.error(
                "rekor.stale_entry_not_attested audit_entry_id=%s election_id=%s event_type=%s created_at=%s",
                entry.id,
                entry.election_id,
                entry.event_type,
                entry.timestamp.isoformat(),
            )
            continue
        if _waits_for_an_earlier_entry(entry):
            continue
        attested += attempt_attestation(entry)
    _backfill_log_positions()
    return attested


def _pending_entries() -> QuerySet[AuditLogEntry]:
    """Entries that still await attestation and that the sweep will still retry."""
    return AuditLogEntry.objects.filter(
        event_type__in=ATTESTED_EVENT_TYPES,
        rekor_log_id__isnull=True,
        rekor_failure_count__lt=settings.ELECTION_REKOR_SWEEP_MAX_FAILURES,
    )


def _waits_for_an_earlier_entry(entry: AuditLogEntry) -> bool:
    """Whether an earlier event of the entry's election is still unattested, abandoned or not.

    Rekor integration times must follow the order of the events. An abandoned entry holds the later
    ones back too: once an operator resets it, it is attested first and the order is intact. An entry
    the sweep refuses as stale is never attested, so it holds nobody back.
    """
    stale_cutoff = timezone.now() - timedelta(seconds=settings.ELECTION_REKOR_MAX_ENTRY_AGE_SECONDS)
    return (
        AuditLogEntry.objects.filter(
            election_id=entry.election_id,
            event_type__in=ATTESTED_EVENT_TYPES,
            rekor_log_id__isnull=True,
            id__lt=entry.id,
        )
        .exclude(event_type__in=TIME_BOUND_EVENT_TYPES, timestamp__lt=stale_cutoff)
        .exists()
    )


def schedule_attestation(entry: AuditLogEntry) -> None:
    if entry.event_type not in ATTESTED_EVENT_TYPES:
        return
    if not attestation_configured():
        logger.warning("Rekor attestation is not configured; audit entry id=%s stays unattested", entry.id)
        return

    def _on_commit() -> None:
        # The sweep goes in id order; attesting this entry first would log it in Rekor ahead of an
        # earlier event of the election, which the audit verifier reports as out of order.
        if _waits_for_an_earlier_entry(entry):
            return
        attempt_attestation(entry)

    try:
        if transaction.get_connection().in_atomic_block:
            transaction.on_commit(_on_commit)
        else:
            _on_commit()
    except Exception:
        logger.exception(
            "Rekor attestation scheduling failed for audit entry id=%s",
            entry.id,
            extra=current_exception_log_fields(),
        )
