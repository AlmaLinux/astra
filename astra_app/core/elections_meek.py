"""Meek STV, algorithm version 2.0: the PR Foundation Reference Meek Rule, with exclusion groups.

The rule text is at https://prfound.org/resources/reference/reference-meek-rule/ and is quoted, with the
three deviations (exclusion groups, vacancies, an iteration safety net) and the tie procedure, in
docs/runbooks/meek-stv-elections.md section 7. All arithmetic is in integers: units of 10^-9 of a vote.
"""

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from itertools import pairwise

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


def _units(amount: object) -> int:
    """A published 9-decimal string as units of 10^-9 of a vote (the inverse of `_fmt`)."""
    return int(str(amount).replace(".", ""))


def _int_list(value: object) -> list[int]:
    return [int(x) for x in value] if isinstance(value, list) else []


def generate_meek_round_explanations(
    round_data: Mapping[str, object],
    *,
    previous: Mapping[str, object] | None,
    candidate_name_by_id: Mapping[int, str] | None = None,
) -> dict[str, str]:
    """Public-facing prose for one iteration record (non-normative, deterministic, numbers as published).

    `previous` is the record before this one: what changed since then is the cause of this record's votes.
    Only published count fields are read. The paragraphs follow the order in which the events of one
    iteration happened (runbook 7c): how the votes came about, elections at the quota, then either the
    transfer of surplus going on or the elimination of the lowest candidate, then step C and the end.
    The prose says "eliminated" wherever the PRF rule says "defeated", like the audit log page.

    Returns `audit_text` (structured prose for public release) and `summary_text` (one line).
    """
    names = candidate_name_by_id or {}

    def who(ids: Iterable[int]) -> str:
        return _format_list([names.get(cid) or f"#{cid}" for cid in ids])

    def candidate(ids: Iterable[int]) -> str:
        ids = list(ids)
        return f"Candidate{'' if len(ids) == 1 else 's'} {who(ids)}"

    def count_of(count: int, noun: str) -> str:
        return f"{count} {noun}{'' if count == 1 else 's'}"

    def was(count: int) -> str:
        return "was" if count == 1 else "were"

    votes: Mapping[str, str] = round_data["retained_totals"]
    quota = str(round_data["quota"])
    surplus = str(round_data["total_surplus"])
    status = str(round_data["status"])
    seats = int(round_data["seats"])
    elected = _int_list(round_data["elected"])
    fill = _int_list(round_data["elected_to_fill_remaining_seats"])
    by_quota = [cid for cid in elected if cid not in fill]
    defeated_remaining = _int_list(round_data["defeated_remaining"])
    protected = _int_list(round_data["elimination_protected"])
    over_seats = _int_list(round_data["winners_over_seats"])
    quota_reached = _int_list(round_data["quota_reached"])
    eliminated = round_data["eliminated"]
    ties = [x for x in round_data["tie_breaks"] if isinstance(x, Mapping)]
    narrow = [x for x in round_data["narrow_decisions"] if isinstance(x, Mapping)]
    forced = [x for x in round_data["forced_exclusions"] if isinstance(x, Mapping)]
    count_complete = bool(round_data["count_complete"])
    elected_total = int(round_data["elected_total"])
    # Seats filled once this iteration's quota elections are done, before step C.
    filled = elected_total - len(fill)
    open_seats = seats - filled

    parts: list[str] = []

    # 1. How this iteration's votes came about.
    if int(round_data["stage"]) == 0:
        parts.append("No votes need to be transferred in this count. The votes shown are each ballot's first choice.")
    elif previous is None:
        text = f"Every ballot counts in full for its first choice, which puts {round_data['votes_total']} votes in the count."
        if _units(round_data["non_transferable"]) > 0:
            text += f" Another {round_data['non_transferable']} are on ballots that rank no candidate and take no part."
        text += (
            f" The quota is {quota}: the smallest number, to nine decimal places, above the votes in the count "
            f"divided by {seats + 1} (one more than the {count_of(seats, 'seat')} to fill). A candidate who reaches "
            f"the quota is elected, and no more than {seats} can reach it."
        )
        parts.append(text)
    else:
        previous_votes: Mapping[str, str] = previous["retained_totals"]
        removed = [int(fx["candidate_id"]) for fx in previous["forced_exclusions"]]
        if previous["eliminated"] is not None:
            removed.append(int(previous["eliminated"]))
        # Losses are listed with gains so the reader sees where the votes came from: gains first, then losses,
        # each largest first.
        changes = sorted(
            (
                (amount, int(cid))
                for cid in votes
                if (amount := _units(votes[cid]) - _units(previous_votes[cid])) != 0
            ),
            key=lambda change: (change[0] < 0, -abs(change[0]), names.get(change[1], ""), change[1]),
        )
        left = _units(round_data["non_transferable"]) - _units(previous["non_transferable"])
        sentences: list[str] = []
        if removed:
            moved = "so the votes held there moved to the next choice on each ballot" if changes else "which moved no votes"
            sentences.append(f"{candidate(removed)} {was(len(removed))} out of the count, {moved}.")
        elif previous["status"] == "iterate":
            factors: Mapping[str, str] = round_data["retention_factors"]
            previous_factors: Mapping[str, str] = previous["retention_factors"]
            adjusted = [int(cid) for cid, factor in factors.items() if factor != previous_factors[cid]]
            rest = "rest of each vote moves on to the next choice on its ballot."
            if not adjusted:
                # PRF B.2.f rounds up, so a surplus small against the candidate's votes leaves every factor as it was.
                sentences.append(
                    "The retention factors were recalculated to pass on the surplus, but at nine decimal places no "
                    "factor changed, so this iteration repeats the previous count."
                )
            elif len(adjusted) == 1:
                cid = adjusted[0]
                sentences.append(
                    f"To pass on the surplus, {who([cid])} now keeps {factors[str(cid)]} of every vote received "
                    f"(it was {previous_factors[str(cid)]}); the {rest}"
                )
            else:
                shares = _format_list(
                    f"{who([cid])} {factors[str(cid)]} (it was {previous_factors[str(cid)]})" for cid in adjusted
                )
                sentences.append(
                    f"To pass on the surplus, the elected candidates now keep these shares of every vote they "
                    f"receive: {shares}. The {rest}"
                )
        else:
            # PRF B.2.e goes back to B.1 after an election, skipping B.2.f.
            sentences.append(
                "After an election the count starts a new stage without adjusting any retention factor, "
                "so this iteration repeats the previous count."
            )
        if changes:
            listed = _format_list(
                f"{who([cid])} {'+' if amount > 0 else '-'}{_fmt(abs(amount))}" for amount, cid in changes
            )
            sentences.append(f"Change in votes: {listed}.")
        if left > 0:
            sentences.append(f"{_fmt(left)} votes had no next choice and left the count.")
        if quota != previous["quota"]:
            sentences.append(
                f"With {round_data['votes_total']} votes in the count, the quota is now {quota} (it was {previous['quota']})."
            )
        parts.append(" ".join(sentences))

    # 2. Elections at the quota.
    for tie in ties:
        if tie["type"] == "election_order":
            parts.append(
                f"{candidate(_int_list(tie['candidate_ids']))} had exactly equal votes, and not all of them could be "
                "elected. The lot drawn when the election started decides: the highest identifier is elected first, "
                f"so the order was {who(_int_list(tie['ordered']))}."
            )
    if by_quota:
        sentences = [
            f"{candidate([cid])} reached the quota ({quota}) with {votes[str(cid)]} votes and was elected."
            for cid in by_quota
        ]
        sentences.append(f"{filled} of {count_of(seats, 'seat')} {'is' if filled == 1 else 'are'} now filled.")
        if not count_complete:
            excess = _format_list(f"{_fmt(_units(votes[str(cid)]) - _units(quota))} for {who([cid])}" for cid in by_quota)
            if filled == len(by_quota):
                sentences.append(
                    f"An elected candidate needs only the quota, so the votes above it (the surplus: {excess}) go to "
                    "the voters' next choices. This happens over the following iterations: an elected candidate keeps "
                    "only a share of every vote received (the retention factor, adjusted at each step), and the rest "
                    "of each vote moves to the next choice on its ballot, until practically no surplus is left."
                )
            else:
                sentences.append(
                    f"The surplus ({excess}) goes to the voters' next choices over the following iterations, as before."
                )
        sentences.extend(
            f"{candidate([int(d['candidate_id'])])} was elected {d['margin']} of a vote above the quota, smaller than "
            "a millionth; at this size, rounding in the ninth decimal place can decide."
            for d in narrow
            if d["kind"] == "election"
        )
        parts.append(" ".join(sentences))
    if over_seats:
        parts.append(
            f"{candidate(over_seats)} also reached the quota, but all seats were already filled, so "
            f"{'this candidate was' if len(over_seats) == 1 else 'they were'} not elected."
        )
    forced_by_group: dict[str, list[Mapping[str, object]]] = {}
    for fx in forced:
        forced_by_group.setdefault(str(fx.get("group_name") or fx.get("group_public_id") or ""), []).append(fx)
    for group_name, events in forced_by_group.items():
        ids = [int(fx["candidate_id"]) for fx in events]
        text = (
            f"The exclusion group \"{group_name}\" limits how many of its candidates can be elected, and the "
            f"election of {who([int(events[0]['triggered_by'])])} reached that limit. {candidate(ids)} "
            f"{'is' if len(ids) == 1 else 'are'} in the same group, so {who(ids)} could not be elected and "
            f"{was(len(ids))} eliminated."
        )
        if reached := [cid for cid in ids if cid in quota_reached]:
            text += (
                f" {candidate(reached)} had also reached the quota: the elimination is rule-based and not a vote "
                "comparison."
            )
        parts.append(text)

    # 3. Nobody was elected: the transfer of surplus goes on, or the lowest candidate is eliminated.
    no_one = "No candidate" if filled == 0 else "No further candidate"
    if status == "iterate":
        parts.append(
            f"{no_one} reached the quota ({quota}). The elected candidates still hold {surplus} votes above the quota "
            "between them, so the transfer of surplus continues in the next iteration."
        )
    elif eliminated is not None:
        loser = int(eliminated)
        if status == "omega" and filled == 0:
            settled = f"No candidate reached the quota ({quota}), and no one is elected yet, so there is no surplus to transfer."
        elif status == "omega":
            settled = (
                f"{no_one} reached the quota ({quota}), and the elected candidates hold only {surplus} votes above "
                "it between them. That is less than 0.000001, so the transfer of surplus is finished."
            )
        elif status == "stable":
            settled = (
                f"{no_one} reached the quota ({quota}), and the surplus the elected candidates hold ({surplus}) "
                "did not shrink in this iteration, so the transfer of surplus is finished."
            )
        else:
            settled = (
                f"{no_one} reached the quota ({quota}). The iteration limit was reached while {surplus} votes of "
                "surplus were still to move, so this stage of the count was ended with the current retention "
                "factors, and candidates within that distance of the lowest vote were treated as tied."
            )
        sentences = [settled, "The count can only go on by eliminating the candidate with the lowest vote."]
        if tie := next((t for t in ties if t["type"] == "elimination"), None):
            sentences.append(
                f"{candidate(_int_list(tie['candidate_ids']))} were tied for elimination: their votes were within the "
                f"remaining surplus ({tie['surplus']}) of the lowest vote ({tie['lowest_vote']}). The tie was settled "
                f"by the lot drawn when the election started: {who([loser])}, with the lowest identifier, was "
                "eliminated."
            )
        else:
            # A guarded candidate may hold fewer votes, so "lowest" is only true among the rest.
            among = " among the candidates who could be eliminated" if protected else ""
            sentences.append(f"{candidate([loser])} had the lowest vote ({votes[str(loser)]}){among} and was eliminated.")
        if protected:
            sentences.append(
                f"{candidate(protected)} had a vote as low or lower ({_format_list(votes[str(cid)] for cid in protected)}) "
                f"but could not be eliminated: without {who(protected)} the remaining candidates could not fill the "
                "seats the exclusion group limits allow."
            )
        sentences.extend(
            f"The difference to {who([int(d['next_candidate_id'])])} was {d['margin']} of a vote, smaller than a "
            "millionth; at this size, rounding in the ninth decimal place can decide."
            for d in narrow
            if d["kind"] == "defeat"
        )
        if not count_complete and _units(votes[str(loser)]) > 0:
            sentences.append(f"In the next iteration the votes held by {who([loser])} move to the next choice on each ballot.")
        parts.append(" ".join(sentences))

    # 4. Step C and the end.
    if fill:
        if len(fill) == open_seats:
            lead = (
                "The remaining candidate exactly fills the remaining seat"
                if len(fill) == 1
                else f"The {len(fill)} remaining candidates exactly fill the {open_seats} remaining seats"
            )
        else:
            lead = (
                f"Only {count_of(len(fill), 'candidate')} {'is' if len(fill) == 1 else 'are'} left for the "
                f"{open_seats} seats still open"
            )
        parts.append(
            f"{lead}, so no further transfer could change the result: {candidate(fill)} {was(len(fill))} elected "
            "without needing to reach the quota."
        )
    vacant = seats - elected_total
    if count_complete and vacant > 0:
        parts.append(
            f"{count_of(vacant, 'seat')} {'remains' if vacant == 1 else 'remain'} vacant: no candidate is left who "
            "could be elected."
        )
    if defeated_remaining:
        parts.append(
            f"{'The seat is' if seats == 1 else f'All {seats} seats are'} filled, so the remaining "
            f"candidate{'' if len(defeated_remaining) == 1 else 's'}, {who(defeated_remaining)}, "
            f"{was(len(defeated_remaining))} eliminated."
        )
    if count_complete:
        parts.append(
            f"The count is complete: {elected_total} of {count_of(seats, 'seat')} "
            f"{'is' if elected_total == 1 else 'are'} filled."
        )

    summary_bits: list[str] = []
    if ties:
        summary_bits.append("tie settled by lot")
    if elected:
        summary_bits.append(f"elected {who(elected)}")
    if forced:
        summary_bits.append(f"eliminated {who(int(fx['candidate_id']) for fx in forced)} (group limit)")
    if eliminated is not None:
        summary_bits.append(f"eliminated {who([int(eliminated)])}")
    if defeated_remaining:
        summary_bits.append(f"eliminated {who(defeated_remaining)}")
    if status == "iterate":
        summary_bits.append(f"transferring surplus, {surplus} still to move")
    if count_complete:
        summary_bits.append("count complete")
    summary_text = f"Iteration {round_data['iteration']} (stage {round_data['stage']}): " + "; ".join(summary_bits) + "."

    return {"audit_text": "\n\n".join(parts) + "\n", "summary_text": summary_text}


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
    Ties are settled by the lot alone: the tied candidate with the lowest `tiebreak_uuid` is eliminated.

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
    # Index 0 is the lowest identifier, who is eliminated first.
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

        # B.3 with G3: guarded hopefuls (needed to fill the seats the caps allow) cannot be eliminated.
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

    # Step C: elect the remaining hopefuls (G4 guarantees they fit), or eliminate them if the seats are full.
    if len(elected) < seats:
        fill = by_vote(hopeful, last_v)
        elected.extend(fill)
        record["elected"] = [*_int_list(record["elected"]), *fill]
        record["elected_to_fill_remaining_seats"] = fill
    else:
        record["defeated_remaining"] = sorted(hopeful)
    hopeful.clear()
    snapshot(record)

    for before, r in pairwise([None, *rounds]):
        r.update(generate_meek_round_explanations(r, previous=before, candidate_name_by_id=candidate_name_by_id))

    return {
        "quota": rounds[-1]["quota"],
        "elected": elected,
        "eliminated": eliminated,
        "forced_excluded": forced_excluded,
        "truncated_ballots": truncated_ballots,
        "rounds": rounds,
    }
