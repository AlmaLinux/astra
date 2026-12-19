#!/usr/bin/env python3
"""
Verify the public ballot chain and your own ballot (local check).

Get this script from the repository (https://github.com/AlmaLinux/astra, astra_app/core/static/) at the
commit the site runs, not from the site whose election you are auditing.

Needs public-ballots.json and public-audit.json, both downloaded from the election, next to this script.
It does not contact any server.

What it checks:
  - The ballots form one unbroken SHA-256 chain from the election's genesis hash to the published head.
    From chain version 2 on, every chain hash also commits to the ballot's ranking (candidate ids), its weight
    and the receipt it replaces (`supersedes`), so none of them can be changed without breaking the chain; the
    ranking names in the export must be the manifest names of those ids. No ballot receipt appears twice.
  - Version 2 only: the counted ballots are derived from the chain. A receipt is replaced at most once, by a
    later row, and each row's superseded_by and is_counted must be what those `supersedes` fields imply.
    (That the replacing row is the same voter's cannot be checked here, the credentials are not public; the
    server's database refuses to record it otherwise.)
  - The genesis hash is the one the attested election_started event commits to. For elections started with the
    config manifest (chain version 2) it is derived from the manifest digest, and the manifest in the audit
    file must hash to the digest in that event. Older elections use the original genesis rule.
  - Version 2 only: the election summary (seats, quorum, exclusion groups) is the manifest's, the ranked
    candidates are the manifest's, and the chain holds no more counted ballots, nor more counted weight,
    than the manifest says were issued.
  - Version 2 only: the winners in the attested tally_completed event are candidates of the manifest, each
    once, and no more than its seats. (The count itself is not rerun here.)
  - The chain head equals the head in the attested election_closed event, and every attested
    chain_head_checkpoint head is a point on the chain, in order (so attested checkpoints with an empty chain
    fail). Rewriting a stored ballot and recomputing the hashes after it changes the head, so it shows up here.
  - Both files belong to the same election and the same chain.
  - Your own row: your receipt code is in the file, it is the one counted for you, its previous ledger hash
    is your receipt's, and its ranking and weight are the ones you enter below.

Auditor mode: leave ballot_receipt_code as it is (or empty) and everything above is still checked; the
output then lists the checks on your own row that were skipped.

It trusts the attestations in public-audit.json only as far as verify-audit-log.py has checked them against
Rekor; run that script too. Algorithm: SHA-256 chaining (astra_app/core/election_chain.py next_chain_hash).

Exit code: 0 everything checked passed, 1 a check failed, 3 your receipt is not in the export,
4 nothing failed but something could not be checked (no audit file, or your ranking was not entered).
Whatever was not checked is printed before the script exits, whatever the exit code.
"""

from __future__ import annotations

# ===== YOUR BALLOT DETAILS =====
# Copy/paste these values from your vote receipt email and the election's pages.

# Find this on the ballot verification page for the election, or on the election page URL/export.
election_id = 1
# Ballot receipt code: find this in the vote receipt email or on the ballot verification page.
ballot_receipt_code = "your-ballot-receipt-code"
# Previous ledger hash: find this in the vote receipt email. Optional.
previous_ledger_hash = ""
# Current ledger hash from your vote receipt (your own row's chain hash). Optional: with it, the check of
# your row also covers its ranking, weight and the receipt it replaces, in elections of chain version 2.
my_current_ledger_hash = ""
# Final chain head: shown in the "Election closed" entry of the election's audit log page. Optional.
final_chain_head = ""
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

CHAIN_VERSION_CONFIG_ANCHOR = 2
# The value shipped in the user input block above: still there means no receipt was entered.
RECEIPT_PLACEHOLDER = "your-ballot-receipt-code"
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


def compute_content_digest(*, ranking_ids: list[int], weight: int, supersedes: str) -> str:
    """Digest of what a ballot counts as (core.election_chain.ballot_content_sha256)."""
    canonical = json.dumps(
        {"ranking": ranking_ids, "supersedes": supersedes, "weight": weight}, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def compute_chain_hash(*, previous_chain_hash: str, ballot_hash: str, content_digest: str | None = None) -> str:
    """Next chain hash (must match core.election_chain.next_chain_hash).

    Version 1 chains the receipt hash only; version 2 also chains the ranking/weight/supersedes digest.
    """
    suffix = "" if content_digest is None else f":{content_digest}"
    return hashlib.sha256(f"{previous_chain_hash}:{ballot_hash}{suffix}".encode()).hexdigest()


def _row_content_digest(row: dict[str, object]) -> str:
    """The version 2 digest of a row's own ranking ids, weight and replaced receipt."""
    ids, weight, supersedes = row.get("ranking_candidate_ids"), row.get("weight"), row.get("supersedes")
    if not isinstance(ids, list) or not all(type(i) is int for i in ids) or type(weight) is not int:
        raise ValueError("a ballot row has no integer ranking_candidate_ids and weight")
    if not isinstance(supersedes, str):
        raise ValueError("a ballot row has no supersedes (the receipt it replaces, or an empty string)")
    return compute_content_digest(ranking_ids=ids, weight=weight, supersedes=supersedes)


def reconstruct_chain_order(
    *, ballots: list[dict[str, object]], genesis_hash: str, chain_version: object = 1
) -> list[dict[str, object]]:
    """Return ballots in chain order without relying on export ordering.

    Raises ValueError if the export is inconsistent (forks, cycles, disconnected sets, duplicate
    receipts, or per-row chain hash mismatches). From chain version 2 the hash covers each row's
    ranking ids, weight and the receipt it replaces.
    """

    by_previous: dict[str, dict[str, object]] = {}
    seen_ballot_hashes: set[str] = set()
    for row in ballots:
        previous = str(row.get("previous_chain_hash") or "").strip()
        if not previous:
            raise ValueError("ballot row missing previous_chain_hash")
        if previous in by_previous:
            raise ValueError(f"fork detected: multiple ballots claim previous_chain_hash={previous}")
        by_previous[previous] = row
        receipt = str(row.get("ballot_hash") or "").strip()
        if receipt in seen_ballot_hashes:
            raise ValueError(f"duplicate ballot_hash (receipt appears twice): {receipt}")
        seen_ballot_hashes.add(receipt)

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

        computed = compute_chain_hash(
            previous_chain_hash=current,
            ballot_hash=ballot_hash,
            content_digest=_row_content_digest(row) if chain_version == CHAIN_VERSION_CONFIG_ANCHOR else None,
        )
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
) -> dict[str, object] | None:
    """Check that the audit file and the export describe the same chain root. Returns the attested manifest
    (None for elections without one, or when it cannot be trusted at all)."""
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
        return None
    payload = started[0]
    attested_genesis = payload.get("genesis_chain_hash")
    if attested_genesis != export.get("genesis_hash"):
        fail("the genesis hash in the export is not the one in the attested election_started event")

    manifest = payload.get("config_manifest")
    if manifest is None:
        # The attested start carries no manifest: the original genesis rule, which the export must not dress up.
        if export.get("chain_version") != 1 or attested_genesis != compute_genesis_hash(election_id):
            fail("election_started has no manifest, but the chain is not the original election genesis")
    else:
        if not isinstance(manifest, dict):
            fail("election_started config_manifest is not an object")
            return None
        digest = manifest_sha256(manifest)
        if digest != payload.get("config_manifest_sha256"):
            fail("the manifest in election_started does not match its digest")
        if manifest.get("election_id") != election_id:
            fail("the manifest belongs to another election")
        if summary.get("config_manifest") != manifest:
            fail("the manifest in the election summary differs from the attested one")
        # The summary is what readers see; each field must be the attested one, not merely a copy of a manifest.
        for key in ("number_of_seats", "quorum", "exclusion_groups"):
            if summary.get(key) != manifest.get(key):
                fail(
                    f"the election summary's {key} ({summary.get(key)!r}) differs from the attested "
                    f"manifest's ({manifest.get(key)!r})"
                )
        if attested_genesis != compute_anchor_genesis_hash(election_id=election_id, manifest_digest=digest):
            fail("the genesis hash is not derived from the attested manifest")
        if export.get("chain_version") != 2 or export.get("chain_root_kind") != "config_anchor_v2":
            fail("the attested start carries a manifest, but the export claims an older chain version")
        for key in ("credential_count", "eligible_weight_total"):
            if type(manifest.get(key)) is not int:
                fail(f"the attested manifest has no integer {key}")

    closed = _audit_event_payloads(audit_data, "election_closed")
    if len(closed) != 1:
        fail(f"the audit file has {len(closed)} election_closed events, expected 1")
    elif closed[0].get("chain_head") != export.get("chain_head"):
        fail(
            "the chain head is not the one in the attested election_closed event "
            f"(attested={closed[0].get('chain_head')} export={export.get('chain_head')})"
        )
    return manifest


def _check_rows_against_manifest(
    *, ordered: list[dict[str, object]], manifest: dict[str, object], fail: Callable[[str], None]
) -> None:
    """Version 2 rows against the attested manifest: ranked candidates, names, and how much the chain may hold."""
    candidates = manifest.get("candidates")
    name_by_id = {
        c.get("id"): c.get("freeipa_username") for c in (candidates if isinstance(candidates, list) else []) if isinstance(c, dict)
    }
    position_by_receipt = {row.get("ballot_hash"): position for position, row in enumerate(ordered, start=1)}
    # Who replaced each receipt, derived from the chained `supersedes` fields alone. The credential
    # behind a receipt is not public, so "the same voter" can only be checked by the server's insert
    # trigger; here a receipt may be replaced once, by a later row.
    replacer_by_receipt: dict[object, object] = {}
    for position, row in enumerate(ordered, start=1):
        replaced = row.get("supersedes")
        if not replaced:
            continue
        if replaced not in position_by_receipt:
            fail(f"ballot {position} replaces a receipt that is not in the export")
        elif position_by_receipt[replaced] >= position:
            fail(f"ballot {position} replaces a ballot that is not earlier in the chain")
        elif replaced in replacer_by_receipt:
            fail(f"ballot {position} replaces a receipt that was already replaced: a receipt is superseded at most once")
        else:
            replacer_by_receipt[replaced] = row.get("ballot_hash")
    counted = 0
    counted_weight = 0
    for position, row in enumerate(ordered, start=1):
        ids = row.get("ranking_candidate_ids")
        ids = ids if isinstance(ids, list) else []
        unknown = [i for i in ids if i not in name_by_id]
        if unknown:
            fail(f"ballot {position} ranks candidate ids that are not in the attested manifest: {unknown}")
        elif row.get("ranking") != [name_by_id[i] for i in ids]:
            fail(f"ballot {position}: the ranking names are not the manifest names of its candidate ids")

        # The counted set is the one the chain implies, whatever the export's own flags say.
        replacer = replacer_by_receipt.get(row.get("ballot_hash"))
        if row.get("superseded_by") != replacer:
            fail(f"ballot {position}: superseded_by is {row.get('superseded_by')!r}, but the chain says {replacer!r}")
        if row.get("is_counted") != (replacer is None):
            fail(f"ballot {position}: is_counted contradicts the supersession the chain implies")
        if replacer is None:
            counted += 1
            counted_weight += row["weight"] if type(row.get("weight")) is int else 0

    # A missing or non-integer limit was already reported with the manifest.
    credential_count, weight_total = manifest.get("credential_count"), manifest.get("eligible_weight_total")
    if type(credential_count) is int and counted > credential_count:
        fail(f"the chain counts {counted} ballots, but the manifest says only {credential_count} credentials were issued")
    if type(weight_total) is int and counted_weight > weight_total:
        fail(f"the counted ballots weigh {counted_weight}, but the manifest says the credentials carry only {weight_total}")


def _check_winners(*, audit_data: dict[str, object], manifest: dict[str, object], fail: Callable[[str], None]) -> None:
    """The winners the attested tally_completed names are manifest candidates, each once, and no more than the seats.

    This does not rerun the count; it rules out a result that names someone who was never on the slate
    or fills more seats than the election had.
    """
    candidates = manifest.get("candidates")
    candidate_ids = {c.get("id") for c in (candidates if isinstance(candidates, list) else []) if isinstance(c, dict)}
    seats = manifest.get("number_of_seats")
    for payload in _audit_event_payloads(audit_data, "tally_completed"):
        elected = payload.get("elected")
        if not isinstance(elected, list):
            fail("tally_completed has no list of winners")
            continue
        outsiders = [winner for winner in elected if type(winner) is not int or winner not in candidate_ids]
        if outsiders:
            fail(f"tally_completed names winners that are not candidates in the attested manifest: {outsiders}")
        valid = [winner for winner in elected if winner not in outsiders]
        if len(set(valid)) != len(valid):
            fail("tally_completed names the same winner twice")
        if type(seats) is int and len(elected) > seats:
            fail(f"tally_completed names {len(elected)} winners, but the manifest has only {seats} seats")


def verify_chain(
    *,
    export: dict[str, object],
    audit_data: dict[str, object] | None,
    election_id: int,
    ballot_receipt_code: str,
    previous_ledger_hash: str,
    my_current_ledger_hash: str,
    final_chain_head: str,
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
    receipt = ballot_receipt_code.strip()
    auditor_mode = receipt in ("", RECEIPT_PLACEHOLDER)
    print(f"Ballot receipt code: {'(none: auditor mode)' if auditor_mode else receipt}")

    if export.get("election_id") != election_id:
        fail(f"the export is for election {export.get('election_id')!r}, not {election_id}")
    genesis = str(export.get("genesis_hash") or "")
    expected_head = str(export.get("chain_head") or "")
    if not genesis or not expected_head:
        fail("the export has no genesis_hash or chain_head")
    if export.get("chain_version") == 1 and genesis != compute_genesis_hash(election_id):
        fail("the genesis hash is not the original election genesis for a version 1 chain")
    if final_chain_head.strip() and final_chain_head.strip() != expected_head:
        fail(f"final chain head mismatch: audit log page={final_chain_head} export={expected_head}")

    manifest: dict[str, object] | None = None
    if audit_data is None:
        unchecked.append(
            "no public-audit.json: the chain is not tied to the attested election_started and election_closed events"
        )
    else:
        manifest = _check_anchor(export=export, audit_data=audit_data, election_id=election_id, fail=fail)
        if manifest is not None:
            _check_winners(audit_data=audit_data, manifest=manifest, fail=fail)

    ballots = export.get("ballots")
    ordered: list[dict[str, object]] = []
    if not isinstance(ballots, list) or not all(isinstance(row, dict) for row in ballots):
        fail("ballots must be a list of objects")
    else:
        try:
            ordered = reconstruct_chain_order(
                ballots=ballots, genesis_hash=genesis, chain_version=export.get("chain_version")
            )
        except ValueError as exc:
            fail(str(exc))
        else:
            head = str(ordered[-1]["chain_hash"]) if ordered else genesis
            print(f"Total ballots:       {len(ordered)}")
            if head != expected_head:
                fail(f"chain head mismatch: computed={head} expected={expected_head}")
            if manifest is not None:
                _check_rows_against_manifest(ordered=ordered, manifest=manifest, fail=fail)

        if audit_data is not None:
            checkpoints = _audit_event_payloads(audit_data, "chain_head_checkpoint")
            if checkpoints and not ballots:
                fail("attested chain head checkpoints exist, but the export holds no ballots")
            position_by_chain_hash = {str(row["chain_hash"]): index for index, row in enumerate(ordered)}
            last_position = -1
            for checkpoint in checkpoints if ordered else []:
                position = position_by_chain_hash.get(str(checkpoint.get("chain_head")))
                if position is None:
                    fail(f"an attested chain head checkpoint is not on the chain: {checkpoint.get('chain_head')}")
                elif position < last_position:
                    fail("attested chain head checkpoints are out of order")
                else:
                    last_position = position

    print()
    your_row = None if auditor_mode else next((row for row in ordered if str(row.get("ballot_hash") or "") == receipt), None)
    if auditor_mode:
        print("→ Auditor mode: no ballot receipt entered, so your own row was not looked up.")
    elif your_row is None:
        print("✗ Your ballot receipt code was not found in the export.")
    else:
        print("→ Your ballot receipt code appears in the public ballots export.")
        if previous_ledger_hash.strip() and your_row.get("previous_chain_hash") != previous_ledger_hash.strip():
            fail(
                "your previous ledger hash does not match the export: "
                f"receipt={previous_ledger_hash} export={your_row.get('previous_chain_hash')}"
            )
        if my_current_ledger_hash.strip():
            if your_row.get("chain_hash") != my_current_ledger_hash.strip():
                fail(
                    "your current ledger hash does not match the export: "
                    f"receipt={my_current_ledger_hash} export={your_row.get('chain_hash')}"
                )
        else:
            unchecked.append("my_current_ledger_hash not entered: your row's chain hash was not compared with your receipt")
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
    # Printed whatever the exit code: a receipt that is not found must not hide a missing audit file.
    for message in unchecked:
        print(f"? Not checked: {message}")
    if auditor_mode:
        print(
            "? Not checked (auditor mode): that a given voter's receipt is in the export, its previous ledger hash, "
            "and that its ranking and weight are the ones the voter entered; no receipt was entered."
        )
    if failures:
        print(f"✗ FAILED: {len(failures)} check(s) failed. Do not trust this export.")
        return EXIT_FAILED
    if not auditor_mode and your_row is None:
        return EXIT_RECEIPT_NOT_FOUND
    if unchecked:
        print("INCOMPLETE: nothing failed, but the result is not conclusive.")
        return EXIT_INCOMPLETE
    print("✓ Chain integrity verified: genesis → head is a single, complete path, anchored to the attested start and close")
    print(f"  Genesis hash: {genesis}")
    print(f"  Final chain head: {expected_head}")
    if not auditor_mode:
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
        my_current_ledger_hash=my_current_ledger_hash,
        final_chain_head=final_chain_head,
        my_ranking=my_ranking,
        my_weight=my_weight,
    )


if __name__ == "__main__":
    raise SystemExit(main())
