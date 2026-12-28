
import uuid
from itertools import pairwise

from django.test import TestCase


class STVTallyTests(TestCase):
    def test_two_candidates_level_for_one_seat_are_separated_by_the_lot(self) -> None:
        from core.elections_meek import tally_meek

        # Each holds exactly half the votes. The quota sits one unit above the exact share, so
        # neither reaches it and more candidates than seats can never be elected at once.
        candidates = [
            {"id": 1, "name": "A", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000001")},
            {"id": 2, "name": "B", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000002")},
        ]
        ballots = [
            {"weight": 1, "ranking": [1]},
            {"weight": 1, "ranking": [2]},
        ]

        result = tally_meek(ballots=ballots, candidates=candidates, seats=1)

        # The quota is 1.000000001, so a vote of exactly 1 does not reach it: the tie is settled by
        # the lot in a single record, and the survivor is seated by step C.
        (r0,) = result["rounds"]
        self.assertEqual(r0["quota_reached"], [])
        self.assertEqual(r0["eliminated"], 1)
        self.assertEqual(r0["elected"], [2])
        self.assertEqual(r0["elected_to_fill_remaining_seats"], [2])
        self.assertEqual(len(result["elected"]), 1)

    def test_a_round_that_stops_on_omega_is_not_a_complete_count(self) -> None:
        from core.elections_meek import tally_meek

        # 3 candidates, 1 seat, each has 1 first preference. Quota is 3 / 2 = 1.5, so nobody reaches
        # it; the surplus is 0 (below omega) and the round stops, but the count is not complete.
        candidates = [
            {"id": 1, "name": "A", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000001")},
            {"id": 2, "name": "B", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000002")},
            {"id": 3, "name": "C", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000003")},
        ]
        ballots = [
            {"weight": 1, "ranking": [1]},
            {"weight": 1, "ranking": [2]},
            {"weight": 1, "ranking": [3]},
        ]

        result = tally_meek(ballots=ballots, candidates=candidates, seats=1)
        rounds = list(result.get("rounds") or [])
        self.assertGreaterEqual(len(rounds), 2)

        r0 = rounds[0]
        self.assertEqual(r0["status"], "omega")
        self.assertFalse(r0["count_complete"])

        # Guardrail: if count_complete is false, do not claim finality.
        self.assertNotIn("count is complete", r0["audit_text"])
        self.assertNotIn("count complete", r0["summary_text"])

    def test_tie_break_uses_lowest_tiebreak_uuid(self) -> None:
        from core.elections_meek import tally_meek

        # A and B are tied for elimination; A has lower tiebreak UUID so should be eliminated.
        candidates = [
            {"id": 10, "name": "A", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000010")},
            {"id": 11, "name": "B", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000011")},
            {"id": 12, "name": "C", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000012")},
        ]
        ballots = [
            # Exhausted ballots (no subsequent preferences) force elimination among tied zero-support candidates.
            {"weight": 1, "ranking": [12]},
            {"weight": 1, "ranking": [12]},
        ]

        result = tally_meek(ballots=ballots, candidates=candidates, seats=1)

        self.assertEqual(result["elected"], [12])
        # The tie-break only matters if we have to eliminate; force it by requesting 2 seats.
        result2 = tally_meek(ballots=ballots, candidates=candidates, seats=2)
        self.assertIn(result2["eliminated"][0], {10, 11})
        self.assertEqual(result2["eliminated"][0], 10)

        elimination_rounds = [r for r in result2["rounds"] if r["eliminated"] is not None]
        self.assertGreaterEqual(len(elimination_rounds), 1)
        audit_text = elimination_rounds[0]["audit_text"]
        self.assertIn("Candidates A and B were tied for elimination", audit_text)
        self.assertIn("A, with the lowest identifier, was eliminated", audit_text)

    def test_tie_explanations_say_what_tied_means(self) -> None:
        from core.elections_meek import tally_meek

        candidates = [
            {"id": 1, "name": "A", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000001")},
            {"id": 2, "name": "B", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000002")},
        ]
        ballots = [{"weight": 1, "ranking": [1]}, {"weight": 1, "ranking": [2]}]

        result = tally_meek(ballots=ballots, candidates=candidates, seats=1)

        tie_texts = [r["audit_text"] for r in result["rounds"] if "were tied" in r["audit_text"]]
        self.assertTrue(tie_texts)
        for tie_text in tie_texts:
            self.assertIn("within the remaining surplus", tie_text)
            self.assertIn("lot drawn when the election started", tie_text)

    def test_exclusion_group_quota_reached_explanation_is_not_confusing(self) -> None:
        from core.elections_meek import tally_meek

        # A and B both exceed quota immediately, but exclusion group allows only one of them.
        candidates = [
            {"id": 1, "name": "A", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000001")},
            {"id": 2, "name": "B", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000002")},
            {"id": 3, "name": "C", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000003")},
        ]
        ballots = [
            {"weight": 1, "ranking": [1, 2, 3]},
            {"weight": 1, "ranking": [1, 2, 3]},
            {"weight": 1, "ranking": [1, 2, 3]},
            {"weight": 1, "ranking": [2, 1, 3]},
            {"weight": 1, "ranking": [2, 1, 3]},
            {"weight": 1, "ranking": [2, 1, 3]},
        ]
        exclusion_groups = [
            {
                "public_id": "incompat",
                "name": "Incompatibles",
                "max_elected": 1,
                "candidate_ids": [1, 2],
            }
        ]

        result = tally_meek(
            ballots=ballots,
            candidates=candidates,
            seats=2,
            exclusion_groups=exclusion_groups,
        )

        forced = set(result.get("forced_excluded") or [])
        self.assertEqual(forced & {1, 2}, forced)

        rounds = result.get("rounds") or []
        self.assertGreaterEqual(len(rounds), 1)
        forced_rounds = [r for r in rounds if isinstance(r, dict) and list(r.get("forced_exclusions") or [])]
        self.assertGreaterEqual(len(forced_rounds), 1)
        first_forced_round = forced_rounds[0]

        audit_text = first_forced_round["audit_text"]
        # Both reach the quota with exactly equal votes, so the lot decides the order of election.
        self.assertIn("reached the quota", audit_text)
        self.assertIn("exactly equal votes", audit_text)
        self.assertIn("could not be elected", audit_text)
        self.assertIn("Incompatibles", audit_text)
        self.assertIn("rule-based and not a vote comparison", audit_text)

    def test_meek_vacant_seats_does_not_emit_extra_empty_round(self) -> None:
        from core.elections_meek import tally_meek

        # Regression: When the count becomes complete due to a vacancy (no eligible candidates
        # remain but seats are still open), the tally should stop cleanly and not emit a
        # redundant additional round with no actions.
        candidates = [
            {"id": 10, "name": "A", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000010")},
            {"id": 11, "name": "B", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000011")},
            {"id": 12, "name": "C", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000012")},
            {"id": 13, "name": "D", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000013")},
        ]
        ballots = [
            {"weight": 1, "ranking": [10, 12]},
            {"weight": 1, "ranking": [11, 10]},
            {"weight": 1, "ranking": [12, 11]},
            {"weight": 1, "ranking": [11, 12, 10]},
            {"weight": 5, "ranking": [11, 10]},
            {"weight": 2, "ranking": [12, 11, 10]},
            {"weight": 5, "ranking": [10, 12, 11]},
        ]
        exclusion_groups = [
            {
                "public_id": "incompat",
                "name": "Incompatibles",
                "max_elected": 1,
                "candidate_ids": [10, 13],
            }
        ]

        result = tally_meek(ballots=ballots, candidates=candidates, seats=4, exclusion_groups=exclusion_groups)
        rounds = list(result.get("rounds") or [])

        # Round 1: A/B elected, D excluded, and C (fewer candidates than seats) elected too, so
        # no eligible candidates remain and 1 seat is vacant. Nothing is left for a second round.
        self.assertEqual(len(rounds), 1)

        last = rounds[-1]
        self.assertTrue(bool(last.get("count_complete")))
        self.assertEqual(list(last.get("eligible_candidates") or []), [])
        self.assertIn("seat remains vacant", str(last.get("audit_text") or ""))


def _meek_candidates(*ids: int) -> list[dict[str, object]]:
    return [{"id": i, "name": f"C{i}", "tiebreak_uuid": f"00000000-0000-0000-0000-{i:012d}"} for i in ids]


def _bullet_ballots(**votes_by_candidate: int) -> list[dict[str, object]]:
    return [
        {"weight": 1, "ranking": [int(name.removeprefix("c"))]} for name, n in votes_by_candidate.items() for _ in range(n)
    ]


class MeekExclusionGroupCapTests(TestCase):
    def test_step_c_seats_only_the_candidate_the_group_cap_still_allows(self) -> None:
        from core.elections_meek import tally_meek

        # 2 and 3 share a seat. Once 2 reaches the quota 3 is removed, and 4 is the only hopeful left
        # for the third seat: step C must seat 4, never both 2 and 3.
        groups = [{"public_id": "g", "name": "G", "max_elected": 1, "candidate_ids": [2, 3]}]
        result = tally_meek(
            ballots=_bullet_ballots(c1=10, c2=4, c3=3, c4=2),
            candidates=_meek_candidates(1, 2, 3, 4),
            seats=3,
            exclusion_groups=groups,
        )

        self.assertEqual(result["elected"], [1, 2, 4])
        self.assertIn(3, result["forced_excluded"])
        for r in result["rounds"]:
            self.assertLessEqual(len({2, 3} & set(r["elected_to_fill_remaining_seats"])), 1)

    def test_elimination_skips_candidate_needed_to_fill_seats_under_caps(self) -> None:
        from core.elections_meek import tally_meek

        # 2 is the weakest hopeful, but 3-6 share one seat, so eliminating 2 would leave a seat
        # that nobody can fill. 2 must be protected from elimination and end up elected.
        groups = [{"public_id": "g", "name": "G", "max_elected": 1, "candidate_ids": [3, 4, 5, 6]}]
        result = tally_meek(
            ballots=_bullet_ballots(c1=24, c2=8, c3=17, c4=17, c5=17, c6=17),
            candidates=_meek_candidates(1, 2, 3, 4, 5, 6),
            seats=4,
            exclusion_groups=groups,
        )

        self.assertIn(2, result["elected"])
        self.assertEqual(len(result["elected"]), 3)
        self.assertNotIn(2, result["eliminated"])
        self.assertEqual(len({3, 4, 5, 6} & set(result["elected"])), 1)
        protected_rounds = [r for r in result["rounds"] if r["elimination_protected"]]
        self.assertTrue(protected_rounds)
        self.assertIn("could not be eliminated", protected_rounds[0]["audit_text"])

    def test_defeat_explanation_does_not_call_the_defeated_candidate_lowest_past_a_guarded_one(self) -> None:
        from core.elections_meek import tally_meek

        # 2 holds the fewest votes but is guarded, so 6 is defeated first without a tie.
        groups = [{"public_id": "g", "name": "G", "max_elected": 1, "candidate_ids": [3, 4, 5, 6]}]
        result = tally_meek(
            ballots=_bullet_ballots(c1=24, c2=8, c3=17, c4=16, c5=15, c6=14),
            candidates=_meek_candidates(1, 2, 3, 4, 5, 6),
            seats=4,
            exclusion_groups=groups,
        )

        first_defeat = next(r for r in result["rounds"] if r["eliminated"] is not None)
        self.assertEqual(first_defeat["eliminated"], 6)
        self.assertEqual(first_defeat["elimination_protected"], [2])
        self.assertIn("had the lowest vote (14.000000000) among the candidates who could be eliminated", first_defeat["audit_text"])


class MeekFewerCandidatesThanSeatsTests(TestCase):
    def test_zero_ballots_elect_every_candidate_when_there_are_fewer_than_seats(self) -> None:
        from core.elections_meek import tally_meek

        result = tally_meek(ballots=[], candidates=_meek_candidates(1, 2), seats=3)

        self.assertCountEqual(result["elected"], [1, 2])
        self.assertEqual(result["eliminated"], [])

    def test_group_cap_still_holds_when_there_are_fewer_candidates_than_seats(self) -> None:
        from core.elections_meek import tally_meek

        groups = [{"public_id": "g", "name": "G", "max_elected": 1, "candidate_ids": [2, 3]}]
        result = tally_meek(
            ballots=_bullet_ballots(c1=10, c2=4),
            candidates=_meek_candidates(1, 2, 3),
            seats=4,
            exclusion_groups=groups,
        )

        self.assertEqual(result["elected"], [1, 2])
        self.assertEqual(result["forced_excluded"], [3])


class MeekStoppingRuleAndQuotaTests(TestCase):
    # Ballots whose weights keep cycling at the last digits: the stopping rule must accept them as
    # converged, or the tally raises "Meek STV did not converge within max_iterations" and the
    # election could never be tallied.
    NON_CONVERGING_BALLOTS = [
        [5, [4, 2, 11, 1, 6]], [5, [7, 8, 5, 4, 6, 10, 2]], [2, [2, 6, 3, 8, 9, 11, 7]],
        [2, [12, 10, 9, 4, 3, 6, 11, 8, 5, 7]], [2, [6, 12, 11, 2, 7, 10, 8, 1, 5, 4]], [2, [7, 9, 6, 1]],
        [1, [12]], [4, [6, 11]], [3, [11, 3, 1, 7]], [2, [9, 7, 8, 5, 11, 2, 6, 3, 10, 1]],
        [1, [10, 7, 11, 8, 1, 3, 9, 12, 5, 2, 6, 4]], [2, [11, 4, 10, 2, 5, 1, 7]], [3, [10, 6]],
        [4, [6, 1, 8, 4, 9, 7, 12, 10]], [2, [10, 3, 8, 11]], [5, [6, 12, 7, 5, 11, 4, 2, 9, 1, 8, 10, 3]],
        [1, [6, 3, 4, 5, 10]], [5, [4, 1, 3, 10, 8, 11, 9, 7, 2]], [4, [5, 6, 3]], [5, [1, 2, 11, 4, 5, 7, 6]],
        [4, [11, 5, 8, 1, 12, 9, 2, 3]], [3, [9, 8, 11, 2, 3, 5, 7]],
    ]  # fmt: skip

    def test_quota_is_recomputed_as_ballots_exhaust(self) -> None:
        from core.elections_meek import tally_meek

        # 2 of the 10 ballots rank nobody, so they cannot count towards the quota: 8 / (2 + 1).
        ballots = [*_bullet_ballots(c1=3, c2=3, c3=2), {"weight": 2, "ranking": []}]
        result = tally_meek(ballots=ballots, candidates=_meek_candidates(1, 2, 3), seats=2)

        self.assertEqual(result["rounds"][0]["quota"], "2.666666667")
        self.assertCountEqual(result["rounds"][0]["elected"], [1, 2])
        self.assertCountEqual(result["elected"], [1, 2])

class MeekTieBreakEndToEndTests(TestCase):
    @staticmethod
    def _numbered_candidates(count: int) -> list[dict[str, object]]:
        return [
            {"id": i, "name": f"C{i}", "tiebreak_uuid": f"00000000-0000-0000-0000-{i:012d}"}
            for i in range(1, count + 1)
        ]

    def test_totals_one_vote_apart_are_not_a_tie(self) -> None:
        from core.elections_meek import tally_meek

        ballots = [{"weight": 1, "ranking": [1, 2]}] * 5 + [{"weight": 6, "ranking": [1, 3]}] + [{"weight": 1, "ranking": [1]}] * 3

        result = tally_meek(ballots=ballots, candidates=self._numbered_candidates(3), seats=2)

        self.assertEqual(result["elected"], [1, 3])
        self.assertEqual([tb for r in result["rounds"] for tb in r["tie_breaks"]], [])

class MeekCommentaryTests(TestCase):
    """The per-iteration prose says why each step happened, in the order it happened."""

    SAMPLE = (
        2,
        [
            (5, ["alice", "bob"]),
            (2, ["bob", "alice"]),
            (3, ["carol", "dave"]),
            (2, ["dave", "carol"]),
            (1, ["bob", "carol"]),
        ],
    )

    def _count(
        self,
        seats: int,
        ballots: list[tuple[int, list[str]]],
        names: str | None = None,
        **options: object,
    ) -> list[dict[str, object]]:
        from core.elections_meek import tally_meek

        order = names.split() if names else list(dict.fromkeys(name for _w, ranking in ballots for name in ranking))
        ids = {name: index for index, name in enumerate(order, start=1)}
        candidates = [
            {"id": ids[name], "name": name, "tiebreak_uuid": f"00000000-0000-0000-0000-{ids[name]:012d}"}
            for name in order
        ]
        ballot_rows = [{"weight": weight, "ranking": [ids[name] for name in ranking]} for weight, ranking in ballots]
        return tally_meek(ballots=ballot_rows, candidates=candidates, seats=seats, **options)["rounds"]

    def _all_texts(self) -> list[str]:
        scenarios = [
            self.SAMPLE,
            (2, [(4, ["ann", "ben"]), (3, ["ben", "ann"]), (3, ["cy", "ben"]), (2, ["di", "cy"])]),
            (3, [(6, ["a", "b"]), (3, ["b"]), (2, ["c"]), (1, ["d", "c"])]),
            (2, [(10, ["a"]), (4, ["b"]), (3, ["c"]), (2, ["d"]), (1, [])]),
            (2, [(4, ["a", "b"]), (2, ["c"])]),
            (3, [(3, ["a"]), (1, ["b"])]),
        ]
        return [r["audit_text"] for seats, ballots in scenarios for r in self._count(seats, ballots)]

    def test_the_sample_count_explains_the_quota_the_transfer_and_where_the_votes_went(self) -> None:
        r1, r2, r3, r4 = (r["audit_text"] for r in self._count(*self.SAMPLE))

        self.assertIn("divided by 3 (one more than the 2 seats to fill)", r1)
        self.assertIn("no more than 2 can reach it", r1)
        self.assertIn("Candidate alice reached the quota (4.333333334) with 5.000000000 votes and was elected.", r1)
        self.assertIn("1 of 2 seats is now filled", r1)
        self.assertIn("(the surplus: 0.666666666 for alice)", r1)
        # The rule starts a new stage after an election without adjusting factors (PRF B.2.e), so r2 repeats r1.
        self.assertIn(
            "After an election the count starts a new stage without adjusting any retention factor, "
            "so this iteration repeats the previous count.",
            r2,
        )
        self.assertIn("the transfer of surplus continues in the next iteration", r2)
        self.assertIn(
            "To pass on the surplus, alice now keeps 0.866666667 of every vote received (it was 1.000000000); "
            "the rest of each vote moves on to the next choice on its ballot.",
            r3,
        )
        # Losses are listed with gains, so the reader sees the votes move from alice to bob.
        self.assertIn("Change in votes: bob +0.666666665 and alice -0.666666665.", r3)
        self.assertLess(r3.index("the transfer of surplus is finished"), r3.index("was eliminated"))
        self.assertIn("Candidate dave had the lowest vote (2.000000000) and was eliminated.", r3)
        self.assertIn("Change in votes: carol +2.000000000 and dave -2.000000000.", r4)
        self.assertIn("2 of 2 seats are now filled", r4)
        self.assertIn("so the remaining candidate, bob, was eliminated", r4)
        # The public prose uses one word for leaving the count; the rule's "defeat" stays in the runbook quote.
        self.assertFalse(any("defeat" in text for text in (r1, r2, r3, r4)))
        self.assertIn("The count is complete: 2 of 2 seats are filled.", r4)

    def test_only_the_first_record_explains_the_quota(self) -> None:
        texts = [r["audit_text"] for r in self._count(*self.SAMPLE)]

        self.assertEqual(["smallest number" in text for text in texts], [True, False, False, False])

    def test_summary_lines_name_what_each_iteration_did(self) -> None:
        summaries = [r["summary_text"] for r in self._count(*self.SAMPLE)]

        self.assertEqual(
            summaries,
            [
                "Iteration 1 (stage 1): elected alice.",
                "Iteration 2 (stage 2): transferring surplus, 0.666666666 still to move.",
                "Iteration 3 (stage 2): eliminated dave.",
                "Iteration 4 (stage 3): elected carol; eliminated bob; count complete.",
            ],
        )

    def test_a_count_with_no_early_winner_says_there_is_no_surplus_and_how_the_quota_moved(self) -> None:
        rounds = self._count(2, [(4, ["ann", "ben"]), (3, ["ben", "ann"]), (3, ["cy", "ben"]), (2, ["di", "cy"])])
        texts = [r["audit_text"] for r in rounds]

        self.assertIn("no one is elected yet, so there is no surplus to transfer", texts[0])
        self.assertIn("Candidate di had the lowest vote", texts[0])
        self.assertIn("the quota is now 3.866666668 (it was 4.000000001)", texts[3])
        self.assertIn("0.399999998 votes had no next choice and left the count", texts[3])

    def test_a_later_election_does_not_repeat_the_general_explanation_of_surplus(self) -> None:
        rounds = self._count(3, [(6, ["a", "b"]), (3, ["b"]), (2, ["c"]), (1, ["d", "c"])])

        later = [r["audit_text"] for r in rounds if r["elected"] and r["stage"] > 1 and not r["count_complete"]]
        self.assertTrue(later)
        self.assertIn("as before", later[0])
        self.assertNotIn("An elected candidate needs only the quota", later[0])

    def test_ballots_that_rank_nobody_are_reported_as_taking_no_part(self) -> None:
        rounds = self._count(2, [(10, ["a"]), (4, ["b"]), (3, ["c"]), (2, ["d"]), (1, [])])

        self.assertIn("1.000000000 are on ballots that rank no candidate", rounds[0]["audit_text"])

    def test_an_exact_fill_is_explained_and_the_closing_defeat_moves_no_votes(self) -> None:
        rounds = self._count(2, [(4, ["a", "b"]), (2, ["c"])])

        last = rounds[-1]["audit_text"]
        self.assertIn("exactly fills the remaining seat", last)
        self.assertNotIn("move to the next choice", last)

    def test_too_few_candidates_need_no_transfer_and_leave_the_seat_vacant(self) -> None:
        (record,) = self._count(3, [(3, ["a"]), (1, ["b"])])

        text = record["audit_text"]
        self.assertIn("No votes need to be transferred in this count", text)
        self.assertIn("Only 2 candidates are left for the 3 seats still open", text)
        self.assertIn("1 seat remains vacant", text)

    def test_a_group_limit_is_named_in_the_text_and_the_summary(self) -> None:
        rounds = self._count(
            2,
            [(3, ["a", "b", "c"]), (3, ["b", "a", "c"])],
            exclusion_groups=[{"public_id": "g", "name": "Incompatibles", "max_elected": 1, "candidate_ids": [1, 2]}],
        )

        forced = next(r for r in rounds if r["forced_exclusions"])
        self.assertIn("limits how many of its candidates can be elected", forced["audit_text"])
        self.assertRegex(forced["audit_text"], r"so [ab] could not be elected and was eliminated\.")
        self.assertRegex(forced["summary_text"], r"eliminated [ab] \(group limit\)")

    def test_an_iteration_limit_says_how_much_surplus_was_still_to_move(self) -> None:
        ballots = [(w, [f"c{n}" for n in ranking]) for w, ranking in MeekStoppingRuleAndQuotaTests.NON_CONVERGING_BALLOTS]
        rounds = self._count(
            6, ballots, names=" ".join(f"c{n}" for n in range(1, 13)), max_iterations=3
        )

        limited = next(r for r in rounds if r["status"] == "iteration_limit")
        self.assertIn(f"while {limited['total_surplus']} votes of surplus were still to move", limited["audit_text"])
        # Three elected candidates' shares changed in this iteration; each is given with its previous value.
        self.assertIn("the elected candidates now keep these shares of every vote they receive: c4 0.936610345 (it was 0.957142858)", limited["audit_text"])

    def test_a_recalculation_that_changes_no_factor_says_the_count_repeats(self) -> None:
        # c's surplus is too small a share of its 100,002 votes to move its retention factor at nine decimals.
        rounds = self._count(2, [(1, ["a", "c"]), (1, ["b", "c"]), (100000, ["c"])], names="a b c")

        unchanged = [
            r["audit_text"]
            for previous, r in pairwise(rounds)
            if previous["status"] == "iterate" and r["retention_factors"] == previous["retention_factors"]
        ]
        self.assertTrue(unchanged)
        self.assertIn(
            "The retention factors were recalculated to pass on the surplus, but at nine decimal places no factor "
            "changed, so this iteration repeats the previous count.",
            unchanged[0],
        )
        self.assertNotIn("Change in votes", unchanged[0])

    def test_no_paragraph_starts_in_lower_case_and_no_text_prints_none_or_an_exponent(self) -> None:
        for text in self._all_texts():
            for paragraph in text.strip().split("\n\n"):
                self.assertFalse(paragraph[0].islower(), paragraph)
            self.assertNotIn("E-", text)
            self.assertNotIn("none", text)
            self.assertNotIn("keep factor", text.lower())
