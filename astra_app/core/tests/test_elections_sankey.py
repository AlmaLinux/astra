
from django.test import TestCase

from core.elections_meek import tally_meek
from core.elections_sankey import build_sankey_flows


class SankeyFlowTests(TestCase):
    def test_build_sankey_flows_links_candidates_across_rounds(self) -> None:
        tally_result = {
            "rounds": [
                {
                    "iteration": 1,
                    "retained_totals": {
                        "1": "3",
                        "2": "1",
                    },
                    "elected": [],
                    "eliminated": None,
                },
                {
                    "iteration": 2,
                    "retained_totals": {
                        "1": "2",
                        "2": "2",
                    },
                    "elected": ["2"],
                    "eliminated": "1",
                },
            ],
            "elected": ["2"],
        }
        candidate_username_by_id = {1: "A", 2: "B"}

        flows, elected_nodes, eliminated_nodes = build_sankey_flows(
            tally_result=tally_result,
            candidate_username_by_id=candidate_username_by_id,
            votes_cast=4,
        )

        self.assertTrue(flows)
        self.assertIn({"from": "Voters", "to": "Round 1 · A", "flow": 3.0}, flows)
        self.assertIn({"from": "Voters", "to": "Round 1 · B", "flow": 1.0}, flows)

        self.assertIn({"from": "Round 1 · A", "to": "Round 2 · A", "flow": 2.0}, flows)
        self.assertIn({"from": "Round 1 · B", "to": "Round 2 · B", "flow": 1.0}, flows)
        self.assertIn({"from": "Round 1 · A", "to": "Round 2 · B", "flow": 1.0}, flows)

        self.assertTrue(
            all(" · " in row["to"] or row["to"] == "Voters" for row in flows)
        )
        self.assertEqual(elected_nodes, ["Round 2 · B"])
        self.assertNotIn("Round 1 · B", elected_nodes)
        self.assertEqual(eliminated_nodes, ["Round 2 · A"])

    def test_votes_with_no_next_choice_gather_in_a_band_that_runs_to_the_last_round(self) -> None:
        # C's elimination passes on only half its vote, and A's surplus finds no next choice at all: the gainers
        # receive what they gained, not everything that was lost. The votes that left stay out in every later
        # round, so each round still adds up to the votes cast.
        tally_result = {
            "rounds": [
                {"iteration": 1, "retained_totals": {"1": "4", "2": "2", "3": "1"}, "elected": [], "eliminated": None},
                {"iteration": 2, "retained_totals": {"1": "4", "2": "2.5", "3": "0"}, "elected": [], "eliminated": "3"},
                {"iteration": 3, "retained_totals": {"1": "3", "2": "2.5", "3": "0"}, "elected": ["1"], "eliminated": None},
            ],
        }

        flows, _elected_nodes, _eliminated_nodes = build_sankey_flows(
            tally_result=tally_result,
            candidate_username_by_id={1: "A", 2: "B", 3: "C"},
            votes_cast=7,
        )

        self.assertIn({"from": "Round 1 · C", "to": "Round 2 · B", "flow": 0.5}, flows)
        self.assertIn({"from": "Round 1 · C", "to": "Round 2 · No next choice", "flow": 0.5}, flows)
        self.assertIn({"from": "Round 2 · A", "to": "Round 3 · No next choice", "flow": 1.0}, flows)
        self.assertIn({"from": "Round 2 · No next choice", "to": "Round 3 · No next choice", "flow": 0.5}, flows)
        self.assertEqual([row for row in flows if row["from"] == "Round 2 · B"], [
            {"from": "Round 2 · B", "to": "Round 3 · B", "flow": 2.5},
        ])

    def test_an_election_nobody_voted_in_has_no_flows(self) -> None:
        tally_result = tally_meek(
            ballots=[],
            candidates=[{"id": i, "name": f"C{i}", "tiebreak_uuid": str(i)} for i in (1, 2)],
            seats=1,
        )

        flows, elected_nodes, eliminated_nodes = build_sankey_flows(
            tally_result=tally_result, candidate_username_by_id={1: "A", 2: "B"}, votes_cast=0
        )

        self.assertEqual(flows, [])
        # The lot still eliminates one and seats the other, and the chart marks both.
        self.assertEqual((len(elected_nodes), len(eliminated_nodes)), (1, 1))

    def test_flows_that_round_to_nothing_are_left_out(self) -> None:
        # Version 2.0 publishes 9 decimals; the chart draws 4, so billionths of a vote would be zero-width links.
        tally_result = {
            "rounds": [
                {
                    "iteration": 1,
                    "retained_totals": {"1": "3.000000000", "2": "0.000000004"},
                    "elected": [],
                    "eliminated": None,
                },
                {
                    "iteration": 2,
                    "retained_totals": {"1": "2.999999996", "2": "0.000000008"},
                    "elected": [],
                    "eliminated": None,
                },
            ],
        }

        flows, _elected_nodes, _eliminated_nodes = build_sankey_flows(
            tally_result=tally_result,
            candidate_username_by_id={1: "A", 2: "B"},
            votes_cast=3,
        )

        self.assertEqual(
            flows,
            [
                {"from": "Voters", "to": "Round 1 · A", "flow": 3.0},
                {"from": "Round 1 · A", "to": "Round 2 · A", "flow": 3.0},
            ],
        )
