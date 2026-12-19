#!/usr/bin/env python3
"""
Verify the public ballot chain and your own ballot (local check).

Get this script from the repository (https://github.com/AlmaLinux/astra, astra_app/core/static/), not from
the site whose election you are auditing, and compare its SHA-256 with the one in docs/runbooks/meek-stv-elections.md.

Needs public-ballots.json and public-audit.json, both downloaded from the election, next to this script.
It does not contact any server.

What it checks:
  - The ballots form one unbroken SHA-256 chain from the election's genesis hash to the published head.
  - The genesis hash is the one the attested election_started event commits to. For elections started with the
    config manifest (chain version 2) it is derived from the manifest digest, and the manifest in the audit
    file must hash to the digest in that event. Older elections use the original genesis rule.
  - The chain head equals the head in the attested election_closed event, and every attested
    chain_head_checkpoint head is a point on the chain, in order. Rewriting a stored ballot and recomputing
    the hashes after it changes the head, so it shows up here.
  - Both files belong to the same election and the same chain.
  - Your own row: your receipt code is in the file, it is the one counted for you, its previous ledger hash
    is your receipt's, and its ranking and weight are the ones you enter below.

It trusts the attestations in public-audit.json only as far as verify-audit-log.py has checked them against
Rekor; run that script too. Algorithm: SHA-256 chaining (astra_app/core/tokens.py election_chain_next_hash).

Exit code: 0 everything checked passed, 1 a check failed, 3 your receipt is not in the export,
4 nothing failed but something could not be checked (no audit file, or your ranking was not entered).
"""

from __future__ import annotations

# ===== YOUR BALLOT DETAILS =====
# Copy/paste these values from the same labels shown in the Astra UI and email.

# Find this on the ballot verification page for the election, or on the election page URL/export.
election_id = 1
# Ballot receipt code: find this in the vote receipt email or on the ballot verification page.
ballot_receipt_code = "your-ballot-receipt-code"
# Previous ledger hash: find this in the vote receipt email or in Advanced receipt info on the ballot verification page.
previous_ledger_hash = "previous-ledger-hash-from-receipt"  # Optional
# Current ledger hash: find this on the election page after the election closes, or leave empty.
current_ledger_hash = "current-ledger-hash-from-election-page"  # Optional
# Your vote is secret, so the server cannot tell you what it stored: enter your own ranking here, as the
# comma-separated candidate usernames in your order of preference, and the weight on your receipt.
my_ranking = ""  # for example "alice,bob"
my_weight = 1

# Downloads from the election page; keep them next to this script.
ballots_file = "public-ballots.json"
audit_file = "public-audit.json"
# ===== END OF USER INPUT =====

import hashlib  # noqa: E402
import json  # noqa: E402
from collections.abc import Callable  # noqa: E402

EXIT_FAILED = 1
EXIT_RECEIPT_NOT_FOUND = 3
EXIT_INCOMPLETE = 4


def compute_genesis_hash(election_id: int) -> str:
    """Genesis hash of an election started before the config manifest (core.tokens.election_genesis_chain_hash)."""
    data = f"election:{election_id}. alex estuvo aquí, dejándose el alma.".encode()
    return hashlib.sha256(data).hexdigest()


def manifest_sha256(manifest: dict[str, object]) -> str:
    """Digest of the manifest's canonical JSON (core.election_chain.config_manifest_sha256)."""
    return hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def compute_anchor_genesis_hash(*, election_id: int, manifest_digest: str) -> str:
    """Genesis hash of a chain anchored to a manifest (core.tokens.election_chain_anchor_hash)."""
    return hashlib.sha256(f"election-v2:{election_id}:{manifest_digest}".encode()).hexdigest()


def compute_chain_hash(*, previous_chain_hash: str, ballot_hash: str) -> str:
    """Next chain hash (must match core.tokens.election_chain_next_hash)."""
    return hashlib.sha256(f"{previous_chain_hash}:{ballot_hash}".encode()).hexdigest()


def reconstruct_chain_order(*, ballots: list[dict[str, object]], genesis_hash: str) -> list[dict[str, object]]:
    """Return ballots in chain order without relying on export ordering.

    Raises ValueError if the export is inconsistent (forks, cycles, disconnected sets,
    or per-row chain hash mismatches).
    """

    by_previous: dict[str, dict[str, object]] = {}
    for row in ballots:
        previous = str(row.get("previous_chain_hash") or "").strip()
        if not previous:
            raise ValueError("ballot row missing previous_chain_hash")
        if previous in by_previous:
            raise ValueError(f"fork detected: multiple ballots claim previous_chain_hash={previous}")
        by_previous[previous] = row

    if ballots and genesis_hash not in by_previous:
        raise ValueError("missing genesis linkage: no ballot references the election genesis hash")

    ordered: list[dict[str, object]] = []
    visited_chain_hashes: set[str] = set()
    current = genesis_hash

    while current in by_previous:
        row = by_previous[current]
        ballot_hash = str(row.get("ballot_hash") or "").strip()
        exported_chain_hash = str(row.get("chain_hash") or "").strip()

        if not ballot_hash:
            raise ValueError("ballot row missing ballot_hash")
        if not exported_chain_hash:
            raise ValueError("ballot row missing chain_hash")

        computed = compute_chain_hash(previous_chain_hash=current, ballot_hash=ballot_hash)
        if computed != exported_chain_hash:
            raise ValueError(
                "chain hash mismatch for ballot: "
                f"previous_chain_hash={current} ballot_hash={ballot_hash} "
                f"computed={computed} exported={exported_chain_hash}"
            )

        if exported_chain_hash in visited_chain_hashes:
            raise ValueError("cycle detected in chain")
        visited_chain_hashes.add(exported_chain_hash)

        ordered.append(row)
        current = exported_chain_hash

    if len(ordered) != len(ballots):
        raise ValueError(
            "disconnected export: not all ballots are reachable from genesis "
            f"(reachable={len(ordered)} total={len(ballots)})"
        )

    return ordered


def _audit_event_payloads(audit_data: dict[str, object], event_type: str) -> list[dict[str, object]]:
    log = audit_data.get("audit_log")
    return [
        event["payload"]
        for event in (log if isinstance(log, list) else [])
        if isinstance(event, dict) and event.get("event_type") == event_type and isinstance(event.get("payload"), dict)
    ]


def _check_anchor(
    *, export: dict[str, object], audit_data: dict[str, object], election_id: int, fail: Callable[[str], None]
) -> set[str]:
    """Check that the audit file and the export describe the same chain root. Returns the manifest's usernames
    (empty for elections without a manifest)."""
    election = audit_data.get("election")
    summary: dict[str, object] = election if isinstance(election, dict) else {}
    for name, value in (("audit election_id", audit_data.get("election_id")), ("audit election.id", summary.get("id"))):
        if value != election_id:
            fail(f"{name} is {value!r}, not {election_id}: the audit file belongs to another election")
    for key in ("election_id", "chain_version", "chain_root_kind", "genesis_hash", "chain_head"):
        if audit_data.get(key) != export.get(key):
            fail(
                f"{key} differs between the two files (audit={audit_data.get(key)!r} "
                f"ballots={export.get(key)!r}); they are not one publication"
            )

    started = _audit_event_payloads(audit_data, "election_started")
    if len(started) != 1:
        fail(f"the audit file has {len(started)} election_started events, expected 1")
        return set()
    payload = started[0]
    attested_genesis = payload.get("genesis_chain_hash")
    if attested_genesis != export.get("genesis_hash"):
        fail("the genesis hash in the export is not the one in the attested election_started event")

    manifest = payload.get("config_manifest")
    if manifest is None:
        # The attested start carries no manifest: the original genesis rule, which the export must not dress up.
        if export.get("chain_version") != 1 or attested_genesis != compute_genesis_hash(election_id):
            fail("election_started has no manifest, but the chain is not the original election genesis")
        usernames: set[str] = set()
    else:
        if not isinstance(manifest, dict):
            fail("election_started config_manifest is not an object")
            return set()
        digest = manifest_sha256(manifest)
        if digest != payload.get("config_manifest_sha256"):
            fail("the manifest in election_started does not match its digest")
        if manifest.get("election_id") != election_id:
            fail("the manifest belongs to another election")
        if summary.get("config_manifest") != manifest:
            fail("the manifest in the election summary differs from the attested one")
        if attested_genesis != compute_anchor_genesis_hash(election_id=election_id, manifest_digest=digest):
            fail("the genesis hash is not derived from the attested manifest")
        if export.get("chain_version") != 2 or export.get("chain_root_kind") != "config_anchor_v2":
            fail("the attested start carries a manifest, but the export claims an older chain version")
        usernames = {str(c.get("freeipa_username")) for c in manifest.get("candidates", []) if isinstance(c, dict)}

    closed = _audit_event_payloads(audit_data, "election_closed")
    if len(closed) != 1:
        fail(f"the audit file has {len(closed)} election_closed events, expected 1")
    elif closed[0].get("chain_head") != export.get("chain_head"):
        fail(
            "the chain head is not the one in the attested election_closed event "
            f"(attested={closed[0].get('chain_head')} export={export.get('chain_head')})"
        )
    return usernames


def verify_chain(
    *,
    export: dict[str, object],
    audit_data: dict[str, object] | None,
    election_id: int,
    ballot_receipt_code: str,
    previous_ledger_hash: str,
    current_ledger_hash: str,
    my_ranking: str,
    my_weight: int | None,
) -> int:
    """Run every check, print the outcome and return the exit code."""
    failures: list[str] = []
    unchecked: list[str] = []

    def fail(message: str) -> None:
        failures.append(message)
        print(f"✗ {message}")

    print("Ballot Chain Verification")
    print("=" * 60)
    print(f"Election ID:         {election_id}")
    print(f"Ballot receipt code: {ballot_receipt_code}")

    if export.get("election_id") != election_id:
        fail(f"the export is for election {export.get('election_id')!r}, not {election_id}")
    genesis = str(export.get("genesis_hash") or "")
    expected_head = str(export.get("chain_head") or "")
    if not genesis or not expected_head:
        fail("the export has no genesis_hash or chain_head")
    if export.get("chain_version") == 1 and genesis != compute_genesis_hash(election_id):
        fail("the genesis hash is not the original election genesis for a version 1 chain")
    if current_ledger_hash.strip() and current_ledger_hash.strip() != expected_head:
        fail(f"current ledger hash mismatch: election page={current_ledger_hash} export={expected_head}")

    manifest_usernames: set[str] = set()
    if audit_data is None:
        unchecked.append(
            "no public-audit.json: the chain is not tied to the attested election_started and election_closed events"
        )
    else:
        manifest_usernames = _check_anchor(export=export, audit_data=audit_data, election_id=election_id, fail=fail)

    ballots = export.get("ballots")
    ordered: list[dict[str, object]] = []
    if not isinstance(ballots, list) or not all(isinstance(row, dict) for row in ballots):
        fail("ballots must be a list of objects")
    else:
        try:
            ordered = reconstruct_chain_order(ballots=ballots, genesis_hash=genesis)
        except ValueError as exc:
            fail(str(exc))
        else:
            head = str(ordered[-1]["chain_hash"]) if ordered else genesis
            print(f"Total ballots:       {len(ordered)}")
            if head != expected_head:
                fail(f"chain head mismatch: computed={head} expected={expected_head}")
            for row in ordered:
                unknown = {name for name in row.get("ranking", []) if manifest_usernames and name not in manifest_usernames}
                if unknown:
                    fail(f"a ballot ranks candidates that are not in the attested manifest: {sorted(unknown)}")

    if audit_data is not None and ordered:
        position_by_chain_hash = {str(row["chain_hash"]): index for index, row in enumerate(ordered)}
        last_position = -1
        for checkpoint in _audit_event_payloads(audit_data, "chain_head_checkpoint"):
            position = position_by_chain_hash.get(str(checkpoint.get("chain_head")))
            if position is None:
                fail(f"an attested chain head checkpoint is not on the chain: {checkpoint.get('chain_head')}")
            elif position < last_position:
                fail("attested chain head checkpoints are out of order")
            else:
                last_position = position

    print()
    your_row = next((row for row in ordered if str(row.get("ballot_hash") or "") == ballot_receipt_code), None)
    if your_row is None:
        print("✗ Your ballot receipt code was not found in the export.")
    else:
        print("→ Your ballot receipt code appears in the public ballots export.")
        if previous_ledger_hash.strip() and your_row.get("previous_chain_hash") != previous_ledger_hash.strip():
            fail(
                "your previous ledger hash does not match the export: "
                f"receipt={previous_ledger_hash} export={your_row.get('previous_chain_hash')}"
            )
        if not your_row.get("is_counted") or your_row.get("superseded_by"):
            fail("this ballot is not the one counted for you (it was superseded); check your latest receipt")
        wanted_ranking = [name.strip() for name in my_ranking.split(",") if name.strip()]
        if not wanted_ranking or my_weight is None:
            unchecked.append("my_ranking / my_weight not entered: the stored ranking and weight were not compared")
        else:
            if your_row.get("ranking") != wanted_ranking:
                fail(f"the stored ranking {your_row.get('ranking')} is not the ranking you entered {wanted_ranking}")
            if your_row.get("weight") != my_weight:
                fail(f"the stored weight {your_row.get('weight')} is not the weight you entered {my_weight}")

    print()
    if failures:
        print(f"✗ FAILED: {len(failures)} check(s) failed. Do not trust this export.")
        return EXIT_FAILED
    if your_row is None:
        return EXIT_RECEIPT_NOT_FOUND
    if unchecked:
        for message in unchecked:
            print(f"? Not checked: {message}")
        print("INCOMPLETE: nothing failed, but the result is not conclusive.")
        return EXIT_INCOMPLETE
    print("✓ Chain integrity verified: genesis → head is a single, complete path, anchored to the attested start and close")
    print(f"  Genesis hash: {genesis}")
    print(f"  Current ledger hash: {expected_head}")
    print("  Your ballot is the one counted for you, with the ranking and weight you entered.")
    return 0


def main() -> int:
    with open(ballots_file, encoding="utf-8") as f:
        export = json.load(f)
    if not isinstance(export, dict):
        raise SystemExit("public-ballots.json must contain a JSON object")

    try:
        with open(audit_file, encoding="utf-8") as f:
            audit_data = json.load(f)
    except FileNotFoundError:
        audit_data = None
    else:
        if not isinstance(audit_data, dict):
            raise SystemExit("public-audit.json must contain a JSON object")

    return verify_chain(
        export=export,
        audit_data=audit_data,
        election_id=election_id,
        ballot_receipt_code=ballot_receipt_code,
        previous_ledger_hash=previous_ledger_hash,
        current_ledger_hash=current_ledger_hash,
        my_ranking=my_ranking,
        my_weight=my_weight,
    )


if __name__ == "__main__":
    raise SystemExit(main())
