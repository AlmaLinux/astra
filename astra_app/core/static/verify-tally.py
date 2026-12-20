#!/usr/bin/env python3
"""
Recount an Astra election (Meek STV, algorithm 2.0) from the public files and compare it with the published tally.

Get this script from the repository (https://github.com/AlmaLinux/astra, astra_app/core/static/) at the
commit the site runs, not from the site whose election you are auditing.

Needs public-ballots.json and public-audit.json, both downloaded from the election, next to this script.
It does not contact any server and uses only the Python standard library (3.9 or later).

What it checks:
  - It recounts the counted ballots from scratch by the PR Foundation reference rule for Meek's method
    (https://prfound.org/resources/reference/reference-meek-rule/), in exact integer arithmetic (units of
    1e-9 of a vote), with Astra's documented deviations: exclusion-group caps (doom, guard, completion),
    vacancies when the caps leave fewer electable candidates than seats, an iteration limit per round, and the
    lot (lowest tiebreak_uuid is eliminated) for ties. It shares no code with Astra: it was written from the
    specification only.
  - Every published tally_round event (ordered by its round number) must equal the recounted record, field by
    field: quota, votes, retention factors, surplus, status, who reached the quota and who was elected, eliminated
    or doomed, the tie records and the flags. Numbers are compared as the 9-decimal strings that were published.
    The first mismatch of each record is printed with both values. The prose (audit_text, summary_text) is not
    compared.
  - The attested tally_completed event must agree on elected, eliminated, forced_excluded and quota.

What it does NOT check: the ballot chain and the Rekor attestations. Run verify-ballot-chain.py and
verify-audit-log.py on the same files too; this script trusts the manifest and the ballots in the files as
they are, so a recount of forged inputs would agree with a forged tally.

Exit code:
  0  everything checked passed
  1  a check failed (a published record or the tally_completed event differs from the recount)
  2  the inputs cannot be recounted: a file is missing or unreadable, the election is not a 2.0 election under
     this rule's name and version, its manifest or ballots are not valid input for the rule (overlapping
     exclusion groups, a group cap of 0 or above the seats, duplicate tiebreak_uuid values, ...), or a
     tally_round event has no round number. Groups, caps and weights are read exactly as Astra's tally reads
     them, so the script refuses what the tally refuses and counts what it counts. Astra refuses to start or
     count such an election, so a published one that has them is not one this rule can speak about; this is
     deliberately not exit code 1, which is reserved for "the recount disagrees with the published tally".
  4  nothing failed, but nothing could be compared (the election has no tally yet)

Droop export: set blt_output to a file name and the script also writes the counted ballots as a BLT file
that Droop (https://github.com/jklundell/droop, commit cf5829307f37c4c794786b66af45f09c15d68de3) can count
with `python3 Droop.py meek-prf dump <file>`. Limits: Droop has no exclusion groups, so its count equals this one
only if no record has forced_exclusions or elimination_protected; it refuses a profile whose total weight is
below the number of candidates, or with more seats than candidates; and it is not on PyPI (run it from a
clone). Counted ballots whose readable ranking is empty (and weight 0 ballots) are left out of the file.
"""

from __future__ import annotations

# ===== USER INPUT =====
# Downloads from the election page; keep them next to this script.
ballots_file = "public-ballots.json"
audit_file = "public-audit.json"
# Optional: a file name to write the counted ballots to as a Droop BLT file (see above). Empty: do not write.
blt_output = ""
# ===== END OF USER INPUT =====

import json  # noqa: E402

ALGORITHM_NAME = "Meek STV (PR Foundation reference rule, with exclusion groups)"
ALGORITHM_VERSION = "2.0"

SCALE = 10**9  # one vote, in units of 10^-9 of a vote
OMEGA = 10**3  # 0.000001 vote (PRF step A)
MAX_BALLOT_WEIGHT = 1_000_000
MAX_CANDIDATE_ID = 1_000_000

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_BAD_INPUT = 2
EXIT_NOTHING_COMPARED = 4

# Record fields whose list order carries no meaning (see compare below); everything else is order-sensitive.
_UNORDERED_LISTS = frozenset({"elimination_protected", "defeated_remaining", "eligible_candidates"})


def ceil_div(a: int, b: int) -> int:
    return -(-a // b)


def fmt(x: int) -> str:
    """9-decimal string of a value in units of 1e-9 (the published number format)."""
    sign = "-" if x < 0 else ""
    x = abs(x)
    return f"{sign}{x // SCALE}.{x % SCALE:09d}"


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def read_ranking(ranking: object, candidate_ids: set[int]) -> tuple[list[int], bool]:
    """Read a ballot's ranking up to, not including, its first invalid entry.

    Invalid: not an int id of a manifest candidate, or a repeat of an earlier entry. A ranking that is not a
    list counts as empty. Returns (readable ranking, whether the ballot was truncated or unreadable).
    """
    if not isinstance(ranking, list):
        return [], True
    seen: list[int] = []
    for entry in ranking:
        if not _is_int(entry) or entry not in candidate_ids or entry in seen:
            return seen, True
        seen.append(entry)
    return seen, False


def _candidate_ids(manifest: dict) -> list[int]:
    return [c["id"] for c in manifest["candidates"]]


def _tally_int(value: object, what: str) -> int:
    """Read a number as Astra's tally reads caps and weights, int(value or 0), so both accept the same files."""
    try:
        return int(value or 0)
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError(f"{what} is not a number: {value!r}") from exc


def ballot_weight(ballot: dict, index: int) -> int:
    weight = _tally_int(ballot.get("weight"), f"the weight of counted ballot {index}")
    if not 0 <= weight <= MAX_BALLOT_WEIGHT:
        raise ValueError(f"counted ballot {index} has weight {weight}, not from 0 to {MAX_BALLOT_WEIGHT}")
    return weight


def read_groups(manifest: dict) -> list[dict]:
    """The exclusion groups as Astra's tally reads them; ValueError for the ones it refuses.

    A cap must be from 1 to the number of seats. A member that is not a whole number from 0 to 1,000,000 is
    skipped. A member that is not a candidate is kept: it can never be elected, so it only matters for the
    overlap check. An id in two groups is refused.
    """
    seats = manifest["number_of_seats"]
    groups: list[dict] = []
    claimed: dict[int, str] = {}
    for group in manifest["exclusion_groups"]:
        if not isinstance(group, dict):
            raise ValueError(f"an exclusion group is not an object: {group!r}")
        public_id = str(group.get("public_id") or "")
        cap = _tally_int(group.get("max_elected"), f"the cap of exclusion group {public_id!r}")
        if not 1 <= cap <= seats:
            raise ValueError(f"exclusion group {public_id!r} has cap {cap}; a cap must be from 1 to the {seats} seat(s)")
        members: set[int] = set()
        for entry in group.get("candidate_ids") or []:
            try:
                cid = int(entry)
            except (ValueError, TypeError, OverflowError):
                continue
            if 0 <= cid <= MAX_CANDIDATE_ID:
                members.add(cid)
        for cid in sorted(members):
            if cid in claimed:
                raise ValueError(
                    f"candidate {cid} is in exclusion groups {claimed[cid]!r} and {public_id!r}: "
                    "overlapping groups are not supported"
                )
            claimed[cid] = public_id
        groups.append({"public_id": public_id, "cap": cap, "members": frozenset(members)})
    return groups


def _validate_manifest(manifest: dict) -> None:
    seats = manifest["number_of_seats"]
    if not _is_int(seats) or seats < 1:
        raise ValueError(f"number_of_seats must be a positive integer, not {seats!r}")
    ids = _candidate_ids(manifest)
    if not all(_is_int(i) for i in ids) or len(set(ids)) != len(ids):
        raise ValueError("candidate ids must be unique integers")
    uuids = [c["tiebreak_uuid"] for c in manifest["candidates"]]
    if not all(isinstance(u, str) and u for u in uuids) or len(set(uuids)) != len(uuids):
        raise ValueError("tiebreak_uuid values must be present and unique (the lot needs a strict order)")
    max_iterations = manifest["tally_rule"]["max_iterations"]
    if not _is_int(max_iterations) or not 1 <= max_iterations <= 1000:
        raise ValueError(f"max_iterations must be an integer from 1 to 1000, not {max_iterations!r}")


def count(manifest: dict, ballots: list[dict]) -> dict:
    """Count the election.

    manifest: the config_manifest (number_of_seats, candidates with id and tiebreak_uuid, exclusion_groups
    with public_id, max_elected and candidate_ids, tally_rule with max_iterations).
    ballots: the counted ballots of public-ballots.json, in file order (ranking_candidate_ids, weight).

    Returns {"rounds": [record, ...], "result": {...}} with the records of the published format (without
    audit_text and summary_text) and the result fields quota, elected, eliminated, forced_excluded,
    truncated_ballots. Raises ValueError when the manifest or a ballot is not valid input for the rule
    (overlapping groups, a cap of 0, duplicate tiebreak_uuid, a weight outside 0-1,000,000, ...), or when an
    elected candidate has no votes (the rule would divide by zero).
    """
    _validate_manifest(manifest)
    seats: int = manifest["number_of_seats"]
    max_iterations: int = manifest["tally_rule"]["max_iterations"]
    name_of = {c["id"]: c.get("freeipa_username", "") for c in manifest["candidates"]}
    uuid_of = {c["id"]: c["tiebreak_uuid"] for c in manifest["candidates"]}
    ids = sorted(name_of)
    id_set = set(ids)

    # Identical rankings are merged: a weight-m ballot counts exactly as m weight-1 ballots.
    merged: dict[tuple[int, ...], int] = {}
    truncated_ballots: list[int] = []
    total_weight = 0
    for index, ballot in enumerate(ballots):
        weight = ballot_weight(ballot, index)
        ranking, truncated = read_ranking(ballot["ranking_candidate_ids"], id_set)
        if truncated:
            truncated_ballots.append(index)
        total_weight += weight
        if ranking and weight:
            merged[tuple(ranking)] = merged.get(tuple(ranking), 0) + weight
    profile = list(merged.items())

    lot = sorted(ids, key=lambda c: uuid_of[c])  # index 0 = lowest UUID = eliminated first
    lot_rank = {c: i for i, c in enumerate(lot)}
    groups = read_groups(manifest)
    group_of: dict[int, dict] = {c: g for g in groups for c in g["members"]}

    hopeful: set[int] = set(ids)
    elected: list[int] = []
    defeated: list[int] = []
    doomed: list[int] = []
    kf: dict[int, int] = {c: SCALE for c in ids}
    records: list[dict] = []

    def room(g: dict) -> int:
        return g["cap"] - sum(1 for c in elected if group_of.get(c) is g)

    def fillable(hs: set[int]) -> int:
        n = sum(1 for c in hs if c not in group_of)
        n += sum(min(room(g), sum(1 for c in hs if group_of.get(c) is g)) for g in groups)
        return min(seats - len(elected), n)

    def complete() -> bool:  # B.1 with G4
        return len(elected) >= seats or len(hopeful) <= fillable(hopeful)

    def distribute() -> dict[int, int]:  # B.2.a
        v = {c: 0 for c in hopeful | set(elected)}
        for ranking, m in profile:
            w = SCALE
            for c in ranking:
                if kf[c] == 0:
                    continue
                keep = ceil_div(w * kf[c], SCALE)
                v[c] += keep * m
                w -= keep
                if w <= 0:
                    break
        return v

    def new_record(*, stage: int, stage_iteration: int, quota: int, v: dict[int, int], kf_used: dict[int, int], s: int, status: str) -> dict:
        total = sum(v.values())
        return {
            "iteration": len(records) + 1,
            "stage": stage,
            "stage_iteration": stage_iteration,
            "quota": fmt(quota),
            "votes_total": fmt(total),
            # Not below 0, as published: a keep factor above 1 would hand out more than a ballot holds.
            "non_transferable": fmt(max(total_weight * SCALE - total, 0)),
            "retention_factors": {str(c): fmt(kf_used[c]) for c in ids},
            "retained_totals": {str(c): fmt(v.get(c, 0)) for c in ids},
            "total_surplus": fmt(s),
            "status": status,
            "quota_reached": [],
            "elected": [],
            "winners_over_seats": [],
            "forced_exclusions": [],
            "eliminated": None,
            "elimination_protected": [],
            "tie_breaks": [],
            "narrow_decisions": [],
            "elected_to_fill_remaining_seats": [],
            "defeated_remaining": [],
            "iteration_limit_reached": status == "iteration_limit",
            "seats": seats,
            "elected_total": 0,
            "eligible_candidates": [],
            "count_complete": False,
        }

    def doom_after(c: int, record: dict) -> None:  # G1
        g = group_of.get(c)
        if g is not None and room(g) == 0:
            for h in sorted(hopeful & g["members"]):
                hopeful.remove(h)
                kf[h] = 0
                doomed.append(h)
                record["forced_exclusions"].append(
                    {"candidate_id": h, "group_public_id": g["public_id"], "triggered_by": c}
                )

    stage = 0
    last_v: dict[int, int] = {}
    while not complete():
        stage += 1
        last_s: int | None = None
        k = 0
        while True:
            k += 1
            kf_used = dict(kf)
            v = distribute()
            q = sum(v.values()) // (seats + 1) + 1  # B.2.b
            winners = sorted((c for c in hopeful if v[c] >= q), key=lambda c: (-v[c], -lot_rank[c]))  # B.2.c, G2
            record = new_record(stage=stage, stage_iteration=k, quota=q, v=v, kf_used=kf_used, s=0, status="iterate")
            record["quota_reached"] = list(winners)
            elected_now: list[int] = []
            for c in winners:
                if c not in hopeful:
                    continue  # doomed by an earlier election in this pass
                if len(elected) >= seats:
                    break
                hopeful.remove(c)
                elected.append(c)
                elected_now.append(c)
                doom_after(c, record)
            record["winners_over_seats"] = [c for c in winners if c in hopeful and c not in elected_now]
            s =max(sum(v[c] - q for c in elected), 0)  # B.2.d
            if elected_now:  # B.2.e
                status = "elected"
            elif s < OMEGA:
                status = "omega"
            elif last_s is not None and s >= last_s:
                status = "stable"
            elif k == max_iterations:
                status = "iteration_limit"
            else:
                status = "iterate"
            record["status"] = status
            record["total_surplus"] = fmt(s)
            record["iteration_limit_reached"] = status == "iteration_limit"
            record["elected"] = list(elected_now)
            record["tie_breaks"].extend(_election_order_ties(winners, elected_now, v, uuid_of, lot_rank, record))
            for c in elected_now:
                if v[c] - q < OMEGA:
                    record["narrow_decisions"].append({"kind": "election", "candidate_id": c, "margin": fmt(v[c] - q)})
            records.append(record)
            last_v = v
            if status != "iterate":
                break
            last_s = s  # B.2.f
            for c in elected:
                if v[c] == 0:
                    raise ValueError(f"elected candidate {c} has no votes: the rule would divide by zero")
                kf[c] = ceil_div(ceil_div(kf[c] * q, SCALE) * SCALE, v[c])
        if status == "elected":
            continue
        # B.3 with G3, T1, T2
        base = fillable(hopeful)
        pool = [c for c in hopeful if fillable(hopeful - {c}) >= base]
        if not pool:
            raise RuntimeError("every hopeful candidate is guarded: the guard invariant of the rule was violated")
        low = min(v[c] for c in pool)
        tied = [c for c in pool if v[c] <= low + s]
        loser = min(tied, key=lambda c: lot_rank[c])
        hopeful.remove(loser)
        kf[loser] = 0
        defeated.append(loser)
        record["eliminated"] = loser
        record["elimination_protected"] = sorted(c for c in hopeful if c not in pool and v[c] <= low + s)
        if status == "iteration_limit":
            record["narrow_decisions"].append(
                {"kind": "defeat_at_iteration_limit", "candidate_id": loser, "surplus": fmt(s)}
            )
        if len(tied) > 1:
            record["tie_breaks"].append(
                {
                    "type": "elimination",
                    "candidate_ids": sorted(tied),
                    "votes": {str(c): fmt(v[c]) for c in sorted(tied)},
                    "lowest_vote": fmt(low),
                    "surplus": fmt(s),
                    "window": fmt(low + s),
                    "lot": {str(c): uuid_of[c] for c in sorted(tied)},
                    "selected": loser,
                }
            )
        outside = [c for c in pool if v[c] > low + s]
        if outside:
            nxt = min(outside, key=lambda c: (v[c], lot_rank[c]))
            if v[nxt] - v[loser] < OMEGA:
                record["narrow_decisions"].append(
                    {"kind": "defeat", "candidate_id": loser, "next_candidate_id": nxt, "margin": fmt(v[nxt] - v[loser])}
                )

    if not records:
        # Informational record: the count was complete before any iteration.
        v = distribute()
        q = sum(v.values()) // (seats + 1) + 1
        record = new_record(stage=0, stage_iteration=1, quota=q, v=v, kf_used=kf, s=0, status="complete")
        records.append(record)
        last_v = v
    last = records[-1]

    # Step C.1 / C.2
    if len(elected) < seats:
        fill = sorted(hopeful, key=lambda c: (-last_v.get(c, 0), -lot_rank[c]))
        elected.extend(fill)
        last["elected"].extend(fill)
        last["elected_to_fill_remaining_seats"] = list(fill)
    else:
        last["defeated_remaining"] = sorted(hopeful)
    hopeful.clear()

    last["count_complete"] = True
    last["elected_total"] = len(elected)
    _fill_running_fields(records, seats, ids, name_of, manifest)

    return {
        "rounds": records,
        "result": {
            "quota": last["quota"],
            "elected": elected,
            "eliminated": defeated,
            "forced_excluded": doomed,
            "truncated_ballots": truncated_ballots,
        },
    }


def _fill_running_fields(records: list[dict], seats: int, ids: list[int], name_of: dict[int, str], manifest: dict) -> None:
    """elected_total and eligible_candidates (hopefuls after the record's events, name-sorted) per record."""
    gone: set[int] = set()
    elected_total = 0
    for record in records:
        elected_total += len(record["elected"])
        gone.update(record["elected"])
        gone.update(f["candidate_id"] for f in record["forced_exclusions"])
        if record["eliminated"] is not None:
            gone.add(record["eliminated"])
        gone.update(record["defeated_remaining"])
        record["elected_total"] = elected_total
        record["eligible_candidates"] = sorted((c for c in ids if c not in gone), key=lambda c: (name_of[c], c))


def _election_order_ties(
    winners: list[int],
    elected_now: list[int],
    v: dict[int, int],
    uuid_of: dict[int, str],
    lot_rank: dict[int, int],
    record: dict,
) -> list[dict]:
    """T3 records: sets of exactly-equal-vote winners of one iteration that were not all elected."""
    ties = []
    by_vote: dict[int, list[int]] = {}
    for c in winners:
        by_vote.setdefault(v[c], []).append(c)
    doomed_here = {f["candidate_id"] for f in record["forced_exclusions"]}
    for same in by_vote.values():
        if len(same) < 2 or all(c in elected_now for c in same):
            continue
        ties.append(
            {
                "type": "election_order",
                "candidate_ids": sorted(same),
                "votes": {str(c): fmt(v[c]) for c in sorted(same)},
                "lot": {str(c): uuid_of[c] for c in sorted(same)},
                "ordered": list(same),
                "reason": "exclusion_group" if any(c in doomed_here for c in same) else "seats",
            }
        )
    return ties


def write_blt(manifest: dict, ballots: list[dict], path: str) -> int:
    """Write the counted ballots as a Droop BLT file; return how many counted ballots were omitted.

    Omitted: counted ballots whose readable ranking is empty (and, silently, ballots of weight 0).
    """
    candidates = manifest["candidates"]
    index_of = {c["id"]: i for i, c in enumerate(candidates, start=1)}
    ids = set(index_of)
    lines = [f"{len(candidates)} {manifest['number_of_seats']}"]
    by_lot = sorted(candidates, key=lambda c: c["tiebreak_uuid"])
    lines.append("[tie " + " ".join(str(index_of[c["id"]]) for c in by_lot) + "]")
    omitted = 0
    for index, ballot in enumerate(ballots):
        ranking, _ = read_ranking(ballot["ranking_candidate_ids"], ids)
        weight = ballot_weight(ballot, index)
        if not ranking:
            omitted += 1
        elif weight > 0:
            lines.append(f"{weight} " + " ".join(str(index_of[c]) for c in ranking) + " 0")
    lines.append("0")
    lines.extend('"' + str(c.get("freeipa_username", c["id"])).replace('"', "'") + '"' for c in candidates)
    lines.append(f'"Astra election {manifest.get("election_id", "")}"')
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return omitted


def _normalise(key: str, value: object) -> object:
    if key in _UNORDERED_LISTS and isinstance(value, list):
        return sorted(value, key=str)
    if key == "forced_exclusions" and isinstance(value, list):
        # Only who was doomed, and in which order, is compared; the entry's other fields are descriptive.
        return [e.get("candidate_id") if isinstance(e, dict) else e for e in value]
    return value


def compare_record(expected: dict, published: object) -> list[str]:
    """Mismatches between a recounted record and a published payload (every key of the recount must match)."""
    if not isinstance(published, dict):
        return [f"payload is not an object: {published!r}"]
    problems = []
    for key, want in expected.items():
        if key not in published:
            problems.append(f"{key}: missing (recount: {want!r})")
            continue
        got = published[key]
        if _normalise(key, want) != _normalise(key, got):
            problems.append(f"{key}: published {got!r}, recount {want!r}")
    return problems


def _events(audit: dict, event_type: str) -> list[object]:
    return [e.get("payload") for e in audit.get("audit_log", []) if isinstance(e, dict) and e.get("event_type") == event_type]


def _round_number(payload: object) -> int:
    if isinstance(payload, dict):
        for key in ("round", "iteration"):
            if _is_int(payload.get(key)):
                return payload[key]
    raise ValueError(f"a tally_round event has neither a round nor an iteration number: {payload!r}")


def check_published(counted: dict, audit: dict) -> tuple[list[str], int]:
    """Compare the recount with the audit log. Returns (printed failure lines, number of events compared).

    Raises ValueError when a tally_round event cannot be put in order.
    """
    failures: list[str] = []
    compared = 0
    published_rounds = sorted(_events(audit, "tally_round"), key=_round_number)
    completed = _events(audit, "tally_completed")
    rounds = counted["rounds"]
    # A tallied log carries every record, so a tally_completed event on its own is not a checked count.
    if (published_rounds or completed) and len(published_rounds) != len(rounds):
        failures.append(f"the log has {len(published_rounds)} tally_round events, the recount has {len(rounds)} records")
    for expected, payload in zip(rounds, published_rounds):  # noqa: B905 (strict= needs Python 3.10; lengths are compared above)
        compared += 1
        problems = compare_record(expected, payload)
        if problems:
            failures.append(f"tally_round {expected['iteration']}: {problems[0]}")
    if len(completed) > 1:
        failures.append(f"the log has {len(completed)} tally_completed events")
    for payload in completed[:1]:
        compared += 1
        if not isinstance(payload, dict):
            failures.append(f"tally_completed: payload is not an object: {payload!r}")
            continue
        result = counted["result"]
        for key in ("elected", "eliminated", "forced_excluded", "quota"):
            if key not in payload:
                failures.append(f"tally_completed: {key} missing (recount: {result[key]!r})")
            elif payload[key] != result[key]:
                failures.append(f"tally_completed: {key} published {payload[key]!r}, recount {result[key]!r}")
                break
    return failures, compared


def _load(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as exc:
        raise ValueError(f"cannot read {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return data


def main() -> int:
    try:
        export = _load(ballots_file)
        audit = _load(audit_file)
        manifest = audit.get("election", {}).get("config_manifest")
        if not isinstance(manifest, dict):
            raise ValueError("public-audit.json has no election.config_manifest: not a chain version 2 election")
        rule = manifest.get("tally_rule", {})
        if rule.get("algorithm") != ALGORITHM_NAME or rule.get("algorithm_version") != ALGORITHM_VERSION:
            raise ValueError(
                f"the manifest's tally rule is {rule.get('algorithm')!r} {rule.get('algorithm_version')!r}, "
                f"not {ALGORITHM_NAME!r} {ALGORITHM_VERSION!r}"
            )
        manifest.setdefault("election_id", audit["election"].get("id"))
        ballots = [b for b in export["ballots"] if b.get("is_counted")]
        if blt_output:
            omitted = write_blt(manifest, ballots, blt_output)
            print(f"Wrote {blt_output}; {omitted} counted ballot(s) with an empty readable ranking were left out.")
            print("Droop has no exclusion groups, refuses a total weight below the number of candidates or more")
            print("seats than candidates, and is not on PyPI (see the script's docstring).")
        counted = count(manifest, ballots)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        # AttributeError: a row or section of the file is not the object the export format promises.
        print(f"Cannot recount: {exc}")
        return EXIT_BAD_INPUT
    except RuntimeError as exc:
        print(f"FAILED: {exc}")
        return EXIT_FAILED

    print(f"Recounted {len(ballots)} counted ballots: {len(counted['rounds'])} records.")
    print(f"  elected: {counted['result']['elected']}  eliminated: {counted['result']['eliminated']}")
    print(f"  forced_excluded: {counted['result']['forced_excluded']}  quota: {counted['result']['quota']}")
    if counted["result"]["truncated_ballots"]:
        print(f"  ballots read up to their first invalid entry: {counted['result']['truncated_ballots']}")
    try:
        failures, compared = check_published(counted, audit)
    except ValueError as exc:
        print(f"Cannot compare with the published tally: {exc}")
        return EXIT_BAD_INPUT
    for line in failures:
        print(f"  x {line}")
    if failures:
        print(f"FAILED: {len(failures)} check(s) failed.")
        return EXIT_FAILED
    if not compared:
        print("Nothing to compare: the audit log has no tally_round or tally_completed events (not tallied yet?).")
        return EXIT_NOTHING_COMPARED
    print(f"VALID: the recount equals the {compared} published tally event(s).")
    print("Run verify-ballot-chain.py and verify-audit-log.py too: this script does not check chains or signatures.")
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
