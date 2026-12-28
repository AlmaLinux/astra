"""Meek STV 2.0: the PR Foundation Reference Meek Rule, with exclusion groups.

The golden tests compare `tally_meek` digit for digit with Droop's `meek-prf` reference counts.
Fixtures under `data/droop_meek_prf/` are byte-for-byte copies of Droop's test files
(`test/blt/*.blt`, `test/ref/report/*-meek-prf-o6-fixed-p9-d9.txt` and `test/ref/dump/...`).
Source: https://github.com/jklundell/droop at commit cf5829307f37c4c794786b66af45f09c15d68de3
(Jonathan Lundell, GPLv3, the same licence as Astra). The reports say "droop v0.11" in their header
although the code is v0.14; only the numbers are compared.
"""

import importlib.util
import random
import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from types import ModuleType
from typing import Any

from django.test import SimpleTestCase

from core.elections_meek import MEEK_DEFAULT_MAX_ITERATIONS, tally_meek

DATA_DIR = Path(__file__).resolve().parent / "data" / "droop_meek_prf"
FIXTURES = ("42", "42t", "42u", "513", "M135", "SC", "SC-Vm-12")

Record = dict[str, Any]


def uuid_for(position: int) -> str:
    return f"00000000-0000-0000-0000-{position:012d}"


def cands(*ids: int, uuids: dict[int, str] | None = None) -> list[dict[str, object]]:
    """Candidates whose tiebreak_uuid sorts in id order, unless `uuids` overrides it."""
    return [{"id": i, "name": f"C{i}", "tiebreak_uuid": (uuids or {}).get(i, uuid_for(i))} for i in ids]


def bullets(**votes_by_candidate: int) -> list[dict[str, object]]:
    return [{"weight": n, "ranking": [int(name.removeprefix("c"))]} for name, n in votes_by_candidate.items()]


def group(public_id: str, cap: int, *ids: int) -> dict[str, object]:
    return {"public_id": public_id, "name": public_id.upper(), "max_elected": cap, "candidate_ids": list(ids)}


def stage_record(rounds: list[Record], stage: int) -> Record:
    """The last record of a PRF round: the one whose votes the defeat (B.3) and step C used."""
    return [r for r in rounds if r["stage"] == stage][-1]


def strip_prose(rounds: list[Record]) -> list[Record]:
    return [{k: v for k, v in r.items() if k not in ("audit_text", "summary_text")} for r in rounds]


@dataclass(frozen=True)
class BltFixture:
    seats: int
    names: list[str]
    tie_order: list[int]  # BLT indices, first = defeated first
    ballots: list[tuple[int, list[int]]]

    def tally_input(self) -> dict[str, Any]:
        position = {cid: p for p, cid in enumerate(self.tie_order)}
        return {
            "ballots": [{"weight": m, "ranking": ranking} for m, ranking in self.ballots],
            "candidates": [
                {"id": i, "name": name, "tiebreak_uuid": uuid_for(position[i])}
                for i, name in enumerate(self.names, start=1)
            ],
            "seats": self.seats,
        }


def parse_blt(path: Path) -> BltFixture:
    lines = path.read_text(encoding="utf-8").splitlines()
    n, seats = (int(x) for x in lines[0].split())
    tie_order = list(range(1, n + 1))
    ballots: list[tuple[int, list[int]]] = []
    i = 1
    while lines[i].startswith("["):
        tokens = lines[i].strip("[] ").split()
        assert tokens[0] == "tie", lines[i]
        tie_order = [int(x) for x in tokens[1:]]
        i += 1
    while lines[i].strip() != "0":
        numbers = [int(x) for x in lines[i].split()]
        assert numbers[-1] == 0
        ballots.append((numbers[0], numbers[1:-1]))
        i += 1
    names = [lines[i + 1 + k].strip().strip('"') for k in range(n)]
    return BltFixture(seats=seats, names=names, tie_order=tie_order, ballots=ballots)


@dataclass(frozen=True)
class DumpRow:
    round: str
    action: str
    quota: str
    votes: str
    surplus: str
    residual: str
    states: dict[int, str]
    vote: dict[int, str]
    kf: dict[int, str]


def parse_dump(path: Path) -> list[DumpRow]:
    rows: list[DumpRow] = []
    for line in path.read_text(encoding="utf-8").splitlines()[1:]:
        cells = line.split("\t")
        if len(cells) <= 3:  # `log` and `round` rows
            continue
        per_candidate = cells[6:]
        n = len(per_candidate) // 4
        rows.append(
            DumpRow(
                round=cells[0],
                action=cells[1],
                quota=cells[2],
                votes=cells[3],
                surplus=cells[4],
                residual=cells[5],
                states={i + 1: per_candidate[4 * i + 1] for i in range(n)},
                vote={i + 1: per_candidate[4 * i + 2] for i in range(n)},
                kf={i + 1: per_candidate[4 * i + 3] for i in range(n)},
            )
        )
    return rows


def droop_tie_breaks(path: Path, names: list[str]) -> list[tuple[frozenset[int], int]]:
    id_of = {name: i for i, name in enumerate(names, start=1)}
    found: list[tuple[frozenset[int], int]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"Action: Break tie \(defeat low candidate\): \[(.*)\] -> (.*)$", line)
        if m:
            found.append((frozenset(id_of[x] for x in m.group(1).split(", ")), id_of[m.group(2)]))
    return found


def assert_matches_droop(test: SimpleTestCase, fixture: str, rounds: list[Record], result: Record) -> None:
    """Every published Droop number of `fixture` equals the corresponding record value."""
    blt = parse_blt(DATA_DIR / "blt" / f"{fixture}.blt")
    stem = f"{fixture}-meek-prf-o6-fixed-p9-d9.txt"
    rows = parse_dump(DATA_DIR / "dump" / stem)

    last_stage = max(r["stage"] for r in rounds)
    # Both counts must have the same rounds, or the comparison below would cover only some of them.
    test.assertEqual(max(int(row.round) for row in rows if row.round != "X"), last_stage, fixture)
    states = {i: "H" for i in range(1, len(blt.names) + 1)}
    elected_by_stage: dict[int, set[int]] = {}
    defeated_by_stage: dict[int, set[int]] = {}
    seen_first_row: set[int] = set()
    current = 0
    for row in rows:
        if row.round != "X":
            current = int(row.round)
        if row.action == "begin":
            continue
        for i, state in row.states.items():
            if state == "E" and states[i] != "E":
                elected_by_stage.setdefault(current, set()).add(i)
            if state == "D" and states[i] == "H":
                defeated_by_stage.setdefault(current, set()).add(i)
            states[i] = state
        if row.action not in ("elect", "defeat") or current in seen_first_row:
            continue
        seen_first_row.add(current)
        record = stage_record(rounds, current)
        with test.subTest(fixture=fixture, stage=current):
            test.assertEqual(record["quota"], row.quota)
            test.assertEqual(record["votes_total"], row.votes)
            # Droop's residual leaves out ballots that rank nobody; Astra's non_transferable counts their weight.
            blank = sum(m for m, ranking in blt.ballots if not ranking)
            test.assertEqual(Decimal(record["non_transferable"]), Decimal(row.residual) + blank)
            for i in row.vote:
                test.assertEqual(record["retained_totals"][str(i)], row.vote[i], f"vote of {i}")
                test.assertEqual(record["retention_factors"][str(i)], row.kf[i], f"keep factor of {i}")
            if row.action == "defeat":
                test.assertEqual(record["total_surplus"], row.surplus)
    test.assertEqual(seen_first_row, set(range(1, last_stage + 1)), fixture)

    for stage in range(1, last_stage + 1):
        record = stage_record(rounds, stage)
        with test.subTest(fixture=fixture, stage=stage, what="events"):
            test.assertEqual(set(record["elected"]), elected_by_stage.get(stage, set()))
            defeated = {record["eliminated"]} - {None} | set(record["defeated_remaining"])
            test.assertEqual(defeated, defeated_by_stage.get(stage, set()))
        test.assertFalse(record["iteration_limit_reached"])

    ties = [
        (frozenset(t["candidate_ids"]), t["selected"])
        for r in rounds
        for t in r["tie_breaks"]
        if t["type"] == "elimination"
    ]
    test.assertEqual(ties, droop_tie_breaks(DATA_DIR / "report" / stem, blt.names))

    end = rows[-1]
    test.assertEqual(end.round, "X")
    test.assertEqual(result["quota"], end.quota)
    test.assertEqual(set(result["elected"]), {i for i, s in end.states.items() if s == "E"})


def verify_tally_script() -> ModuleType:
    """The recount script an auditor runs (written independently of tally_meek)."""
    path = Path(__file__).resolve().parents[1] / "static" / "verify-tally.py"
    spec = importlib.util.spec_from_file_location("verify_tally_script", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def script_count(**election: Any) -> tuple[list[Record], Record]:
    """Count `tally_meek`'s input with the verify-tally.py counter: (records, result)."""
    manifest = {
        "number_of_seats": election["seats"],
        "candidates": [
            {"id": c["id"], "freeipa_username": c["name"], "tiebreak_uuid": c["tiebreak_uuid"]}
            for c in election["candidates"]
        ],
        "exclusion_groups": election.get("exclusion_groups") or [],
        "tally_rule": {"max_iterations": election.get("max_iterations", MEEK_DEFAULT_MAX_ITERATIONS)},
    }
    ballots = [{"ranking_candidate_ids": b["ranking"], "weight": b["weight"]} for b in election["ballots"]]
    counted = verify_tally_script().count(manifest, ballots)
    return counted["rounds"], counted["result"]


class DroopGoldenTests(SimpleTestCase):
    def test_tally_meek_reproduces_droop_meek_prf(self) -> None:
        for fixture in FIXTURES:
            blt = parse_blt(DATA_DIR / "blt" / f"{fixture}.blt")
            result = tally_meek(**blt.tally_input())
            assert_matches_droop(self, fixture, result["rounds"], result)

    def test_verify_tally_script_reproduces_droop_meek_prf(self) -> None:
        for fixture in FIXTURES:
            blt = parse_blt(DATA_DIR / "blt" / f"{fixture}.blt")
            rounds, result = script_count(**blt.tally_input())
            assert_matches_droop(self, fixture, rounds, result)


FOOD_NAMES = {10: "Orange", 11: "Pear", 12: "Strawberry", 13: "Cake", 14: "Chocolate", 15: "Hamburger", 16: "Chicken"}
FOOD_BALLOTS = [
    {"weight": 3, "ranking": [10, 11]},
    {"weight": 8, "ranking": [11, 12, 13]},
    {"weight": 1, "ranking": [12, 10, 11]},
    {"weight": 3, "ranking": [13, 14]},
    {"weight": 1, "ranking": [14, 13, 15]},
    {"weight": 4, "ranking": [15, 16]},
    {"weight": 3, "ranking": [16, 14, 15]},
]


def food_candidates(uuids: dict[int, str] | None = None) -> list[dict[str, object]]:
    return [
        {"id": i, "name": n, "tiebreak_uuid": (uuids or {}).get(i, f"00000000-0000-0000-0000-0000000000{i}")}
        for i, n in FOOD_NAMES.items()
    ]


NON_CONVERGING_BALLOTS = [
    [5, [4, 2, 11, 1, 6]], [5, [7, 8, 5, 4, 6, 10, 2]], [2, [2, 6, 3, 8, 9, 11, 7]],
    [2, [12, 10, 9, 4, 3, 6, 11, 8, 5, 7]], [2, [6, 12, 11, 2, 7, 10, 8, 1, 5, 4]], [2, [7, 9, 6, 1]],
    [1, [12]], [4, [6, 11]], [3, [11, 3, 1, 7]], [2, [9, 7, 8, 5, 11, 2, 6, 3, 10, 1]],
    [1, [10, 7, 11, 8, 1, 3, 9, 12, 5, 2, 6, 4]], [2, [11, 4, 10, 2, 5, 1, 7]], [3, [10, 6]],
    [4, [6, 1, 8, 4, 9, 7, 12, 10]], [2, [10, 3, 8, 11]], [5, [6, 12, 7, 5, 11, 4, 2, 9, 1, 8, 10, 3]],
    [1, [6, 3, 4, 5, 10]], [5, [4, 1, 3, 10, 8, 11, 9, 7, 2]], [4, [5, 6, 3]], [5, [1, 2, 11, 4, 5, 7, 6]],
    [4, [11, 5, 8, 1, 12, 9, 2, 3]], [3, [9, 8, 11, 2, 3, 5, 7]],
]  # fmt: skip


class WorkedExampleTests(SimpleTestCase):
    def test_food_election_elects_pear_hamburger_strawberry_with_the_lot_deciding_one_tie(self) -> None:
        result = tally_meek(ballots=FOOD_BALLOTS, candidates=food_candidates(), seats=3)
        rounds = result["rounds"]

        self.assertEqual(result["elected"], [11, 15, 12])
        self.assertEqual(result["quota"], "4.957317081")
        final = rounds[-1]
        self.assertEqual(final["retained_totals"]["12"], "5.097560960")
        self.assertEqual(final["retained_totals"]["11"], "5.365853680")
        self.assertEqual(final["retained_totals"]["15"], "5.365853682")
        self.assertEqual(final["retained_totals"]["13"], "4.000000000")
        self.assertEqual(result["eliminated"], [14, 10, 16])
        self.assertEqual(final["defeated_remaining"], [13])

        tie = stage_record(rounds, 3)["tie_breaks"][0]
        self.assertEqual(tie["type"], "elimination")
        self.assertEqual(tie["candidate_ids"], [10, 16])
        self.assertEqual(tie["votes"], {"10": "3.000000000", "16": "3.000000000"})
        self.assertEqual(tie["surplus"], "0.000000007")
        self.assertEqual(tie["selected"], 10)

    def test_reversing_the_lot_defeats_chicken_and_changes_no_winner(self) -> None:
        swapped = food_candidates({10: uuid_for(16), 16: uuid_for(10)})
        result = tally_meek(ballots=FOOD_BALLOTS, candidates=swapped, seats=3)

        self.assertEqual(set(result["elected"]), {11, 15, 12})
        self.assertEqual(result["eliminated"][:2], [14, 16])
        self.assertEqual(result["quota"], "4.867424289")

    def test_brief_084_election_that_never_converged_under_1_0_is_counted(self) -> None:
        result = tally_meek(
            ballots=[{"weight": w, "ranking": r} for w, r in NON_CONVERGING_BALLOTS],
            candidates=cands(*range(1, 13)),
            seats=6,
        )

        self.assertEqual(result["elected"], [6, 4, 11, 1, 7, 12])
        self.assertEqual(result["quota"], "8.723810911")
        final = result["rounds"][-1]["retained_totals"]
        self.assertEqual(
            {k: final[k] for k in ("1", "4", "6", "7", "11", "12", "10")},
            {
                "1": "8.755040636",
                "4": "8.752357217",
                "6": "8.742326818",
                "7": "8.750672986",
                "11": "8.746712308",
                "12": "8.731946661",
                "10": "8.587619750",
            },
        )
        self.assertLessEqual(max(r["stage_iteration"] for r in result["rounds"]), 40)
        self.assertFalse(any(r["iteration_limit_reached"] for r in result["rounds"]))

    def test_rounding_in_the_ninth_decimal_settles_what_exact_arithmetic_calls_a_tie(self) -> None:
        # Lundell and Hill's first example (4 ballots A>B, 2 ballots C; 2 seats). Exactly, B and C tie at 2; under the
        # reference rule A keeps 2.000000004, B gets 1.999999996 and loses to C without a tie. This is the accepted,
        # documented cost of the rule; `narrow_decisions` flags it.
        result = tally_meek(
            ballots=[{"weight": 4, "ranking": [1, 2]}, {"weight": 2, "ranking": [3]}],
            candidates=cands(1, 2, 3),
            seats=2,
        )

        self.assertEqual(result["elected"], [1, 3])
        record = stage_record(result["rounds"], 2)
        self.assertEqual(record["stage_iteration"], 2)
        self.assertEqual(
            {k: record["retained_totals"][k] for k in "123"},
            {"1": "2.000000004", "2": "1.999999996", "3": "2.000000000"},
        )
        self.assertEqual(record["total_surplus"], "0.000000003")
        self.assertEqual(record["eliminated"], 2)
        self.assertEqual(record["tie_breaks"], [])
        self.assertEqual(
            record["narrow_decisions"],
            [{"kind": "defeat", "candidate_id": 2, "next_candidate_id": 3, "margin": "0.000000004"}],
        )
        self.assertEqual(record["elected_to_fill_remaining_seats"], [3])

    def test_second_lundell_hill_example_is_a_window_tie_settled_by_the_lot(self) -> None:
        ballots = [
            {"weight": 6, "ranking": [1, 5]},
            {"weight": 4, "ranking": [2, 5]},
            {"weight": 7, "ranking": [3, 4, 6]},
            {"weight": 3, "ranking": [4, 6]},
        ]
        result = tally_meek(ballots=ballots, candidates=cands(1, 2, 3, 4, 5, 6), seats=5)

        tie = [t for r in result["rounds"] for t in r["tie_breaks"] if t["type"] == "elimination"][0]
        self.assertEqual(tie["candidate_ids"], [5, 6])
        self.assertEqual(tie["votes"], {"5": "3.333333328", "6": "3.333333317"})
        self.assertEqual(tie["selected"], 5)
        self.assertEqual(set(result["elected"]), {1, 2, 3, 4, 6})

        swapped = tally_meek(
            ballots=ballots, candidates=cands(1, 2, 3, 4, 5, 6, uuids={5: uuid_for(6), 6: uuid_for(5)}), seats=5
        )
        self.assertEqual(set(swapped["elected"]), {1, 2, 3, 4, 5})

    def test_iteration_safety_net_ends_the_round_and_is_recorded(self) -> None:
        result = tally_meek(ballots=FOOD_BALLOTS, candidates=food_candidates(), seats=3, max_iterations=2)

        self.assertEqual(set(result["elected"]), {11, 15, 12})
        limited = [r for r in result["rounds"] if r["iteration_limit_reached"]]
        self.assertEqual([(r["stage"], r["stage_iteration"], r["status"]) for r in limited], [(4, 2, "iteration_limit")])
        self.assertEqual(limited[0]["quota"], "5.377663353")
        self.assertEqual(limited[0]["total_surplus"], "0.161399154")
        self.assertEqual(limited[0]["eliminated"], 16)
        self.assertEqual(limited[0]["tie_breaks"], [])
        # A defeat taken where the surplus was still above omega is flagged, as close calls are.
        self.assertEqual(
            limited[0]["narrow_decisions"],
            [{"kind": "defeat_at_iteration_limit", "candidate_id": 16, "surplus": "0.161399154"}],
        )
        self.assertIn("0.161399154 votes of surplus were still to move", limited[0]["audit_text"])
        # Only rounds the limit ended carry it.
        self.assertFalse(
            [r for r in result["rounds"] if r not in limited and r["status"] != "iteration_limit"
             and any(d["kind"] == "defeat_at_iteration_limit" for d in r["narrow_decisions"])]
        )
        self.assertEqual(result["quota"], "4.961074704")
        # Stages 2 and 6 also reach iteration 2, but there the rule itself stops the round.
        self.assertEqual(stage_record(result["rounds"], 2)["status"], "omega")
        self.assertEqual(stage_record(result["rounds"], 6)["status"], "elected")

    def test_fewer_candidates_than_seats_gives_one_informational_record(self) -> None:
        result = tally_meek(ballots=bullets(c1=80, c2=20), candidates=cands(1, 2), seats=3)

        self.assertCountEqual(result["elected"], [1, 2])
        self.assertEqual(result["eliminated"], [])
        (record,) = result["rounds"]
        self.assertEqual((record["stage"], record["stage_iteration"], record["status"]), (0, 1, "complete"))
        self.assertTrue(record["count_complete"])
        self.assertEqual(record["total_surplus"], "0.000000000")


class RoundingTests(SimpleTestCase):
    # Two seats. A starts with 173 votes, 9 of which rank B next; B has 92 and C 96. A's surplus moves to B
    # until B passes the quota, a third of the votes: in iteration 10 by 6.2e-8 of a vote.
    CLOSE_CALL: dict[str, Any] = {
        "ballots": [
            {"weight": 9, "ranking": [1, 2]},
            {"weight": 164, "ranking": [1]},
            {"weight": 92, "ranking": [2]},
            {"weight": 96, "ranking": [3]},
        ],
        "candidates": cands(1, 2, 3),
        "seats": 2,
    }
    # All four votes are B's, so the quota only follows B's own votes down, to a third each iteration, until
    # rounding up in the ninth decimal makes the surplus grow again: the round ends as "stable".
    VANISHING_QUOTA: dict[str, Any] = {
        "ballots": [{"weight": 4, "ranking": [2]}],
        "candidates": cands(1, 2, 3),
        "seats": 2,
    }

    def test_an_election_by_less_than_a_millionth_of_a_vote_is_recorded(self) -> None:
        result = tally_meek(**self.CLOSE_CALL)

        self.assertEqual(result["elected"], [1, 2])
        (record,) = [r for r in result["rounds"] if r["narrow_decisions"]]
        self.assertEqual(record["iteration"], 10)
        self.assertEqual(record["narrow_decisions"], [{"kind": "election", "candidate_id": 2, "margin": "0.000000062"}])
        self.assertIn("was elected 0.000000062 of a vote above the quota", record["audit_text"])

    def test_a_surplus_that_stops_falling_ends_the_round(self) -> None:
        result = tally_meek(**self.VANISHING_QUOTA)

        last = result["rounds"][-1]
        self.assertEqual((last["status"], last["total_surplus"]), ("stable", "0.000050826"))
        self.assertEqual(last["eliminated"], 1)
        self.assertEqual(result["elected"], [2, 3])


class ExclusionGroupTests(SimpleTestCase):
    FOUR_SEAT_BALLOTS = [
        {"weight": 10, "ranking": [1, 2, 4]},
        {"weight": 1, "ranking": [2]},
        {"weight": 3, "ranking": [3]},
        {"weight": 2, "ranking": [4]},
    ]

    def test_caps_that_make_a_full_committee_impossible_leave_a_seat_vacant(self) -> None:
        result = tally_meek(
            ballots=self.FOUR_SEAT_BALLOTS, candidates=cands(1, 2, 3, 4), seats=4, exclusion_groups=[group("g", 1, 3, 4)]
        )

        self.assertEqual(set(result["elected"]), {1, 2, 4})
        self.assertEqual(result["forced_excluded"], [3])
        # Nobody is left for step C to seat, and the explanation must still say a seat stayed empty.
        self.assertIn("1 seat remains vacant", result["rounds"][-1]["audit_text"])

    def test_an_unranked_candidate_does_not_change_who_wins_a_capped_contest(self) -> None:
        result = tally_meek(
            ballots=self.FOUR_SEAT_BALLOTS,
            candidates=cands(1, 2, 3, 4, 5),
            seats=4,
            exclusion_groups=[group("g", 1, 3, 4)],
        )

        self.assertEqual(set(result["elected"]), {1, 2, 4, 5})

    def test_the_higher_vote_is_elected_first_and_the_other_reacher_is_doomed(self) -> None:
        ballots = [{"weight": 4, "ranking": [1, 2, 3]}, {"weight": 3, "ranking": [2, 1, 3]}]
        result = tally_meek(
            ballots=ballots, candidates=cands(1, 2, 3), seats=2, exclusion_groups=[group("g", 1, 1, 2)]
        )

        first = result["rounds"][0]
        self.assertEqual(first["quota_reached"], [1, 2])
        self.assertEqual(first["elected"][0], 1)
        self.assertEqual([f["candidate_id"] for f in first["forced_exclusions"]], [2])
        self.assertEqual(first["forced_exclusions"][0]["triggered_by"], 1)
        self.assertEqual(first["tie_breaks"], [])
        self.assertEqual(result["elected"], [1, 3])

    def test_exactly_equal_votes_elect_the_higher_uuid_and_record_the_order(self) -> None:
        ballots = [{"weight": 3, "ranking": [1, 2, 3]}, {"weight": 3, "ranking": [2, 1, 3]}]
        result = tally_meek(
            ballots=ballots, candidates=cands(1, 2, 3), seats=2, exclusion_groups=[group("g", 1, 1, 2)]
        )

        first = result["rounds"][0]
        self.assertEqual(first["quota_reached"], [2, 1])
        self.assertEqual(result["elected"][0], 2)
        (tie,) = first["tie_breaks"]
        self.assertEqual(tie["type"], "election_order")
        self.assertEqual(tie["candidate_ids"], [1, 2])
        self.assertEqual(tie["ordered"], [2, 1])
        self.assertEqual(tie["reason"], "exclusion_group")

    def test_random_disjoint_groups_never_exceed_their_caps_and_finish(self) -> None:
        rng = random.Random(20261220)
        for _ in range(300):
            n = rng.randint(4, 9)
            seats = rng.randint(2, min(5, n - 1))
            ids = list(range(1, n + 1))
            ballots = [
                {"weight": rng.randint(1, 4), "ranking": rng.sample(ids, rng.randint(1, n))}
                for _ in range(rng.randint(10, 60))
            ]
            pool = rng.sample(ids, n)
            groups, start = [], 0
            for i in range(rng.randint(0, 2)):
                size = rng.randint(2, min(4, n - start - 1)) if n - start > 2 else 0
                if size:
                    groups.append(group(f"g{i}", rng.randint(1, min(2, seats)), *pool[start : start + size]))
                    start += size

            result = tally_meek(ballots=ballots, candidates=cands(*ids), seats=seats, exclusion_groups=groups)

            elected = result["elected"]
            self.assertEqual(len(elected), len(set(elected)))
            self.assertLessEqual(len(elected), seats)
            for g in groups:
                self.assertLessEqual(len(set(elected) & set(g["candidate_ids"])), g["max_elected"], (ballots, groups))
            self.assertFalse(any(r["iteration_limit_reached"] for r in result["rounds"]))

    def test_a_cap_that_never_binds_counts_exactly_like_no_groups(self) -> None:
        rng = random.Random(7)
        for _ in range(60):
            n = rng.randint(4, 8)
            seats = rng.randint(2, n - 1)
            ids = list(range(1, n + 1))
            ballots = [
                {"weight": rng.randint(1, 3), "ranking": rng.sample(ids, rng.randint(1, n))}
                for _ in range(rng.randint(8, 40))
            ]
            plain = tally_meek(ballots=ballots, candidates=cands(*ids), seats=seats)
            capped = tally_meek(
                ballots=ballots, candidates=cands(*ids), seats=seats, exclusion_groups=[group("g", seats, *ids)]
            )
            # Filling the last seat fills the group, which dooms what is left of it; everything counted is the same.
            numbers = ("quota", "retained_totals", "retention_factors", "status", "total_surplus", "elected")
            self.assertEqual(
                [{k: r[k] for k in numbers} for r in plain["rounds"]],
                [{k: r[k] for k in numbers} for r in capped["rounds"]],
            )
            self.assertEqual(plain["eliminated"], capped["eliminated"])
            self.assertEqual(plain["elected"], capped["elected"])


class ValidationTests(SimpleTestCase):
    def test_a_candidate_in_two_groups_is_refused_and_named(self) -> None:
        with self.assertRaisesRegex(ValueError, "candidate 1"):
            tally_meek(
                ballots=bullets(c1=5, c2=3, c3=3),
                candidates=cands(1, 2, 3),
                seats=2,
                exclusion_groups=[group("a", 1, 1, 2), group("b", 1, 1, 3)],
            )

    def test_a_cap_of_zero_is_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "at least 1"):
            tally_meek(
                ballots=bullets(c1=5, c2=3),
                candidates=cands(1, 2),
                seats=1,
                exclusion_groups=[group("a", 0, 1)],
            )

    def test_duplicate_tiebreak_uuids_are_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "tiebreak_uuid"):
            tally_meek(
                ballots=bullets(c1=5),
                candidates=cands(1, 2, uuids={2: uuid_for(1)}),
                seats=1,
            )

    def test_a_ranking_is_read_up_to_its_first_invalid_entry_and_flagged(self) -> None:
        ballots = [
            {"weight": 2, "ranking": [1, 1_000_001, 2]},
            {"weight": 1, "ranking": [1, 2, 1]},
            {"weight": 1, "ranking": [2, 1]},
            {"weight": 1, "ranking": "not a list"},
        ]
        result = tally_meek(ballots=ballots, candidates=cands(1, 2), seats=1)

        self.assertEqual(result["truncated_ballots"], [0, 1, 3])
        first = result["rounds"][0]
        self.assertEqual(first["retained_totals"], {"1": "3.000000000", "2": "1.000000000"})


class PropertyTests(SimpleTestCase):
    def random_election(self, rng: random.Random) -> dict[str, Any]:
        n = rng.randint(4, 8)
        ids = list(range(1, n + 1))
        return {
            "ballots": [
                {"weight": rng.randint(1, 4), "ranking": rng.sample(ids, rng.randint(1, n))}
                for _ in range(rng.randint(6, 30))
            ],
            "candidates": cands(*ids),
            "seats": rng.randint(2, n - 1),
            "exclusion_groups": [group("g", 1, *ids[:2]), group("h", 2, *ids[2:5])] if rng.random() < 0.5 else [],
        }

    def count(self, election: dict[str, Any]) -> tuple[list[Record], Record]:
        result = tally_meek(**election)
        return strip_prose(result["rounds"]), {k: v for k, v in result.items() if k != "rounds"}

    def test_tally_meek_and_the_independent_verify_script_publish_the_same_records(self) -> None:
        # Uncapped counts are pinned to Droop; the caps (G1-G4) have no outside reference, so the two
        # independent implementations are held against each other there.
        script = verify_tally_script()
        rng = random.Random(13)
        elections = [self.random_election(rng) for _ in range(150)]
        elections.append({"ballots": FOOD_BALLOTS, "candidates": food_candidates(), "seats": 3, "max_iterations": 2})
        elections.append(
            {
                "ballots": ExclusionGroupTests.FOUR_SEAT_BALLOTS,
                "candidates": cands(1, 2, 3, 4, 5),
                "seats": 4,
                "exclusion_groups": [group("g", 1, 3, 4)],
            }
        )
        elections += [RoundingTests.CLOSE_CALL, RoundingTests.VANISHING_QUOTA]
        # Everyone fits: nothing is iterated.
        elections.append({"ballots": bullets(c1=80, c2=20), "candidates": cands(1, 2), "seats": 3})
        flagged = 0
        for election in elections:
            result = tally_meek(**election)
            rounds, script_result = script_count(**election)
            flagged += sum(d["kind"] == "defeat_at_iteration_limit" for r in rounds for d in r["narrow_decisions"])
            self.assertEqual(len(rounds), len(result["rounds"]))
            for expected, published in zip(rounds, result["rounds"], strict=True):
                self.assertEqual(script.compare_record(expected, published), [], election)
            for key in ("quota", "elected", "eliminated", "forced_excluded", "truncated_ballots"):
                self.assertEqual(script_result[key], result[key], (key, election))
        # The forced iteration-limit election must have exercised the flag in the script as well.
        self.assertGreaterEqual(flagged, 1)

    def test_the_count_does_not_depend_on_ballot_candidate_or_member_order(self) -> None:
        rng = random.Random(11)
        for _ in range(60):
            election = self.random_election(rng)
            shuffled = {
                **election,
                "ballots": rng.sample(election["ballots"], len(election["ballots"])),
                "candidates": rng.sample(election["candidates"], len(election["candidates"])),
                "exclusion_groups": [
                    {**g, "candidate_ids": rng.sample(g["candidate_ids"], len(g["candidate_ids"]))}
                    for g in election["exclusion_groups"]
                ],
            }
            self.assertEqual(self.count(election), self.count(shuffled))

    def test_a_ballot_weight_counts_exactly_as_that_many_identical_ballots(self) -> None:
        rng = random.Random(12)
        for _ in range(40):
            election = self.random_election(rng)
            unit: list[dict[str, object]] = [
                {"weight": 1, "ranking": b["ranking"]} for b in election["ballots"] for _ in range(b["weight"])
            ]
            merged: dict[tuple[int, ...], int] = {}
            for b in election["ballots"]:
                merged[tuple(b["ranking"])] = merged.get(tuple(b["ranking"]), 0) + b["weight"]
            as_merged = [{"weight": w, "ranking": list(r)} for r, w in merged.items()]
            expected = self.count(election)
            self.assertEqual(expected, self.count({**election, "ballots": unit}))
            self.assertEqual(expected, self.count({**election, "ballots": as_merged}))
