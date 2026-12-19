#!/usr/bin/env python3
"""
Verify the Rekor attestations in public-audit.json.

Get this script from the repository (https://github.com/AlmaLinux/astra, astra_app/core/static/), not from
the site whose election you are auditing, and compare its SHA-256 with the one in the release notes of the
release you deploy (see "Verification scripts" in docs/runbooks/meek-stv-elections.md).

What it checks, for every attested event:
  1. The canonical message recomputed from the exported event hashes to the digest in the export
     (the message includes the election id, so an attestation cannot be moved to another election; a
     version 1 message, which has none, is refused for an election whose attested start says chain version 2).
  2. Online: the Rekor entry named by the export exists on an allow-listed HTTPS Rekor host (no port, no
     dot segments), its logged hash is that digest, its log id, index and integrated time are the exported
     ones, and the public key it was signed with is the pinned signer key. That key must also be
     the one the attested election_started payload commits to.
  3. election_started and election_closed are attested (an export without them proves nothing), and so is
     every chain_head_checkpoint and tally_completed entry of a finished election.
  4. The entries were logged in the order of the events (integrated times never go backwards), which a
     digest match alone does not show.
  5. Version 2 messages form a chain: each commits to the digest of the election's previous attested event
     (start, extension, checkpoint, close, tally), so a removed, inserted, reordered or rewritten entry breaks
     every later digest. The last entry of the chain is not protected by it.
  6. The start, close and tally were logged within 7 hours of the transitioned_at in their payload. A
     later signature is what a forged entry, re-signed after the fact, looks like.
  Neither 5 nor 6 can rule out a forger who controls the app's database AND rewrites the times: for that,
  search Rekor for every entry signed by Astra's key in the election window (see the runbook).

Result:
  valid                 every check passed, online, against a pinned signer key.        exit code 0
  invalid               a check failed.                                                  exit code 1
  untrusted_local_only  nothing failed, but the evidence rests on the file itself       exit code 4
                        (offline run, or no signer key pinned).

This script does NOT verify Rekor's signatures or inclusion proofs; it needs only the Python standard library.
For that, run rekor-cli or cosign on each entry as described in docs/runbooks/meek-stv-elections.md.
It also does not look at the ballots: run verify-ballot-chain.py with public-ballots.json next to it.
"""

from __future__ import annotations

# ===== USER INPUT =====
# Download public-audit.json from the election page and keep it next to this script.
audit_file: str = "public-audit.json"
# False skips the Rekor lookups; the result can then never be better than untrusted_local_only.
verify_rekor_online: bool = True
# Hosts the entry URLs in the file may point to. Add your own only if you run a private Rekor.
allowed_rekor_hosts: tuple[str, ...] = ("rekor.sigstore.dev",)
# ===== END OF USER INPUT =====

# SHA-256 of the DER SubjectPublicKeyInfo of the Rekor signing key the project publishes
# (`openssl pkey -pubin -in key.pub -outform DER | sha256sum`; see docs/runbooks/meek-stv-elections.md).
# This is the PRODUCTION key (`openssl pkey -in rekor-signing-key.pem -pubout -outform DER | sha256sum`), never
# the development one. While it is empty the best possible result is untrusted_local_only. Several entries are
# allowed so a key can be rotated.
TRUSTED_SIGNER_SHA256: tuple[str, ...] = ("036c59f9dac46e992f862449234d71c27bfe068c4a64b12e96f247fd5d0a287d",)

import base64  # noqa: E402
import hashlib  # noqa: E402
import json  # noqa: E402
import re  # noqa: E402
from datetime import UTC, datetime, timedelta  # noqa: E402
from urllib import request as _urllib_request  # noqa: E402
from urllib.parse import urlsplit  # noqa: E402

STATUS_VALID = "valid"
STATUS_INVALID = "invalid"
STATUS_UNTRUSTED = "untrusted_local_only"
_EXIT_CODES = {STATUS_VALID: 0, STATUS_INVALID: 1, STATUS_UNTRUSTED: 4}

# The audit export is only published once an election is over, so both must be there and attested.
_REQUIRED_ATTESTED = ("election_started", "election_closed")
# Attested whenever they exist; an unattested one in a finished election is as good as a missing entry.
_ATTESTED_ONCE_FINISHED = ("chain_head_checkpoint", "tally_completed")
# The events whose messages commit to the previous one (core.elections_timestamping.ATTESTED_EVENT_TYPES), in
# export order. rekor_attestation_failed / rekor_attestation_disabled rows are not part of the chain.
_CHAINED_EVENT_TYPES = frozenset(
    {"election_started", "election_end_extended", "chain_head_checkpoint", "election_closed", "tally_completed"}
)
# These must be signed soon after they happened. The server's sweep refuses to sign them once their row is
# older than ELECTION_REKOR_MAX_ENTRY_AGE_SECONDS (6 hours by default); the sweep runs hourly and one run may
# take a while, so 7 hours covers every honest signature. A later one is not something the app produces: it is
# a re-signed (possibly forged) entry, or an operator who overrode the limit after a long Rekor outage.
_TIME_BOUND_EVENT_TYPES = frozenset({"election_started", "election_closed", "tally_completed"})
_MAX_SIGNING_DELAY = timedelta(hours=7)
# Rekor's clock against the app's: both are NTP-synchronised, so minutes are ample.
_CLOCK_SKEW = timedelta(minutes=5)
# Exactly the entry path and a plain id: no dot segments, escapes, query or fragment can redirect the fetch.
_REKOR_ENTRY_URL_PATH = re.compile(r"/api/v1/log/entries/[A-Za-z0-9_-]+")
_HEX64 = re.compile(r"[0-9a-f]{64}")


def _parse_exported_time(value: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError(f"the exported integrated time is not a string: {value!r}")
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def exit_code_for(status: str) -> int:
    return _EXIT_CODES[status]


def _canonical_bytes(
    *, event_type: object, payload: object, election_id: object = None, previous_digest: str | None = None
) -> bytes:
    """Canonical message bytes (must match core.elections_timestamping.get_canonical_bytes).

    Version 2 messages carry the election id and the digest of the election's previous attested entry
    (null for the first); version 1 (older entries) has neither.
    """
    message: dict[str, object] = {"event_type": event_type, "payload": payload}
    if election_id is not None:
        message["election_id"] = election_id
        message["previous_digest"] = previous_digest
    return json.dumps(message, sort_keys=True, separators=(",", ":")).encode("utf-8")


def public_key_sha256(*, pem: str) -> str:
    """SHA-256 of the DER SubjectPublicKeyInfo inside a PEM public key (what openssl calls the key's DER form)."""
    lines = [line.strip() for line in pem.strip().splitlines()]
    if len(lines) < 3 or lines[0] != "-----BEGIN PUBLIC KEY-----" or lines[-1] != "-----END PUBLIC KEY-----":
        raise ValueError("not a PEM public key")
    return hashlib.sha256(base64.b64decode("".join(lines[1:-1]), validate=True)).hexdigest()


class _NoRedirect(_urllib_request.HTTPRedirectHandler):
    """A redirect would leave the host that was checked against the allow-list."""

    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


def _signing_time_problem(*, payload: object, signed_at: datetime) -> str:
    """Why Rekor's integrated time is not close enough to the attested ``transitioned_at``, or '' when it is.

    ``transitioned_at`` is inside the signed payload, so this catches a forged entry that was re-signed
    later with the original time left in; a forger who rewrites the time as well is caught only by the
    Rekor search by public key described in the runbook.
    """
    try:
        raw = payload.get("transitioned_at") if isinstance(payload, dict) else None
        transitioned = _parse_exported_time(raw)
        delay = signed_at - transitioned
    except (ValueError, TypeError):
        return "the attested payload has no usable transitioned_at, so the time it was signed cannot be checked"
    if delay > _MAX_SIGNING_DELAY:
        return (
            f"signed {delay} after its transitioned_at ({transitioned.isoformat()}), more than the "
            f"{_MAX_SIGNING_DELAY} the app allows: this entry was signed late, so it may be a re-signed rewrite"
        )
    if delay < -_CLOCK_SKEW:
        return f"signed {-delay} before its transitioned_at ({transitioned.isoformat()}): the time cannot be right"
    return ""


def _fetch_json(url: str) -> object:
    with _urllib_request.build_opener(_NoRedirect).open(url, timeout=15) as response:
        return json.loads(response.read().decode("utf-8"))


def _entry_url_problem(url: str, allowed_hosts: tuple[str, ...]) -> str:
    """Why this URL must not be fetched, or '' when it may be."""
    if not url:
        return "missing rekor_entry_url"
    parts = urlsplit(url)
    if parts.scheme != "https":
        return f"rekor_entry_url is not https: {url}"
    try:
        port = parts.port
    except ValueError:
        port = -1
    if (
        "\\" in url
        or port is not None
        or parts.username is not None
        or parts.password is not None
        or parts.hostname not in allowed_hosts
    ):
        return f"rekor_entry_url host is not an allowed Rekor host ({', '.join(allowed_hosts)}), or has a port: {url}"
    if parts.query or parts.fragment or not _REKOR_ENTRY_URL_PATH.fullmatch(parts.path):
        return f"rekor_entry_url is not a plain Rekor entry URL: {url}"
    return ""


def _fetch_entry_signer(*, url: str, digest: str, stamp: dict[str, object]) -> tuple[str, datetime]:
    """Fetch a Rekor entry, require it to log `digest` and to be the exported one; return its signer and time.

    `stamp` is the exported timestamping object: Rekor's log id, index and integrated time must equal it.
    """
    wrapper = _fetch_json(url)
    if not isinstance(wrapper, dict) or len(wrapper) != 1:
        raise ValueError("unexpected Rekor response shape")
    log_id, entry = next(iter(wrapper.items()))
    if log_id != stamp.get("rekor_log_id"):
        raise ValueError(f"Rekor returned entry {log_id}, the export says {stamp.get('rekor_log_id')}")
    if entry["logIndex"] != stamp.get("rekor_log_index"):
        raise ValueError(f"Rekor log index {entry['logIndex']} differs from the exported {stamp.get('rekor_log_index')}")
    body = json.loads(base64.b64decode(entry["body"]).decode("utf-8"))
    if body["kind"] != "hashedrekord":
        raise ValueError(f"unexpected Rekor entry kind {body['kind']!r}")
    spec = body["spec"]
    logged = spec["data"]["hash"]
    if logged["algorithm"] != "sha256" or str(logged["value"]).lower() != digest:
        raise ValueError(f"Rekor logged hash {logged['value']} differs from the exported digest")
    signer_pem = base64.b64decode(spec["signature"]["publicKey"]["content"]).decode("ascii")
    integrated = datetime.fromtimestamp(int(entry["integratedTime"]), tz=UTC)
    if integrated != _parse_exported_time(stamp.get("rekor_integrated_time")):
        raise ValueError(f"Rekor integrated time {integrated.isoformat()} differs from the exported one")
    print(f"    rekor timestamp: {integrated.isoformat()}")
    return public_key_sha256(pem=signer_pem), integrated


def verify_audit_log(
    *,
    audit_data: dict[str, object],
    verify_online: bool,
    trusted_signers: tuple[str, ...],
    allowed_hosts: tuple[str, ...],
) -> str:
    """Check the export's attestations; prints one line per check and returns the overall status."""
    print("Rekor Attestation Verification")
    print("=" * 60)

    failures: list[str] = []

    def fail(message: str) -> None:
        failures.append(message)
        print(f"  ✗ {message}")

    audit_log = audit_data.get("audit_log")
    election = audit_data.get("election")
    election_id = election.get("id") if isinstance(election, dict) else None
    if not isinstance(audit_log, list):
        fail("public-audit.json has no audit_log list")
        audit_log = []
    if not isinstance(election_id, int):
        fail("public-audit.json has no election id; version 2 digests cannot be checked")

    # The signer the attested election_started commits to; every entry must be signed by it.
    committed_signer = ""
    # From the election_started payload, which the attestation covers: the file's top-level
    # chain_version is not attested, so it must not decide which messages are accepted.
    attested_chain_version: object = None
    for event in audit_log:
        if isinstance(event, dict) and event.get("event_type") == "election_started":
            payload = event.get("payload")
            if isinstance(payload, dict):
                attested_chain_version = payload.get("chain_version")
            pem = payload.get("rekor_signer_public_key") if isinstance(payload, dict) else None
            if isinstance(pem, str):
                try:
                    committed_signer = public_key_sha256(pem=pem)
                except ValueError as exc:
                    fail(f"election_started carries an unreadable signer key ({exc})")
    if committed_signer:
        print(f"Signer key committed in election_started: {committed_signer}")
        if trusted_signers and committed_signer not in trusted_signers:
            fail("the signer key in election_started is not one of the pinned keys")

    finished = any(isinstance(e, dict) and e.get("event_type") == "election_closed" for e in audit_log)
    attested_types: set[str] = set()
    seen_signers: set[str] = set()
    # Integrated time of the previous attested event, for the order check.
    previous_time: tuple[str, datetime] | None = None
    # Digest of the previous chained event, which the next version 2 message must commit to.
    previous_digest: str | None = None
    for event in audit_log:
        if not isinstance(event, dict):
            fail("audit_log holds a non-object event")
            continue
        event_type = str(event.get("event_type") or "unknown")
        timestamping = event.get("timestamping")
        print()
        print(f"- event_type: {event_type}")
        if not isinstance(timestamping, dict):
            if event_type in _REQUIRED_ATTESTED or (finished and event_type in _ATTESTED_ONCE_FINISHED):
                fail(f"{event_type} carries no attestation")
            if event_type in _CHAINED_EVENT_TYPES and isinstance(election_id, int):
                # Unsigned (abandoned or refused by the sweep), but later entries committed to its digest.
                previous_digest = hashlib.sha256(
                    _canonical_bytes(
                        event_type=event_type,
                        payload=event.get("payload"),
                        election_id=election_id,
                        previous_digest=previous_digest,
                    )
                ).hexdigest()
            continue

        message_version = timestamping.get("canonical_message_version")
        if message_version not in (1, 2):
            fail(f"unknown canonical_message_version {message_version!r}")
            continue
        if message_version != 2 and attested_chain_version == 2:
            fail(f"{event_type}: a version 1 canonical message (no election id) is not accepted for this election")
            continue
        expected_digest = str(timestamping.get("message_digest_hex") or "").strip().lower()
        computed_digest = hashlib.sha256(
            _canonical_bytes(
                event_type=event.get("event_type"),
                payload=event.get("payload"),
                # A missing id for a version 2 message gives a digest that cannot match.
                election_id=election_id if message_version == 2 else None,
                previous_digest=previous_digest,
            )
        ).hexdigest()
        if event_type in _CHAINED_EVENT_TYPES:
            # Whatever Rekor actually logged, so one broken link is reported once, not at every later entry.
            previous_digest = expected_digest if _HEX64.fullmatch(expected_digest) else None
        if computed_digest != expected_digest:
            fail(
                f"{event_type}: digest mismatch (computed={computed_digest} exported={expected_digest}): the "
                "event was changed, or an attestation of this election was removed, inserted or reordered "
                "before it (the attestation chain is broken)"
            )
            continue
        print(f"  ✓ digest: {computed_digest}")
        attested_types.add(event_type)

        if event_type == "chain_head_checkpoint":
            head = event.get("payload", {}).get("chain_head") if isinstance(event.get("payload"), dict) else None
            if not isinstance(head, str) or not _HEX64.fullmatch(head):
                fail("chain_head_checkpoint has no valid chain_head")

        try:
            exported_time = _parse_exported_time(timestamping.get("rekor_integrated_time"))
        except ValueError:
            exported_time = None
            if verify_online:
                fail(f"{event_type}: the export has no usable rekor_integrated_time")
        if exported_time is not None:
            if previous_time is not None and exported_time < previous_time[1]:
                fail(
                    f"{event_type}: logged at {exported_time.isoformat()}, before the {previous_time[0]} "
                    f"event ({previous_time[1].isoformat()}) that precedes it: entries are out of order"
                )
            previous_time = (event_type, exported_time)
            if message_version == 2 and event_type in _TIME_BOUND_EVENT_TYPES:
                problem = _signing_time_problem(payload=event.get("payload"), signed_at=exported_time)
                if problem:
                    fail(f"{event_type}: {problem}")

        if not verify_online:
            continue
        url = str(timestamping.get("rekor_entry_url") or "").strip()
        print(f"  rekor_entry_url: {url or '<missing>'}")
        problem = _entry_url_problem(url, allowed_hosts)
        if problem:
            fail(f"{event_type}: {problem}")
            continue
        try:
            signer, _logged_at = _fetch_entry_signer(url=url, digest=expected_digest, stamp=timestamping)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            fail(f"{event_type}: Rekor check failed ({type(exc).__name__}: {exc})")
            continue
        seen_signers.add(signer)
        print(f"  ✓ online: Rekor logged this digest, signed by key {signer}")
        if trusted_signers and signer not in trusted_signers:
            fail(f"{event_type}: signed by a key that is not pinned")
        if committed_signer and signer != committed_signer:
            fail(f"{event_type}: signed by a key other than the one election_started commits to")

    print()
    for required in _REQUIRED_ATTESTED:
        if required not in attested_types and not any(required in failure for failure in failures):
            fail(f"no attested {required} event")

    if failures:
        print(f"✗ INVALID: {len(failures)} check(s) failed.")
        return STATUS_INVALID
    if not verify_online:
        print("UNTRUSTED (local only): digests are consistent, but nothing was checked against Rekor.")
        print("Run again with verify_rekor_online = True.")
        return STATUS_UNTRUSTED
    if not trusted_signers:
        print("UNTRUSTED (local only): the Rekor entries match, but no signer key is pinned in this script.")
        print(f"Keys seen: {', '.join(sorted(seen_signers))}")
        print("Compare them with the fingerprint published in docs/runbooks/meek-stv-elections.md.")
        return STATUS_UNTRUSTED
    print("✓ VALID: every attestation matches a Rekor entry signed by the pinned key.")
    print("Signatures and inclusion proofs are not checked here; see the runbook for rekor-cli / cosign.")
    return STATUS_VALID


def main() -> int:
    with open(audit_file, encoding="utf-8") as f:
        audit_data = json.load(f)
    if not isinstance(audit_data, dict):
        raise SystemExit("public-audit.json must contain a JSON object")
    return exit_code_for(
        verify_audit_log(
            audit_data=audit_data,
            verify_online=verify_rekor_online,
            trusted_signers=TRUSTED_SIGNER_SHA256,
            allowed_hosts=allowed_rekor_hosts,
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
