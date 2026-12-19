
import datetime
import uuid
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from core.tests.utils_test_data import FAR_FUTURE, ensure_core_categories, ensure_email_templates, seed_row


class STVTallyTests(TestCase):
    def test_wikipedia_example(self) -> None:
        from core.elections_meek import tally_meek

        # Replicating the example from Wikipedia:
        # https://en.wikipedia.org/wiki/Single_transferable_vote#Example_for_a_non-partisan_election
        candidates = [
            {"id": 10, "name": "Orange", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000010")},
            {"id": 11, "name": "Pear", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000011")},
            {"id": 12, "name": "Strawberry", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000012")},
            {"id": 13, "name": "Cake", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000013")},
            {"id": 14, "name": "Chocolate", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000014")},
            {"id": 15, "name": "Hamburger", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000015")},
            {"id": 16, "name": "Chicken", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000016")},
        ]
        ballots = [
            {"weight": 3, "ranking": [10, 11]},
            {"weight": 8, "ranking": [11, 12, 13]},
            {"weight": 1, "ranking": [12, 10, 11]},
            {"weight": 3, "ranking": [13, 14]},
            {"weight": 1, "ranking": [14, 13, 15]},
            {"weight": 4, "ranking": [15, 16]},
            {"weight": 3, "ranking": [16, 14, 15]},
        ]

        result = tally_meek(ballots=ballots, candidates=candidates, seats=3)
        rounds = list(result.get("rounds") or [])

        self.assertGreaterEqual(len(rounds), 1)
        # Wikipedia counts with a fixed Droop quota of 6 and elects Cake. Meek recomputes the quota as
        # Chicken's ballots exhaust (5.37 -> 4.96), and Pear's full surplus lifts Strawberry (5.1) above Cake (4).
        self.assertEqual(result["elected"], [11, 15, 12])

    def test_meek_does_not_elect_more_than_seats_in_single_iteration(self) -> None:
        from core.elections_meek import tally_meek

        # With the Hagenbach-Bischoff quota (total/(seats+1)), it is possible for more
        # candidates to meet the quota than there are remaining seats. The tally must
        # deterministically elect at most the remaining number of seats.
        candidates = [
            {"id": 1, "name": "A", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000001")},
            {"id": 2, "name": "B", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000002")},
        ]
        ballots = [
            {"weight": 1, "ranking": [1]},
            {"weight": 1, "ranking": [2]},
        ]

        result = tally_meek(ballots=ballots, candidates=candidates, seats=1)
        rounds = list(result.get("rounds") or [])
        self.assertGreaterEqual(len(rounds), 1)

        r0 = rounds[0]
        self.assertIsNone(r0.get("eliminated"))
        self.assertIsInstance(r0.get("elected"), list)
        self.assertLessEqual(len(list(r0.get("elected") or [])), 1)
        self.assertEqual(len(result["elected"]), 1)

    def test_meek_numerical_convergence_does_not_imply_count_complete(self) -> None:
        from core.elections_meek import tally_meek

        # Construct a scenario where vote transfers immediately stabilize (numerical convergence)
        # but the outcome is not yet determined: 3 candidates, 1 seat, each has 1 first preference.
        # Quota is 3 / 2 = 1.5, so nobody reaches quota in the converged iteration.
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

        # Find the numerically converged iteration before an elimination occurs.
        converged_rounds = [
            r
            for r in rounds
            if isinstance(r, dict)
            and r.get("eliminated") is None
            and not list(r.get("elected") or [])
            and bool(r.get("numerically_converged"))
        ]
        self.assertGreaterEqual(len(converged_rounds), 1)

        r0 = converged_rounds[0]
        self.assertIn("count_complete", r0)
        self.assertFalse(bool(r0.get("count_complete")))

        # Guardrail: if count_complete is false, do not claim finality.
        audit_text = str(r0.get("audit_text") or "")
        summary_text = str(r0.get("summary_text") or "")
        self.assertNotIn("Final results", audit_text)
        self.assertNotIn("all available seats have been filled", audit_text)
        self.assertNotIn("Final results", summary_text)

    def test_meek_when_eligible_candidates_fill_remaining_seats_elects_them_immediately(self) -> None:
        from core.elections_meek import tally_meek

        # Scenario: 3 candidates, 2 seats.
        # A is elected by quota early; later an elimination occurs among B/C.
        # Once one of B/C is eliminated, the remaining eligible candidates exactly
        # fill the remaining seats, so the remaining candidate should be elected
        # in that same iteration.
        candidates = [
            {"id": 1, "name": "A", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000001")},
            {"id": 2, "name": "B", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000002")},
            {"id": 3, "name": "C", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000003")},
        ]
        ballots = [
            {"weight": 1, "ranking": [1]},
            {"weight": 1, "ranking": [1]},
            {"weight": 1, "ranking": [2]},
            {"weight": 1, "ranking": [3]},
        ]

        result = tally_meek(ballots=ballots, candidates=candidates, seats=2)
        self.assertIn(1, result["elected"])
        self.assertEqual(len(result["elected"]), 2)
        self.assertTrue(set(result["elected"]).issubset({1, 2, 3}))
        self.assertTrue(2 in result["elected"] or 3 in result["elected"])

        rounds = list(result.get("rounds") or [])
        self.assertGreaterEqual(len(rounds), 2)

        # Find the first elimination round and assert it also contains an election,
        # finishing the count in that same iteration.
        elimination_rounds = [r for r in rounds if isinstance(r, dict) and r.get("eliminated") is not None]
        self.assertGreaterEqual(len(elimination_rounds), 1)
        elim_round = elimination_rounds[0]

        self.assertTrue(bool(elim_round.get("count_complete")))
        self.assertIsInstance(elim_round.get("elected"), list)
        self.assertGreaterEqual(len(list(elim_round.get("elected") or [])), 1)

        audit_text = str(elim_round.get("audit_text") or "")
        self.assertIn("Final results", audit_text)
        self.assertTrue(
            "After this elimination, the remaining eligible candidate did not outnumber" in audit_text
            or "After this elimination, the remaining eligible candidates did not outnumber" in audit_text
        )

    def test_meek_fill_remaining_seats_explains_rule_election(self) -> None:
        from core.elections_meek import tally_meek

        # Seats=2, candidates=3. All ballots only rank A, so B and C have zero support.
        # Once one of B/C is eliminated (tie-break), the remaining candidate must be
        # elected to fill the remaining seat. The audit text must explain this rule.
        candidates = [
            {"id": 1, "name": "A", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000001")},
            {"id": 2, "name": "B", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000002")},
            {"id": 3, "name": "C", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000003")},
        ]
        ballots = [
            {"weight": 1, "ranking": [1]},
            {"weight": 1, "ranking": [1]},
        ]

        result = tally_meek(ballots=ballots, candidates=candidates, seats=2)
        rounds = list(result.get("rounds") or [])
        self.assertGreaterEqual(len(rounds), 1)

        elimination_rounds = [r for r in rounds if isinstance(r, dict) and r.get("eliminated") is not None]
        self.assertGreaterEqual(len(elimination_rounds), 1)
        r = elimination_rounds[0]

        self.assertTrue(bool(r.get("count_complete")))
        self.assertTrue(list(r.get("elected_to_fill_remaining_seats") or []))

        audit_text = str(r.get("audit_text") or "")
        self.assertTrue(
            "remaining eligible candidate did not outnumber" in audit_text
            or "remaining eligible candidates did not outnumber" in audit_text
        )
        # Guardrail: do not imply every elected candidate had quota-reduction / surplus.
        self.assertNotIn("each elected candidate's retained vote total was reduced", audit_text)

    def test_two_seats_simple_elimination(self) -> None:
        from core.elections_meek import tally_meek

        candidates = [
            {"id": 1, "name": "A", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-0000000000aa")},
            {"id": 2, "name": "B", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-0000000000bb")},
            {"id": 3, "name": "C", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-0000000000cc")},
        ]
        ballots = [
            {"weight": 1, "ranking": [1, 2, 3]},
            {"weight": 1, "ranking": [1, 2, 3]},
            {"weight": 1, "ranking": [1, 2, 3]},
            {"weight": 1, "ranking": [2, 1, 3]},
            {"weight": 1, "ranking": [2, 1, 3]},
            {"weight": 1, "ranking": [3, 2, 1]},
        ]

        result = tally_meek(ballots=ballots, candidates=candidates, seats=2)

        # No ballot exhausts, so the quota is T/(S+1) = 6/3.
        self.assertAlmostEqual(result["quota"], Decimal("2"), places=9)
        self.assertEqual(result["elected"], [1, 2])
        self.assertNotIn(3, result["elected"])
        self.assertGreaterEqual(len(result["rounds"]), 1)

    def test_surplus_transfer_is_fractional_decimal(self) -> None:
        from core.elections_meek import tally_meek

        candidates = [
            {"id": 1, "name": "A", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000001")},
            {"id": 2, "name": "B", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000002")},
        ]
        ballots = [
            {"weight": 1, "ranking": [1, 2]},
            {"weight": 1, "ranking": [1, 2]},
            {"weight": 1, "ranking": [1, 2]},
            {"weight": 1, "ranking": [1, 2]},
            {"weight": 1, "ranking": [2, 1]},
        ]

        result = tally_meek(ballots=ballots, candidates=candidates, seats=2)

        # No ballot exhausts, so the quota is T/(S+1) = 5/3.
        self.assertAlmostEqual(result["quota"], Decimal(5) / Decimal(3), places=9)
        self.assertEqual(result["elected"], [1, 2])

        # Ensure at least one retention factor becomes fractional due to surplus.
        last_round = result["rounds"][-1]
        r = last_round["retention_factors"]
        self.assertLess(Decimal(str(r["1"])), Decimal("1"))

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

        elimination_rounds = [r for r in result2["rounds"] if r.get("eliminated") is not None]
        self.assertGreaterEqual(len(elimination_rounds), 1)
        audit_text = str(elimination_rounds[0].get("audit_text") or "")
        self.assertIn("Candidates A and B", audit_text)
        self.assertIn("predefined deterministic tie-breaking rules", audit_text)
        self.assertIn(
            "No distinction could be made based on prior round totals, current support totals, or first-preference votes.",
            audit_text,
        )
        self.assertIn("fixed candidate ordering identifier", audit_text)
        self.assertIn("selected for elimination", audit_text)
        self.assertIn("tied for the lowest vote total", audit_text)
        self.assertNotIn("had the lowest vote total and was eliminated", audit_text)

    def test_tie_explanations_say_what_tied_means(self) -> None:
        from core.elections_meek import tally_meek

        candidates = [
            {"id": 1, "name": "A", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000001")},
            {"id": 2, "name": "B", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000002")},
        ]
        ballots = [{"weight": 1, "ranking": [1]}, {"weight": 1, "ranking": [2]}]

        result = tally_meek(ballots=ballots, candidates=candidates, seats=1)

        texts = [str(round_data.get("audit_text") or "") for round_data in result["rounds"]]
        tie_texts = [text for text in texts if "were tied" in text]
        self.assertTrue(tie_texts)
        for tie_text in tie_texts:
            self.assertIn("within a millionth of a vote", tie_text)

    def test_exclusion_group_forces_exclusion_after_election(self) -> None:
        from core.elections_meek import tally_meek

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
                "public_id": "group-1",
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

        self.assertIn(result["elected"][0], {1, 2})
        self.assertEqual(len(result["elected"]), 2)
        self.assertIn(result["forced_excluded"][0], {1, 2})
        self.assertNotIn(result["forced_excluded"][0], result["elected"])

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

        audit_text = str(first_forced_round.get("audit_text") or "")
        # Narration may omit a separate "reached quota" sentence to avoid redundancy, but
        # must still be clear that a quota threshold was met and why election did not occur.
        self.assertIn("exceeding the quota", audit_text)
        # The order of election can decide who is elected, so the explanation must not call it harmless.
        self.assertIn("decides who is elected first", audit_text)
        self.assertNotIn("does not imply a difference in vote totals", audit_text)
        self.assertIn("could not be elected", audit_text)
        self.assertIn('Incompatibles', audit_text)

        # Trustworthiness: if the count is complete, don't imply that excluded
        # candidates' vote value will transfer and affect remaining candidates.
        if bool(first_forced_round.get("count_complete")):
            self.assertNotIn("will be redistributed to remaining candidates", audit_text)
            self.assertNotIn("will transfer to remaining eligible candidates", audit_text)

    def test_meek_elects_the_only_eligible_candidate_when_fewer_than_remaining_seats(self) -> None:
        from core.elections_meek import tally_meek

        # - Two candidates are elected immediately by quota.
        # - An exclusion group forces another candidate out.
        # - One eligible candidate remains, but there are still two seats open.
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
                # If A is elected, D becomes ineligible.
                "candidate_ids": [10, 13],
            }
        ]

        result = tally_meek(ballots=ballots, candidates=candidates, seats=4, exclusion_groups=exclusion_groups)
        rounds = list(result.get("rounds") or [])
        self.assertGreaterEqual(len(rounds), 1)

        r0 = rounds[0]
        self.assertEqual(set(r0.get("elected") or []), {10, 11, 12})
        self.assertEqual(r0.get("eligible_candidates"), [])
        self.assertTrue(bool(r0.get("count_complete")))

        # Brief 092 item 1: C is the only candidate left for two open seats, so it is elected by the
        # fill rule instead of being left to an elimination, and the other seat stays vacant.
        self.assertEqual(list(r0.get("elected_to_fill_remaining_seats") or []), [12])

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
    def test_exact_fit_after_elimination_does_not_exceed_group_cap(self) -> None:
        from core.elections_meek import tally_meek

        # Brief 083 reproduction. 2 and 3 share a seat; 4 is the only candidate who can legally take the
        # third seat, so exact fit must elect [1, 2, 4] and force 3 out instead of seating both 2 and 3.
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

    def test_exact_fit_in_quota_iteration_leaves_seat_vacant_when_cap_blocks_it(self) -> None:
        from core.elections_meek import tally_meek

        # Nobody but 2 and 3 can fill the last seat, and they share a cap of one.
        groups = [{"public_id": "g", "name": "G", "max_elected": 1, "candidate_ids": [2, 3]}]
        result = tally_meek(
            ballots=_bullet_ballots(c1=10, c2=4, c3=3),
            candidates=_meek_candidates(1, 2, 3),
            seats=3,
            exclusion_groups=groups,
        )

        self.assertEqual(result["elected"], [1, 2])
        self.assertEqual(result["forced_excluded"], [3])
        self.assertTrue(result["rounds"][-1]["count_complete"])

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

    def test_random_elections_never_exceed_group_caps_and_always_finish(self) -> None:
        import random

        from core.elections_meek import tally_meek

        rng = random.Random(20261219)
        for _ in range(250):
            n_candidates = rng.randint(4, 9)
            seats = rng.randint(2, min(5, n_candidates - 1))
            ids = list(range(1, n_candidates + 1))
            ballots = [
                {"weight": rng.randint(1, 4), "ranking": rng.sample(ids, rng.randint(1, n_candidates))}
                for _ in range(rng.randint(10, 60))
            ]
            groups = [
                {
                    "public_id": f"g{i}",
                    "name": f"G{i}",
                    "max_elected": rng.randint(1, min(2, seats)),
                    "candidate_ids": rng.sample(ids, rng.randint(2, min(4, n_candidates))),
                }
                for i in range(rng.randint(0, 2))
            ]

            result = tally_meek(
                ballots=ballots, candidates=_meek_candidates(*ids), seats=seats, exclusion_groups=groups
            )

            elected = result["elected"]
            self.assertEqual(len(elected), len(set(elected)))
            self.assertLessEqual(len(elected), seats)
            for g in groups:
                self.assertLessEqual(len(set(elected) & set(g["candidate_ids"])), g["max_elected"], (ballots, groups))
            for r in result["rounds"]:
                self.assertFalse(r["iteration_limit_reached"])


class MeekFewerCandidatesThanSeatsTests(TestCase):
    def test_every_candidate_is_elected_when_there_are_fewer_than_seats(self) -> None:
        from core.elections_meek import tally_meek

        # Brief 092 item 1: 1 and 2 are all there is for 3 seats, so neither may be eliminated.
        result = tally_meek(ballots=_bullet_ballots(c1=80, c2=20), candidates=_meek_candidates(1, 2), seats=3)

        self.assertEqual(result["elected"], [1, 2])
        self.assertEqual(result["eliminated"], [])
        self.assertTrue(result["rounds"][-1]["count_complete"])

    def test_unranked_candidate_is_elected_when_fewer_than_seats_remain_after_quota_elections(self) -> None:
        from core.elections_meek import tally_meek

        # 3 never reaches the quota, but with only 3 candidates for 4 seats nobody may be eliminated.
        result = tally_meek(
            ballots=_bullet_ballots(c1=80, c2=20), candidates=_meek_candidates(1, 2, 3), seats=4
        )

        self.assertCountEqual(result["elected"], [1, 2, 3])
        self.assertEqual(result["eliminated"], [])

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
    # Brief 084 reproduction: with the old 1e-28 / 200 iteration rule this raised
    # "Meek STV did not converge within max_iterations" and the election could never be tallied.
    NON_CONVERGING_BALLOTS = [
        [5, [4, 2, 11, 1, 6]], [5, [7, 8, 5, 4, 6, 10, 2]], [2, [2, 6, 3, 8, 9, 11, 7]],
        [2, [12, 10, 9, 4, 3, 6, 11, 8, 5, 7]], [2, [6, 12, 11, 2, 7, 10, 8, 1, 5, 4]], [2, [7, 9, 6, 1]],
        [1, [12]], [4, [6, 11]], [3, [11, 3, 1, 7]], [2, [9, 7, 8, 5, 11, 2, 6, 3, 10, 1]],
        [1, [10, 7, 11, 8, 1, 3, 9, 12, 5, 2, 6, 4]], [2, [11, 4, 10, 2, 5, 1, 7]], [3, [10, 6]],
        [4, [6, 1, 8, 4, 9, 7, 12, 10]], [2, [10, 3, 8, 11]], [5, [6, 12, 7, 5, 11, 4, 2, 9, 1, 8, 10, 3]],
        [1, [6, 3, 4, 5, 10]], [5, [4, 1, 3, 10, 8, 11, 9, 7, 2]], [4, [5, 6, 3]], [5, [1, 2, 11, 4, 5, 7, 6]],
        [4, [11, 5, 8, 1, 12, 9, 2, 3]], [3, [9, 8, 11, 2, 3, 5, 7]],
    ]  # fmt: skip

    def test_election_that_never_met_the_old_stopping_rule_is_tallied(self) -> None:
        from core.elections_meek import tally_meek

        result = tally_meek(
            ballots=[{"weight": w, "ranking": r} for w, r in self.NON_CONVERGING_BALLOTS],
            candidates=_meek_candidates(*range(1, 13)),
            seats=6,
        )

        self.assertEqual(len(result["elected"]), 6)
        self.assertEqual(len(set(result["elected"])), 6)
        for r in result["rounds"]:
            self.assertFalse(r["iteration_limit_reached"])

    def test_iteration_limit_ends_the_stage_instead_of_failing(self) -> None:
        from core.elections_meek import tally_meek

        # A cap far below what this election needs must not make the tally fail; the stage is
        # ended and the round says so.
        result = tally_meek(
            ballots=[{"weight": w, "ranking": r} for w, r in self.NON_CONVERGING_BALLOTS],
            candidates=_meek_candidates(*range(1, 13)),
            seats=6,
            max_iterations=3,
        )

        self.assertEqual(len(result["elected"]), 6)
        limit_rounds = [r for r in result["rounds"] if r["iteration_limit_reached"]]
        self.assertTrue(limit_rounds)
        self.assertIn("iteration limit", limit_rounds[0]["audit_text"])

    def test_quota_is_recomputed_as_ballots_exhaust(self) -> None:
        from core.elections_meek import tally_meek

        # 2 of the 10 ballots rank nobody, so they cannot count towards the quota: 8 / (2 + 1).
        ballots = [*_bullet_ballots(c1=3, c2=3, c3=2), {"weight": 2, "ranking": []}]
        result = tally_meek(ballots=ballots, candidates=_meek_candidates(1, 2, 3), seats=2)

        self.assertAlmostEqual(float(result["rounds"][0]["quota"]), 8 / 3, places=9)
        self.assertCountEqual(result["rounds"][0]["elected"], [1, 2])
        self.assertCountEqual(result["elected"], [1, 2])

    def test_quota_drops_when_a_candidate_is_eliminated_and_their_ballots_exhaust(self) -> None:
        from core.elections_meek import tally_meek

        result = tally_meek(
            ballots=_bullet_ballots(c1=10, c2=4, c3=3, c4=2), candidates=_meek_candidates(1, 2, 3, 4), seats=2
        )

        quotas = [Decimal(r["quota"]) for r in result["rounds"]]
        self.assertGreater(quotas[0], quotas[-1])
        self.assertEqual(result["quota"], quotas[-1])


class ElectionPrivacyFlowTests(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        super().setUpTestData()
        ensure_core_categories()
        ensure_email_templates()

    def test_ballot_hash_receipt_and_anonymization(self) -> None:
        from core.models import Candidate, Election, Membership, MembershipType

        now = timezone.now()
        election = Election.objects.create(
            name="Board election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )
        seed_row(Candidate,
            election=election,
            freeipa_username="alice",
            nominated_by="nominator",
            description="",
        )

        mt = MembershipType.objects.create(code="voter", name="Voter", votes=1, category_id="individual")
        Membership.objects.create(
            target_username="reviewer",
            membership_type=mt,
            created_at=now - datetime.timedelta(days=200),
            expires_at=FAR_FUTURE,
        )

        # This test will be expanded once vote submission view exists.
        # For now: ensure models exist and can be created.
        self.assertEqual(election.candidates.count(), 1)


class MeekTieBreakSummaryTests(TestCase):
    def _render_round(self, *, tie_break: dict[str, object]) -> tuple[str, str]:
        from core.elections_meek import generate_meek_round_explanations

        round_data: dict[str, object] = {
            "iteration": 1,
            "quota_reached": [],
            "elected": [],
            "elected_to_fill_remaining_seats": [],
            "eliminated": None,
            "forced_exclusions": [],
            "tie_breaks": [tie_break],
            "eligible_candidates": [1, 2],
            "retention_factors": {"1": "1", "2": "1"},
            "retained_totals": {"1": "0", "2": "0"},
            "numerically_converged": False,
            "max_retention_delta": "0",
            "seats": 1,
            "elected_total": 0,
            "count_complete": False,
        }

        rendered = generate_meek_round_explanations(
            round_data,
            quota=Decimal("1"),
            candidate_name_by_id={1: "A", 2: "B"},
        )
        return str(rendered["audit_text"]), str(rendered["summary_text"])

    def test_tie_break_rule_1_resolves(self) -> None:
        audit_text, summary_text = self._render_round(
            tie_break={
                "type": "election_order",
                "candidate_ids": [1, 2],
                "ordered": [1, 2],
                "rule_trace": [
                    {"rule": 1, "title": "prior round totals", "result": "resolved"},
                ],
            }
        )
        self.assertIn("tie resolved deterministically", summary_text)
        self.assertIn("The tie was resolved using prior round totals.", audit_text)
        self.assertNotIn("No distinction could be made based on", audit_text)

    def test_tie_break_rule_2_resolves(self) -> None:
        audit_text, summary_text = self._render_round(
            tie_break={
                "type": "election_order",
                "candidate_ids": [1, 2],
                "ordered": [1, 2],
                "rule_trace": [
                    {"rule": 1, "title": "prior round totals", "result": "tied"},
                    {"rule": 2, "title": "current support totals", "result": "resolved"},
                ],
            }
        )
        self.assertIn("tie resolved deterministically", summary_text)
        self.assertIn("No distinction could be made based on prior round totals.", audit_text)
        self.assertIn("The tie was resolved using current support totals.", audit_text)

    def test_tie_break_rule_3_resolves(self) -> None:
        audit_text, summary_text = self._render_round(
            tie_break={
                "type": "election_order",
                "candidate_ids": [1, 2],
                "ordered": [1, 2],
                "rule_trace": [
                    {"rule": 1, "title": "prior round totals", "result": "tied"},
                    {"rule": 2, "title": "current support totals", "result": "tied"},
                    {"rule": 3, "title": "first-preference votes", "result": "resolved"},
                ],
            }
        )
        self.assertIn("tie resolved deterministically", summary_text)
        self.assertIn(
            "No distinction could be made based on prior round totals or current support totals.",
            audit_text,
        )
        self.assertIn("The tie was resolved using first-preference votes.", audit_text)

    def test_tie_break_rule_4_resolves(self) -> None:
        audit_text, summary_text = self._render_round(
            tie_break={
                "type": "election_order",
                "candidate_ids": [1, 2],
                "ordered": [1, 2],
                "rule_trace": [
                    {"rule": 1, "title": "prior round totals", "result": "tied"},
                    {"rule": 2, "title": "current support totals", "result": "tied"},
                    {"rule": 3, "title": "first-preference votes", "result": "tied"},
                    {"rule": 4, "title": "fixed candidate ordering identifier", "result": "resolved"},
                ],
            }
        )
        self.assertIn("tie resolved deterministically", summary_text)
        self.assertIn(
            "No distinction could be made based on prior round totals, current support totals, or first-preference votes.",
            audit_text,
        )
        self.assertIn("The tie was resolved using a fixed candidate ordering identifier.", audit_text)


class MeekTieBreakEndToEndTests(TestCase):
    def _base_candidates(self) -> list[dict[str, object]]:
        return [
            {"id": 1, "name": "A", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000001")},
            {"id": 2, "name": "B", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000002")},
            {"id": 3, "name": "C", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000003")},
            {"id": 4, "name": "D", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000004")},
        ]

    def _find_resolved_rule(self, rounds: list[dict[str, object]], *, rule: int) -> tuple[dict[str, object], dict[str, object]]:
        for rnd in rounds:
            for tb in list(rnd.get("tie_breaks") or []):
                resolved = [
                    step
                    for step in list(tb.get("rule_trace") or [])
                    if step.get("result") == "resolved"
                ]
                if resolved and resolved[0].get("rule") == rule:
                    return rnd, tb
        raise AssertionError(f"No tie-break resolved by rule {rule} was found")

    @staticmethod
    def _numbered_candidates(count: int) -> list[dict[str, object]]:
        return [
            {"id": i, "name": f"C{i}", "tiebreak_uuid": f"00000000-0000-0000-0000-{i:012d}"}
            for i in range(1, count + 1)
        ]

    def test_equal_totals_that_differ_by_rounding_noise_are_tied_for_elimination(self) -> None:
        from core.elections_meek import tally_meek

        # Brief 114. After 1 is elected, 2 and 3 each get exactly 5 * (1 - quota/13) votes, via five
        # unit ballots for 2 and one weight-5 ballot for 3. The unit ballots round five times, so the
        # stored totals differ in the last digits and used to decide the elimination without any tie-break.
        ballots = [{"weight": 1, "ranking": [1, 2]}] * 5 + [{"weight": 5, "ranking": [1, 3]}] + [{"weight": 1, "ranking": [1]}] * 3

        result = tally_meek(ballots=ballots, candidates=self._numbered_candidates(3), seats=2)

        self.assertEqual(result["elected"], [1, 3])
        self.assertEqual(result["eliminated"], [2])
        elimination_round = next(r for r in result["rounds"] if r["eliminated"] is not None)
        (tie_break,) = elimination_round["tie_breaks"]
        self.assertEqual(tie_break["type"], "elimination")
        self.assertEqual(tie_break["candidate_ids"], [2, 3])
        self.assertEqual(tie_break["rule_trace"][-1]["rule"], 4)
        self.assertEqual(tie_break["rule_trace"][-1]["result"], "resolved")

    def test_equal_totals_that_differ_by_rounding_noise_are_tied_for_election_order(self) -> None:
        from core.elections_meek import tally_meek

        # Same 5x1 versus 1x5 transfer split, topped up with equal first preferences so that 2 and 3
        # reach the quota in the same iteration with mathematically equal totals.
        ballots = (
            [{"weight": 1, "ranking": [1, 2]}] * 5
            + [{"weight": 5, "ranking": [1, 3]}]
            + [{"weight": 1, "ranking": [1]}]
            + [{"weight": 1, "ranking": [2]}]
            + [{"weight": 1, "ranking": [3]}]
            + [{"weight": 1, "ranking": [4]}]
        )

        result = tally_meek(ballots=ballots, candidates=self._numbered_candidates(4), seats=3)

        tie_break = next(
            tb
            for r in result["rounds"]
            for tb in r["tie_breaks"]
            if tb["type"] == "election_order" and tb["candidate_ids"] == [2, 3]
        )
        self.assertEqual(tie_break["ordered"], [3, 2])
        self.assertEqual(tie_break["rule_trace"][-1]["result"], "resolved")

    def test_totals_one_vote_apart_are_not_a_tie(self) -> None:
        from core.elections_meek import tally_meek

        ballots = [{"weight": 1, "ranking": [1, 2]}] * 5 + [{"weight": 6, "ranking": [1, 3]}] + [{"weight": 1, "ranking": [1]}] * 3

        result = tally_meek(ballots=ballots, candidates=self._numbered_candidates(3), seats=2)

        self.assertEqual(result["elected"], [1, 3])
        self.assertEqual([tb for r in result["rounds"] for tb in r["tie_breaks"]], [])

    def test_splitting_a_ballot_weight_never_changes_the_outcome_of_a_symmetric_election(self) -> None:
        import random

        from core.elections_meek import tally_meek

        # Exact structural ties: for every random ballot there is its mirror image with 4 and 5
        # swapped, so 4 and 5 are tied in exact arithmetic. One side is entered as weight-1 ballots
        # and the other as one weighted ballot (or the reverse); that choice only moves rounding
        # noise, so it must not move the result.
        rng = random.Random(114)
        candidate_ids = [1, 2, 3, 4, 5]
        swap = {4: 5, 5: 4}
        for _ in range(60):
            base = [
                (rng.sample(candidate_ids, rng.randint(1, 4)), rng.randint(1, 5))
                for _ in range(rng.randint(3, 6))
            ]

            def entered(base_ballots: list[tuple[list[int], int]], *, split_ordinary: bool) -> list[dict[str, object]]:
                ballots: list[dict[str, object]] = []
                for ranking, weight in base_ballots:
                    mirror = [swap.get(cid, cid) for cid in ranking]
                    for ballot_ranking, split in ((ranking, split_ordinary), (mirror, not split_ordinary)):
                        if split:
                            ballots.extend({"weight": 1, "ranking": ballot_ranking} for _ in range(weight))
                        else:
                            ballots.append({"weight": weight, "ranking": ballot_ranking})
                return ballots

            seats = rng.randint(1, 3)
            first = tally_meek(
                ballots=entered(base, split_ordinary=True), candidates=self._numbered_candidates(5), seats=seats
            )
            second = tally_meek(
                ballots=entered(base, split_ordinary=False), candidates=self._numbered_candidates(5), seats=seats
            )

            self.assertEqual((first["elected"], first["eliminated"]), (second["elected"], second["eliminated"]), base)

    def test_tally_meek_emits_rule_4_tie_break_in_summary(self) -> None:
        from core.elections_meek import tally_meek

        # End-to-end: a deterministic processing-order tie resolved by rule 4.
        candidates = self._base_candidates()
        ballots = [
            {"weight": 1, "ranking": [3, 4, 1, 2]},
            {"weight": 1, "ranking": [4, 3, 1, 2]},
        ]

        result = tally_meek(ballots=ballots, candidates=candidates, seats=2)
        rounds = list(result.get("rounds") or [])
        self.assertGreaterEqual(len(rounds), 1)

        r0 = rounds[0]
        self.assertTrue(list(r0.get("tie_breaks") or []))
        summary_text = str(r0.get("summary_text") or "")
        audit_text = str(r0.get("audit_text") or "")
        self.assertIn("tie resolved deterministically", summary_text)
        self.assertIn("fixed candidate ordering identifier", audit_text)

        tb0 = list(r0.get("tie_breaks") or [])[0]
        resolved = [step for step in list(tb0.get("rule_trace") or []) if step.get("result") == "resolved"]
        self.assertTrue(resolved)
        self.assertEqual(resolved[0].get("rule"), 4)

    def test_tally_meek_emits_rule_4_elimination_tie_break_in_summary(self) -> None:
        from core.elections_meek import tally_meek

        # End-to-end: elimination tie resolved by rule 4 (UUID fallback).
        candidates = [
            {"id": 10, "name": "A", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000010")},
            {"id": 11, "name": "B", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000011")},
            {"id": 12, "name": "C", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000012")},
        ]
        ballots = [
            {"weight": 1, "ranking": [12]},
            {"weight": 1, "ranking": [12]},
        ]

        result = tally_meek(ballots=ballots, candidates=candidates, seats=2)
        elimination_rounds = [r for r in result["rounds"] if r.get("eliminated") is not None]
        self.assertGreaterEqual(len(elimination_rounds), 1)

        r = elimination_rounds[0]
        summary_text = str(r.get("summary_text") or "")
        audit_text = str(r.get("audit_text") or "")
        self.assertIn("tie resolved deterministically", summary_text)
        self.assertIn("fixed candidate ordering identifier", audit_text)

        tb = [tb for tb in list(r.get("tie_breaks") or []) if tb.get("type") == "elimination"][0]
        resolved = [step for step in list(tb.get("rule_trace") or []) if step.get("result") == "resolved"]
        self.assertTrue(resolved)
        self.assertEqual(resolved[0].get("rule"), 4)

    def test_tied_candidates_left_after_a_partial_resolution_are_ranked_by_the_remaining_rules(self) -> None:
        from core.elections_meek import tally_meek

        # Brief 092 item 3. After 2's surplus is transferred, 1, 3 and 5 tie on retained total. Rule 1
        # (prior round totals) isolates 5 because it had first preferences; 1 and 3 are still tied and
        # only rule 4 separates them, so 3 (higher uuid) ranks before 1, not the other way round by id.
        result = tally_meek(
            ballots=[
                {"weight": 4, "ranking": [2, 3]},
                {"weight": 4, "ranking": [2]},
                {"weight": 3, "ranking": [5]},
                {"weight": 4, "ranking": [2, 1, 5]},
            ],
            candidates=[
                {"id": i, "name": f"C{i}", "tiebreak_uuid": f"00000000-0000-0000-0000-{i:012d}"} for i in range(1, 6)
            ],
            seats=4,
        )

        tie_break = next(
            tb
            for r in result["rounds"]
            for tb in r["tie_breaks"]
            if tb["type"] == "election_order" and tb["candidate_ids"] == [1, 3, 5]
        )
        self.assertEqual(tie_break["rule_trace"][0]["result"], "resolved")
        self.assertEqual(tie_break["ordered"], [5, 3, 1])

    def test_tally_meek_resolves_tie_by_rule_3_first_preferences(self) -> None:
        from core.elections_meek import tally_meek

        # Deterministic profile that produces an elimination tie resolved by rule 3.
        # Total=9, Seats=2, Quota=4
        # Candidates have same prior totals and same current support, but different
        # first preferences, so rule 3 (first-preference votes) resolves the tie.
        # From systematic search: (1, 2, 3, 3) triggers rule 3 resolution.
        candidates = self._base_candidates()
        ballots = [
            {"weight": 1, "ranking": [1, 2, 3]},  # A first (1)
            {"weight": 2, "ranking": [2, 1, 3]},  # B first (2)
            {"weight": 3, "ranking": [3, 1, 2]},  # C first (3)
            {"weight": 3, "ranking": [4, 2, 3]},  # D first (3)
        ]

        result = tally_meek(
            ballots=ballots,
            candidates=candidates,
            seats=2,
            epsilon=Decimal("1e-18"),
            max_iterations=60,
        )
        rounds = [r for r in list(result.get("rounds") or []) if isinstance(r, dict)]
        rnd, _tb = self._find_resolved_rule(rounds, rule=3)
        self.assertIn("tie resolved deterministically", str(rnd.get("summary_text") or ""))
        self.assertIn("The tie was resolved using first-preference votes.", str(rnd.get("audit_text") or ""))

    def test_tally_meek_elimination_uses_rule_trace_winner(self) -> None:
        from core.elections_meek import tally_meek

        # Regression: tie-break traces can resolve a tie before the UUID fallback.
        # The elimination choice must match the resolved rule-trace winner, not a
        # leftover ordering based on candidate IDs.
        candidates = [
            {"id": 1, "name": "A", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000001")},
            {"id": 5, "name": "E", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000005")},
            {"id": 9, "name": "I", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000009")},
        ]
        # E is elected on 3 of 6 votes; its surplus lifts I to A's total of 2, and I has fewer first
        # preferences (rule 3), so I is eliminated even though its id and uuid are the highest.
        ballots = [
            {"weight": 2, "ranking": [1, 5, 9]},
            {"weight": 3, "ranking": [5, 9, 1]},
            {"weight": 1, "ranking": [9, 1, 5]},
        ]

        result = tally_meek(
            ballots=ballots,
            candidates=candidates,
            seats=2,
            epsilon=Decimal("1e-6"),
            max_iterations=120,
        )

        elimination_rounds = [r for r in list(result.get("rounds") or []) if isinstance(r, dict) and r.get("eliminated") is not None]
        self.assertGreaterEqual(len(elimination_rounds), 1)

        r0 = elimination_rounds[0]
        self.assertEqual(r0.get("eliminated"), 9)

        tie_breaks = list(r0.get("tie_breaks") or [])
        elimination_tie_breaks = [tb for tb in tie_breaks if tb.get("type") == "elimination"]
        self.assertTrue(elimination_tie_breaks)
        tb = elimination_tie_breaks[0]
        self.assertEqual(tb.get("selected"), 9)

        resolved = [step for step in list(tb.get("rule_trace") or []) if step.get("result") == "resolved"]
        self.assertTrue(resolved)
        self.assertEqual(resolved[0].get("rule"), 3)
