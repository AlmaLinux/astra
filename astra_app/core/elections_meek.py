"""Meek STV, algorithm version 2.0: the PR Foundation Reference Meek Rule, with exclusion groups.

The rule text is at https://prfound.org/resources/reference/reference-meek-rule/ and is quoted, with the
three deviations (exclusion groups, vacancies, an iteration safety net) and the tie procedure, in
docs/runbooks/meek-stv-elections.md section 7. All arithmetic is in integers: units of 10^-9 of a vote.
"""

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

# Deviation 3 from the PRF rule: if this iteration of a round would still continue, the round ends as if
# the surplus had stopped falling, and the record says so. A failed tally can never be retried to a
# different result, and the rule's own stopping tests bound the loop only in theory.
MEEK_DEFAULT_MAX_ITERATIONS: int = 1000
# tally_meek rejects more seats than this, so an election must be refused at start, not at tally.
MEEK_MAX_SEATS: int = 10_000

# One vote, in units of 10^-9: the rule's 9 decimal places.
_SCALE = 10**9
# PRF step A: omega = 0.000001 of a vote.
_OMEGA = 10**3


@dataclass(frozen=True, slots=True)
class _Candidate:
    id: int
    name: str
    tiebreak_uuid: str


@dataclass(frozen=True, slots=True)
class _ExclusionGroup:
    public_id: str
    max_elected: int
    name: str
    candidate_ids: frozenset[int]


def _fmt(units: int) -> str:
    """A non-negative amount in units of 10^-9 as the published 9-decimal string."""
    return f"{units // _SCALE}.{units % _SCALE:09d}"


def _ceil_div(a: int, b: int) -> int:
    return -(-a // b)


def fillable_seats(*, open_seats: int, ungrouped: int, groups: Iterable[tuple[int, int]]) -> int:
    """How many of a set of hopefuls can still be elected together (deviation 1, G3/G4).

    `groups` holds one `(room, hopefuls in the group)` pair per exclusion group. With disjoint groups the
    closed form is exact: ungrouped hopefuls plus each group's hopefuls up to its room, never more than the seats open.
    """
    return min(open_seats, ungrouped + sum(min(room, hopefuls) for room, hopefuls in groups))


def _ballot_weight(ballot: Mapping[str, object]) -> int:
    try:
        weight_val = int(ballot.get("weight") or 0)
    except (ValueError, TypeError, OverflowError) as e:
        raise ValueError("invalid ballot weight") from e

    # Elections should never produce absurdly large or negative ballot weights.
    # If this happens, it indicates a corrupted DB row or a bug upstream.
    if weight_val < 0 or weight_val > 1_000_000:
        raise ValueError(f"ballot weight {weight_val} out of valid range [0, 1000000]")

    return weight_val


def _read_ranking(ballot: Mapping[str, object], candidate_ids: frozenset[int]) -> tuple[tuple[int, ...], bool]:
    """The ranking up to, not including, its first invalid entry, and whether anything was cut off.

    An entry is invalid when it is not the int id of a candidate or repeats an earlier one; what follows it
    is ignored (as New Zealand's clause 37 ignores a non-unique preference and everything after it).
    """
    ranking = ballot.get("ranking")
    if not isinstance(ranking, list):
        return (), True
    result: list[int] = []
    seen: set[int] = set()
    for x in ranking:
        if type(x) is not int or x not in candidate_ids or x in seen:
            return tuple(result), True
        seen.add(x)
        result.append(x)
    return tuple(result), False


def _format_list(items: Iterable[str], joiner: str = "and") -> str:
    items_list = list(items)
    if not items_list:
        return "none"
    if len(items_list) == 1:
        return items_list[0]
    if len(items_list) == 2:
        return f"{items_list[0]} {joiner} {items_list[1]}"
    return ", ".join(items_list[:-1]) + f", {joiner} {items_list[-1]}"


def _format_candidate_list(
    candidate_ids: Iterable[int],
    *,
    candidate_name_by_id: Mapping[int, str],
) -> str:
    named: list[str] = []
    unnamed_count = 0
    for cid in candidate_ids:
        name = candidate_name_by_id.get(cid, "").strip()
        if name:
            named.append(name)
        else:
            unnamed_count += 1

    if not named and unnamed_count == 0:
        return "none"

    items = list(named)
    if unnamed_count == 1:
        items.append("an unnamed candidate")
    elif unnamed_count > 1:
        items.append(f"{unnamed_count} unnamed candidates")

    return _format_list(items, joiner="and")


def _plural_s(n: int) -> str:
    """Return 's' for plural counts, empty string for singular."""
    return "" if n == 1 else "s"


def _was_were(n: int) -> str:
    """Return 'was' or 'were' matching the count."""
    return "was" if n == 1 else "were"


def _int_list(value: object) -> list[int]:
    return [int(x) for x in value] if isinstance(value, list) else []


def generate_meek_round_explanations(
    round_data: Mapping[str, object],
    *,
    candidate_name_by_id: Mapping[int, str] | None = None,
) -> dict[str, str]:
    """Public-facing prose for one iteration record (non-normative, deterministic, numbers as published).

    Returns `audit_text` (structured prose for public release) and `summary_text` (one line).
    """
    names = candidate_name_by_id or {}

    def who(ids: Iterable[int]) -> str:
        return _format_candidate_list(ids, candidate_name_by_id=names)

    iteration = int(round_data["iteration"])
    stage = int(round_data["stage"])
    status = str(round_data["status"])
    quota = str(round_data["quota"])
    surplus = str(round_data["total_surplus"])
    votes_obj = round_data["retained_totals"]
    votes: Mapping[str, str] = votes_obj if isinstance(votes_obj, dict) else {}
    elected = _int_list(round_data["elected"])
    fill = _int_list(round_data["elected_to_fill_remaining_seats"])
    defeated_remaining = _int_list(round_data["defeated_remaining"])
    quota_reached = _int_list(round_data["quota_reached"])
    over_seats = _int_list(round_data["winners_over_seats"])
    protected = _int_list(round_data["elimination_protected"])
    eliminated = round_data["eliminated"]
    forced_exclusions = [x for x in round_data["forced_exclusions"] if isinstance(x, Mapping)]
    tie_breaks = [x for x in round_data["tie_breaks"] if isinstance(x, Mapping)]
    narrow = [x for x in round_data["narrow_decisions"] if isinstance(x, Mapping)]
    seats = int(round_data["seats"])
    elected_total = int(round_data["elected_total"])
    count_complete = bool(round_data["count_complete"])
    eligible = _int_list(round_data["eligible_candidates"])

    by_quota = [cid for cid in elected if cid not in fill]
    parts: list[str] = []

    for tie in tie_breaks:
        tied = _int_list(tie["candidate_ids"])
        if tie["type"] == "elimination":
            parts.append(
                f"Candidates {who(tied)} were tied for defeat: their votes were within the remaining surplus "
                f"({tie['surplus']}) of the lowest vote ({tie['lowest_vote']}). The tie was settled by the lot drawn "
                f"when the election started: {who([int(tie['selected'])])}, with the lowest identifier, was defeated."
            )
        else:
            parts.append(
                f"Candidates {who(tied)} had exactly equal votes, and not all of them could be elected. The lot drawn "
                f"when the election started decides: the highest identifier is elected first, so the order was "
                f"{who(_int_list(tie['ordered']))}."
            )

    for cid in by_quota:
        parts.append(f"{who([cid])} reached the quota ({quota}) with {votes[str(cid)]} votes and was elected.")
    if over_seats:
        parts.append(f"{who(over_seats)} also reached the quota, but all seats were already filled, so they were not elected.")

    doomed_by_group: dict[str, list[Mapping[str, object]]] = {}
    for fx in forced_exclusions:
        doomed_by_group.setdefault(str(fx.get("group_name") or fx.get("group_public_id") or ""), []).append(fx)
    for group_name, events in doomed_by_group.items():
        ids = [int(fx["candidate_id"]) for fx in events]
        trigger = who([int(events[0]["triggered_by"])])
        text = (
            f"Because {trigger} was elected, the exclusion group \"{group_name}\" reached its maximum, so "
            f"{who(ids)} could not be elected and {_was_were(len(ids))} removed from the count."
        )
        reached = [cid for cid in ids if cid in quota_reached]
        if reached:
            text += f" {who(reached)} had reached the quota; this is rule-based and not a vote comparison."
        parts.append(text)

    if eliminated is not None:
        cid = int(eliminated)
        settled_by_lot = any(tie["type"] == "elimination" and tie["selected"] == cid for tie in tie_breaks)
        if not settled_by_lot:
            # A guarded candidate may hold fewer votes, so "lowest" is only true among the rest.
            among = " among the candidates who could be defeated" if protected else ""
            parts.append(
                f"{who([cid])} had the lowest vote ({votes[str(cid)]}){among} and was defeated. "
                "Their votes move to the voters' next choices."
            )
        if protected:
            parts.append(
                f"{who(protected)} had no more votes but could not be defeated: without "
                "them the remaining candidates could not fill the seats the exclusion group limits allow."
            )
    for decision in narrow:
        if decision["kind"] == "defeat_at_iteration_limit":
            parts.append(
                f"{who([int(decision['candidate_id'])])} was defeated although {decision['surplus']} of a vote was "
                "still to move: the iteration limit ended the round before the count settled, and candidates "
                "within that distance of the lowest vote were treated as tied."
            )
        elif decision["kind"] == "defeat":
            parts.append(
                f"The difference to {who([int(decision['next_candidate_id'])])} was {decision['margin']} of a vote, smaller "
                "than a millionth; at this size, rounding in the ninth decimal place can decide."
            )
        else:
            parts.append(
                f"{who([int(decision['candidate_id'])])} was elected {decision['margin']} of a vote above the quota, "
                "smaller than a millionth; at this size, rounding in the ninth decimal place can decide."
            )

    status_text = {
        "iterate": f"Keep factors were adjusted; the surplus still to move is {surplus}.",
        "stable": "The surplus stopped shrinking.",
        "omega": "The surplus fell below 0.000001.",
        "iteration_limit": (
            "The iteration limit was reached before the surplus stopped shrinking, so this round of the "
            "count was ended with the current keep factors."
        ),
    }.get(status)
    if status_text:
        parts.append(status_text)

    closing: list[str] = []
    if fill:
        closing.append(
            f"The remaining candidates fit in the seats that can still be filled, so {who(fill)} "
            f"{_was_were(len(fill))} elected."
        )
    # A vacancy is reported even when step C seated nobody: the caps can leave a seat with no candidate for it.
    open_after = seats - elected_total
    if count_complete and open_after > 0:
        closing.append(f"{open_after} seat{_plural_s(open_after)} remain{'s' if open_after == 1 else ''} vacant.")
    if closing:
        parts.append(" ".join(closing))
    if defeated_remaining:
        parts.append(f"All seats are filled; the remaining candidates ({who(defeated_remaining)}) were defeated.")
    if count_complete:
        parts.append("The count is complete.")
    elif not eligible:
        parts.append("No candidates remain in the count.")

    summary_bits: list[str] = []
    if tie_breaks:
        summary_bits.append("tie settled by lot")
    if elected:
        summary_bits.append(f"elected {who(elected)}")
    if eliminated is not None:
        summary_bits.append(f"defeated {who([int(eliminated)])}")
    if count_complete:
        summary_bits.append("count complete")
    elif not summary_bits:
        summary_bits.append("keep factors adjusted")
    summary_text = f"Iteration {iteration} (stage {stage}): " + "; ".join(summary_bits) + "."

    return {"audit_text": "\n\n".join(parts).strip() + "\n", "summary_text": summary_text}


def tally_meek(
    *,
    ballots: list[dict[str, object]],
    candidates: list[dict[str, object]],
    seats: int,
    exclusion_groups: list[dict[str, object]] | None = None,
    max_iterations: int = MEEK_DEFAULT_MAX_ITERATIONS,
) -> dict[str, object]:
    """Count by the PR Foundation Reference Meek Rule, with exclusion groups (runbook section 7).

    The rule is implemented verbatim in integers (units of 10^-9 of a vote), so totals do not depend
    on ballot order. Three deviations, each recorded: exclusion groups G1-G4 (disjoint groups only),
    vacancies when the caps leave seats unfillable, and `max_iterations` as a safety net per round.
    Ties are settled by the lot alone: the tied candidate with the lowest `tiebreak_uuid` is defeated.

    Returns `quota` (the final quota), `elected` (in order), `eliminated`, `forced_excluded`,
    `truncated_ballots` (indices of ballots read only up to an invalid entry) and `rounds`: one record per iteration.
    """

    # Input validation to prevent crashes and DoS attacks
    if seats <= 0:
        raise ValueError("seats must be positive")
    if seats > MEEK_MAX_SEATS:
        raise ValueError(f"seats must not exceed {MEEK_MAX_SEATS:,}")
    if not isinstance(ballots, list):
        raise TypeError("ballots must be a list")
    if len(ballots) > 1_000_000:
        raise ValueError("ballot count must not exceed 1,000,000")
    if not isinstance(candidates, list):
        raise TypeError("candidates must be a list")
    if len(candidates) == 0:
        raise ValueError("must have at least one candidate")
    if len(candidates) > 10_000:
        raise ValueError("candidate count must not exceed 10,000")
    if max_iterations < 1 or max_iterations > 1000:
        raise ValueError("max_iterations must be between 1 and 1000")

    parsed_candidates: list[_Candidate] = []
    for c in candidates:
        if not isinstance(c, dict):
            raise TypeError("each candidate must be a dict")
        if "id" not in c:
            raise ValueError("candidate missing required 'id' field")
        try:
            cid = int(c["id"])
            if cid < 0 or cid > 1_000_000:
                raise ValueError(f"candidate id {cid} out of valid range [0, 1000000]")
        except (ValueError, TypeError, OverflowError) as e:
            raise ValueError(f"invalid candidate id: {e}") from e

        name = str(c.get("name") or "")
        tiebreak_uuid = str(c.get("tiebreak_uuid") or "")

        # Validate tiebreak_uuid is present and reasonable
        if not tiebreak_uuid or len(tiebreak_uuid) > 200:
            raise ValueError(f"candidate {cid} has invalid or missing tiebreak_uuid")

        parsed_candidates.append(_Candidate(id=cid, name=name, tiebreak_uuid=tiebreak_uuid))

    # The lot needs a strict order.
    if len({c.tiebreak_uuid for c in parsed_candidates}) != len(parsed_candidates):
        raise ValueError("candidates must have distinct tiebreak_uuid values")

    candidate_name_by_id: dict[int, str] = {c.id: c.name for c in parsed_candidates if c.name}
    all_candidate_ids = frozenset(c.id for c in parsed_candidates)
    # Index 0 is the lowest identifier, who is defeated first.
    lot = sorted(parsed_candidates, key=lambda c: c.tiebreak_uuid)
    lot_rank = {c.id: i for i, c in enumerate(lot)}
    uuid_by_id = {c.id: c.tiebreak_uuid for c in parsed_candidates}

    groups: list[_ExclusionGroup] = []
    group_of: dict[int, _ExclusionGroup] = {}
    for g in exclusion_groups or []:
        if not isinstance(g, dict):
            raise TypeError("each exclusion group must be a dict")

        try:
            max_elected = int(g.get("max_elected") or 0)
            if max_elected > seats:
                raise ValueError(f"exclusion group max_elected {max_elected} out of valid range")
        except (ValueError, TypeError, OverflowError) as e:
            raise ValueError(f"invalid exclusion group max_elected: {e}") from e
        # A cap of zero would mean "never elect anyone from this group": that is not a cap this rule defines.
        if max_elected < 1:
            raise ValueError("exclusion group max_elected must be at least 1")

        # Safely parse candidate IDs
        group_candidate_ids: set[int] = set()
        for x in g.get("candidate_ids") or []:
            try:
                cid = int(x)
                if 0 <= cid <= 1_000_000:
                    group_candidate_ids.add(cid)
            except (ValueError, TypeError, OverflowError):
                continue

        group = _ExclusionGroup(
            public_id=str(g.get("public_id") or ""),
            name=str(g.get("name") or ""),
            max_elected=max_elected,
            candidate_ids=frozenset(group_candidate_ids),
        )
        # Overlapping groups would make the closed form of `fillable_seats` wrong (deviation 1 covers disjoint groups only).
        for cid in sorted(group.candidate_ids):
            if cid in group_of:
                raise ValueError(
                    f"candidate {cid} is in more than one exclusion group "
                    f"({group_of[cid].public_id or group_of[cid].name}, {group.public_id or group.name})"
                )
            group_of[cid] = group
        groups.append(group)

    # Identical rankings count together: a weight-m ballot is exactly m identical weight-1 ballots.
    counted: Counter[tuple[int, ...]] = Counter()
    truncated_ballots: list[int] = []
    total_weight = 0
    for index, ballot in enumerate(ballots):
        weight = _ballot_weight(ballot)
        ranking, truncated = _read_ranking(ballot, all_candidate_ids)
        if truncated:
            truncated_ballots.append(index)
        total_weight += weight
        if weight and ranking:
            counted[ranking] += weight
    weighted_rankings = sorted(counted.items())

    hopeful: set[int] = set(all_candidate_ids)
    elected: list[int] = []
    eliminated: list[int] = []
    forced_excluded: list[int] = []
    kf: dict[int, int] = {cid: _SCALE for cid in all_candidate_ids}
    rounds: list[dict[str, object]] = []

    def room(group: _ExclusionGroup) -> int:
        return group.max_elected - len(group.candidate_ids.intersection(elected))

    def fillable(hs: set[int]) -> int:
        return fillable_seats(
            open_seats=seats - len(elected),
            ungrouped=sum(1 for c in hs if c not in group_of),
            groups=((room(g), len(hs & g.candidate_ids)) for g in groups),
        )

    def complete() -> bool:
        """PRF B.1 with G4: seats full, or no more hopefuls than the seats that can still be filled."""
        return len(elected) >= seats or len(hopeful) <= fillable(hopeful)

    def distribute() -> dict[int, int]:
        """PRF B.2.a in integers: each ballot gives every candidate the keep factor's share of what is left."""
        v = {c: 0 for c in hopeful.union(elected)}
        for ranking, multiplicity in weighted_rankings:
            w = _SCALE
            for c in ranking:
                if kf[c] == 0:
                    continue
                keep = _ceil_div(w * kf[c], _SCALE)
                v[c] += keep * multiplicity
                w -= keep
                if w <= 0:
                    break
        return v

    def by_vote(ids: Iterable[int], v: Mapping[int, int]) -> list[int]:
        """Highest vote first; exactly equal votes: highest identifier first (T3)."""
        return sorted(ids, key=lambda c: (-v[c], -lot_rank[c]))

    def doom_after(cid: int) -> list[dict[str, object]]:
        """G1: when an election fills a group, every hopeful left in it is removed from the count."""
        group = group_of.get(cid)
        if group is None or room(group) > 0:
            return []
        events: list[dict[str, object]] = []
        for h in sorted(hopeful & group.candidate_ids):
            hopeful.remove(h)
            kf[h] = 0
            forced_excluded.append(h)
            events.append(
                {
                    "candidate_id": h,
                    "group_public_id": group.public_id,
                    "group_name": group.name,
                    "triggered_by": cid,
                    "reason": "exclusion_group_max_reached",
                }
            )
        return events

    def snapshot(record: dict[str, object]) -> None:
        """Refresh the fields that describe the state after this record's events."""
        eligible = sorted(hopeful, key=lambda cid: (candidate_name_by_id.get(cid, "").casefold(), cid))
        record["eligible_candidates"] = eligible
        record["elected_total"] = len(elected)
        record["count_complete"] = complete()

    def new_record(
        *,
        stage: int,
        stage_iteration: int,
        status: str,
        quota: int,
        votes_total: int,
        kf_used: Mapping[int, int],
        v: Mapping[int, int],
        total_surplus: int,
    ) -> dict[str, object]:
        record: dict[str, object] = {
            "iteration": len(rounds) + 1,
            "stage": stage,
            "stage_iteration": stage_iteration,
            "quota": _fmt(quota),
            "votes_total": _fmt(votes_total),
            "non_transferable": _fmt(max(total_weight * _SCALE - votes_total, 0)),
            "retention_factors": {str(cid): _fmt(kf_used[cid]) for cid in sorted(all_candidate_ids)},
            "retained_totals": {str(cid): _fmt(v.get(cid, 0)) for cid in sorted(all_candidate_ids)},
            "total_surplus": _fmt(total_surplus),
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
        }
        rounds.append(record)
        return record

    def lot_record(ids: Iterable[int]) -> dict[str, str]:
        return {str(cid): uuid_by_id[cid] for cid in sorted(ids)}

    stage = 0
    last_v: dict[int, int] = {}
    last_s = 0
    # Always set by the first iteration; the stage loop below only ends after one ran or B.1 held at the start.
    record: dict[str, object] = {}
    while not complete():
        stage += 1
        previous_s: int | None = None
        iteration = 0
        while True:
            iteration += 1
            kf_used = dict(kf)
            v = distribute()
            votes_total = sum(v.values())
            q = votes_total // (seats + 1) + 1

            winners = by_vote((c for c in hopeful if v[c] >= q), v)
            elected_now: list[int] = []
            over_seats: list[int] = []
            forced_events: list[dict[str, object]] = []
            for c in winners:
                if c not in hopeful:
                    continue  # doomed by an earlier election in this pass
                if len(elected) >= seats:
                    over_seats.append(c)
                    continue
                hopeful.remove(c)
                elected.append(c)
                elected_now.append(c)
                forced_events.extend(doom_after(c))

            s = max(sum(v[c] - q for c in elected), 0)
            if elected_now:
                status = "elected"
            elif s < _OMEGA:
                status = "omega"
            elif previous_s is not None and s >= previous_s:
                status = "stable"
            elif iteration == max_iterations:
                status = "iteration_limit"
            else:
                status = "iterate"

            record = new_record(
                stage=stage,
                stage_iteration=iteration,
                status=status,
                quota=q,
                votes_total=votes_total,
                kf_used=kf_used,
                v=v,
                total_surplus=s,
            )
            record["quota_reached"] = winners
            record["elected"] = list(elected_now)
            record["winners_over_seats"] = over_seats
            record["forced_exclusions"] = forced_events
            narrow_decisions = [
                {"kind": "election", "candidate_id": c, "margin": _fmt(v[c] - q)}
                for c in elected_now
                if v[c] - q < _OMEGA
            ]
            record["narrow_decisions"] = narrow_decisions
            # Equal votes only matter for the order of election when that order decides who gets elected.
            tie_breaks: list[dict[str, object]] = []
            record["tie_breaks"] = tie_breaks
            doomed_now = {fx["candidate_id"] for fx in forced_events}
            tied_winners: dict[int, list[int]] = {}
            for c in winners:
                tied_winners.setdefault(v[c], []).append(c)
            for equal in tied_winners.values():
                if len(equal) > 1 and not all(c in elected_now for c in equal):
                    tie_breaks.append(
                        {
                            "type": "election_order",
                            "candidate_ids": sorted(equal),
                            "votes": {str(c): _fmt(v[c]) for c in sorted(equal)},
                            "lot": lot_record(equal),
                            "ordered": list(equal),
                            "reason": "exclusion_group" if doomed_now.intersection(equal) else "seats",
                        }
                    )
            snapshot(record)
            last_v, last_s = v, s

            if status != "iterate":
                break
            previous_s = s
            # PRF B.2.f: two round-ups, kf * q to 9 places, then / v to 9 places.
            for c in elected:
                if v[c] == 0:
                    raise ValueError(f"elected candidate {c} has no votes, so its keep factor cannot be updated")
                kf[c] = _ceil_div(_ceil_div(kf[c] * q, _SCALE) * _SCALE, v[c])

        if status == "elected":
            continue

        # B.3 with G3: guarded hopefuls (needed to fill the seats the caps allow) cannot be defeated.
        base = fillable(hopeful)
        pool = [c for c in hopeful if not groups or fillable(hopeful - {c}) >= base]
        if not pool:
            raise RuntimeError("every hopeful candidate is guarded although the count is not complete")
        low = min(last_v[c] for c in pool)
        tied = [c for c in pool if last_v[c] <= low + last_s]
        loser = min(tied, key=lambda c: lot_rank[c])
        hopeful.remove(loser)
        kf[loser] = 0
        eliminated.append(loser)
        record["eliminated"] = loser
        record["elimination_protected"] = sorted(
            c for c in hopeful if c not in pool and last_v[c] <= low + last_s
        )
        if status == "iteration_limit":
            # The tie window is the surplus the round never settled, so the lot may have decided a wide gap.
            narrow_decisions.append(
                {"kind": "defeat_at_iteration_limit", "candidate_id": loser, "surplus": _fmt(last_s)}
            )
        if len(tied) > 1:
            tie_breaks.append(
                {
                    "type": "elimination",
                    "candidate_ids": sorted(tied),
                    "votes": {str(c): _fmt(last_v[c]) for c in sorted(tied)},
                    "lowest_vote": _fmt(low),
                    "surplus": _fmt(last_s),
                    "window": _fmt(low + last_s),
                    "lot": lot_record(tied),
                    "selected": loser,
                }
            )
        outside = [c for c in pool if c in hopeful and c not in tied]
        if outside:
            next_c = min(outside, key=lambda c: (last_v[c], lot_rank[c]))
            if last_v[next_c] - last_v[loser] < _OMEGA:
                narrow_decisions.append(
                    {
                        "kind": "defeat",
                        "candidate_id": loser,
                        "next_candidate_id": next_c,
                        "margin": _fmt(last_v[next_c] - last_v[loser]),
                    }
                )
        snapshot(record)

    if not rounds:
        # B.1 holds before any iteration: nothing is iterated, but the published count still shows the votes.
        v = distribute()
        votes_total = sum(v.values())
        record = new_record(
            stage=0,
            stage_iteration=1,
            status="complete",
            quota=votes_total // (seats + 1) + 1,
            votes_total=votes_total,
            kf_used=kf,
            v=v,
            total_surplus=0,
        )
        last_v = v

    # Step C: elect the remaining hopefuls (G4 guarantees they fit), or defeat them if the seats are full.
    if len(elected) < seats:
        fill = by_vote(hopeful, last_v)
        elected.extend(fill)
        record["elected"] = [*_int_list(record["elected"]), *fill]
        record["elected_to_fill_remaining_seats"] = fill
    else:
        record["defeated_remaining"] = sorted(hopeful)
    hopeful.clear()
    snapshot(record)

    for r in rounds:
        r.update(generate_meek_round_explanations(r, candidate_name_by_id=candidate_name_by_id))

    return {
        "quota": rounds[-1]["quota"],
        "elected": elected,
        "eliminated": eliminated,
        "forced_excluded": forced_excluded,
        "truncated_ballots": truncated_ballots,
        "rounds": rounds,
    }
