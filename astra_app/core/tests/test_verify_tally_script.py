"""verify-tally.py recounts a real tallied 2.0 election from the two public exports."""

import copy
import datetime
import io
import json
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any
from unittest.mock import patch

from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from core.elections_meek import tally_meek
from core.elections_services import close_tally, exports
from core.elections_services.ballots import submit_ballot
from core.elections_services.start import open_election_for_start
from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser
from core.models import (
    Candidate,
    Election,
    ExclusionGroup,
    ExclusionGroupCandidate,
    Membership,
    MembershipType,
    VotingCredential,
)
from core.tests.test_elections_meek_prf import cands, group, parse_blt, script_count, uuid_for, verify_tally_script
from core.tests.test_verification_scripts import run_as_script
from core.tests.utils_test_data import (
    FAR_FUTURE,
    deliver_mail_runs_inline,
    ensure_core_categories,
    patch_election_groups,
    patch_freeipa_users,
    seed_row,
)


@override_settings(ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS=1)
class VerifyTallyScriptTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        self.enterContext(
            patch_election_groups(FreeIPAGroup(settings.FREEIPA_ELECTION_COMMITTEE_GROUP, {"member_user": []}))
        )
        self.script = verify_tally_script()
        now = timezone.now()
        voter_type = MembershipType.objects.create(
            code="voter", name="Voter", description="", category_id="individual", sort_order=1, enabled=True, votes=1
        )
        for username in ("voter1", "alice", "bob", "carol", "nominator"):
            Membership.objects.create(
                target_username=username,
                membership_type=voter_type,
                created_at=now - datetime.timedelta(days=200),
                expires_at=FAR_FUTURE,
            )
        self.election = Election.objects.create(
            name="Recount election",
            description="",
            start_datetime=now + datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=2),
            number_of_seats=1,
            quorum=10,
            status=Election.Status.draft,
            voting_email_subject="Hello",
            voting_email_html="<p>Hi</p>",
            voting_email_text="Hi",
        )
        self.alice, self.bob, self.carol = (
            seed_row(Candidate, election=self.election, freeipa_username=name, nominated_by="nominator")
            for name in ("alice", "bob", "carol")
        )

    def _group(self, *candidates: Candidate) -> None:
        group = seed_row(ExclusionGroup, election=self.election, name="Same employer", max_elected=1)
        for candidate in candidates:
            seed_row(ExclusionGroupCandidate, exclusion_group=group, candidate=candidate)

    def _start_and_vote(self, rankings: list[list[Candidate]], *, seats: int = 1) -> Election:
        Election.objects.filter(pk=self.election.pk).update(number_of_seats=seats)
        voter = FreeIPAUser("voter1", {"uid": ["voter1"], "memberof_group": [], "mail": ["voter1@example.com"]})
        with (
            patch_freeipa_users(voter),
            patch("core.freeipa.user.FreeIPAUser.warm_user_cache"),
            deliver_mail_runs_inline(),
            patch("core.mail_runner.send_voting_credential_email", autospec=True, return_value=None),
        ):
            result = open_election_for_start(election_id=self.election.id, scheduled=False)
        self.assertEqual(result.status, "opened", result.reasons)
        election = Election.objects.get(pk=self.election.pk)
        credentials = list(VotingCredential.objects.filter(election=election).order_by("id"))
        for credential, ranking in zip(credentials, rankings, strict=False):
            submit_ballot(
                election=election, credential_public_id=credential.public_id, ranking=[c.id for c in ranking]
            )
        close_tally.close_election(election=election)
        return Election.objects.get(pk=election.pk)

    def _tallied(self, rankings: list[list[Candidate]], *, seats: int = 1) -> Election:
        election = self._start_and_vote(rankings, seats=seats)
        close_tally.tally_election(election=election, confirm_without_quorum=True)
        return Election.objects.get(pk=election.pk)

    def _published(self, election: Election) -> tuple[dict[str, Any], dict[str, Any]]:
        def plain(export: dict[str, object]) -> dict[str, Any]:
            return json.loads(json.dumps(export, cls=DjangoJSONEncoder))

        return (
            plain(exports.build_public_ballots_export(election=election)),
            plain(exports.build_public_audit_export(election=election)),
        )

    def _run(self, ballots: dict[str, Any], audit: dict[str, Any], *, blt: str = "") -> tuple[int, str]:
        with tempfile.TemporaryDirectory() as tmp:
            ballots_path, audit_path = Path(tmp, "public-ballots.json"), Path(tmp, "public-audit.json")
            ballots_path.write_text(json.dumps(ballots))
            audit_path.write_text(json.dumps(audit))
            buffer = io.StringIO()
            with (
                patch.object(self.script, "ballots_file", str(ballots_path)),
                patch.object(self.script, "audit_file", str(audit_path)),
                patch.object(self.script, "blt_output", blt),
                redirect_stdout(buffer),
            ):
                code = self.script.main()
        return code, buffer.getvalue()

    def test_a_tallied_election_with_a_lot_decided_tie_recounts_to_exit_0(self) -> None:
        # alice and carol tie at one vote each; the lot decides, and the script must find the same lot.
        election = self._tallied([[self.alice], [self.carol]])
        self.assertTrue(any(tb["type"] == "elimination" for r in election.tally_result["rounds"] for tb in r["tie_breaks"]))

        code, output = self._run(*self._published(election))

        self.assertEqual(code, 0, output)

    def test_a_tallied_election_with_a_binding_cap_recounts_to_exit_0(self) -> None:
        self._group(self.alice, self.bob)
        election = self._tallied([[self.alice, self.bob, self.carol], [self.alice, self.bob], [self.bob, self.carol]], seats=2)
        self.assertTrue(election.tally_result["forced_excluded"])

        code, output = self._run(*self._published(election))

        self.assertEqual(code, 0, output)

    def test_one_changed_digit_in_a_published_round_fails_and_names_the_record(self) -> None:
        election = self._tallied([[self.alice], [self.carol]])
        ballots, audit = self._published(election)
        payload = next(e["payload"] for e in audit["audit_log"] if e["event_type"] == "tally_round")
        first_candidate = next(iter(payload["retained_totals"]))
        payload["retained_totals"][first_candidate] = "9.000000000"

        code, output = self._run(ballots, audit)

        self.assertEqual(code, 1)
        self.assertIn("tally_round 1", output)

    def test_a_changed_winner_in_tally_completed_fails(self) -> None:
        election = self._tallied([[self.alice], [self.carol]])
        ballots, audit = self._published(election)
        completed = next(e["payload"] for e in audit["audit_log"] if e["event_type"] == "tally_completed")
        completed["elected"] = [c.id for c in (self.alice, self.carol, self.bob) if c.id not in completed["elected"]][:1]

        code, output = self._run(ballots, audit)

        self.assertEqual(code, 1)
        self.assertIn("tally_completed", output)

    def test_a_log_with_tally_completed_but_no_tally_rounds_fails(self) -> None:
        election = self._tallied([[self.alice], [self.carol]])
        ballots, audit = self._published(election)
        audit["audit_log"] = [e for e in audit["audit_log"] if e["event_type"] != "tally_round"]

        code, output = self._run(ballots, audit)

        self.assertEqual(code, 1, output)
        self.assertIn("tally_round", output)

    def test_a_tally_round_without_a_round_number_is_an_invalid_file(self) -> None:
        election = self._tallied([[self.alice], [self.carol]])
        ballots, audit = self._published(election)
        payload = next(e["payload"] for e in audit["audit_log"] if e["event_type"] == "tally_round")
        del payload["round"], payload["iteration"]

        code, output = self._run(ballots, audit)

        self.assertEqual(code, 2, output)

        next(e for e in audit["audit_log"] if e["event_type"] == "tally_round")["payload"] = "1"

        code, output = self._run(ballots, audit)

        self.assertEqual(code, 2, output)
        self.assertIn("neither a round nor an iteration number", output)

    def test_files_of_the_wrong_shape_are_invalid_input_not_a_traceback(self) -> None:
        # Exit 1 is reserved for "the recount disagrees"; a wrapper must not read a bad download as that.
        election = self._tallied([[self.alice], [self.carol]])
        for what, reason, damage in (
            ("a ballot row that is not an object", "Cannot recount", lambda ballots, audit: ballots.update(ballots=[1])),
            ("an election that is not an object", "Cannot recount", lambda ballots, audit: audit.update(election=[])),
            (
                "an election without a manifest",
                "not a chain version 2 election",
                lambda ballots, audit: audit["election"].pop("config_manifest"),
            ),
        ):
            with self.subTest(what):
                ballots, audit = self._published(election)
                damage(ballots, audit)

                code, output = self._run(ballots, audit)

                self.assertEqual(code, 2, output)
                self.assertIn(reason, output)

    def test_a_download_that_cannot_be_read_is_invalid_input(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for what, content, reason in (
                ("absent", None, "cannot read"),
                ("cut off", "{", "cannot read"),
                ("a list", "[]", "must contain a JSON object"),
            ):
                with self.subTest(what):
                    path = Path(tmp, what)
                    if content is not None:
                        path.write_text(content)

                    code, output = run_as_script("verify-tally.py", ballots_file=str(path), audit_file=str(path))

                    self.assertEqual(code, 2, output)
                    self.assertIn(reason, output)

    def test_a_published_record_that_is_incomplete_or_repeated_fails(self) -> None:
        election = self._tallied([[self.alice], [self.carol]])

        def completed(audit: dict[str, Any]) -> dict[str, Any]:
            return next(e for e in audit["audit_log"] if e["event_type"] == "tally_completed")

        def first_round(audit: dict[str, Any]) -> dict[str, Any]:
            return next(e["payload"] for e in audit["audit_log"] if e["event_type"] == "tally_round")

        for reason, damage in (
            ("tally_round 1: quota: missing", lambda audit: first_round(audit).pop("quota")),
            ("2 tally_completed events", lambda audit: audit["audit_log"].append(completed(audit))),
            ("tally_completed: payload is not an object", lambda audit: completed(audit).update(payload=[])),
            ("tally_completed: eliminated missing", lambda audit: completed(audit)["payload"].pop("eliminated")),
        ):
            with self.subTest(reason):
                ballots, audit = self._published(election)
                damage(audit)

                code, output = self._run(ballots, audit)

                self.assertEqual(code, 1, output)
                self.assertIn(reason, output)
                self.assertIn("FAILED: 1 check(s) failed", output)

    def test_a_ballot_read_only_up_to_a_repeated_entry_is_named_and_the_script_runs_from_the_downloads(self) -> None:
        election = self._tallied([[self.alice], [self.carol]])
        ballots, audit = self._published(election)
        # What follows the repeat is not read, so the recount still equals the published one.
        ballots["ballots"][0]["ranking_candidate_ids"] *= 2

        with tempfile.TemporaryDirectory() as tmp:
            ballots_path, audit_path = Path(tmp, "public-ballots.json"), Path(tmp, "public-audit.json")
            ballots_path.write_text(json.dumps(ballots))
            audit_path.write_text(json.dumps(audit))
            code, output = run_as_script("verify-tally.py", ballots_file=str(ballots_path), audit_file=str(audit_path))

        self.assertEqual(code, 0, output)
        self.assertIn("read up to their first invalid entry: [0]", output)

    def test_an_untallied_election_prints_the_recount_and_exits_4(self) -> None:
        election = self._start_and_vote([[self.alice], [self.carol]])

        code, output = self._run(*self._published(election))

        self.assertEqual(code, 4, output)
        self.assertIn("Recounted", output)

    def test_an_election_under_another_rule_is_not_recounted(self) -> None:
        election = self._tallied([[self.alice], [self.carol]])
        ballots, audit = self._published(election)
        audit = copy.deepcopy(audit)
        audit["election"]["config_manifest"]["tally_rule"]["algorithm"] = "Meek STV (High-Precision Variant)"

        code, _ = self._run(ballots, audit)

        self.assertEqual(code, 2)

    def test_the_blt_file_lists_the_lot_and_recounts_to_the_published_result(self) -> None:
        election = self._tallied([[self.alice, self.bob], [self.carol], [self.carol, self.alice]])
        ballots, audit = self._published(election)

        with tempfile.TemporaryDirectory() as tmp:
            blt_path = Path(tmp, "election.blt")
            code, output = self._run(ballots, audit, blt=str(blt_path))
            self.assertEqual(code, 0, output)
            fixture = parse_blt(blt_path)
            tie_line = next(line for line in blt_path.read_text().splitlines() if line.startswith("[tie"))

        manifest = audit["election"]["config_manifest"]
        ids = [c["id"] for c in manifest["candidates"]]
        by_lot = sorted(manifest["candidates"], key=lambda c: c["tiebreak_uuid"])
        self.assertEqual(tie_line, "[tie " + " ".join(str(ids.index(c["id"]) + 1) for c in by_lot) + "]")
        # Droop has no groups; with none in play its count (here, tally_meek's on the file) is the published one.
        self.assertEqual(fixture.seats, manifest["number_of_seats"])
        recount = tally_meek(**fixture.tally_input())
        self.assertEqual([ids[i - 1] for i in recount["elected"]], election.tally_result["elected"])
        self.assertEqual(recount["quota"], election.tally_result["quota"])


class VerifyTallyInputTests(SimpleTestCase):
    """The script reads a file exactly as `tally_meek` reads its input: the same files count, the same are refused."""

    def _election(self, **overrides: Any) -> dict[str, Any]:
        return {
            "ballots": [
                {"weight": 3, "ranking": [1, 2]},
                {"weight": 2, "ranking": [2, 3]},
                {"weight": 2, "ranking": [3]},
            ],
            "candidates": cands(1, 2, 3),
            "seats": 2,
            "exclusion_groups": [group("g", 1, 1, 2)],
            **overrides,
        }

    def test_odd_inputs_the_tally_accepts_recount_to_the_same_records(self) -> None:
        script = verify_tally_script()
        accepted = {
            "a group member who is not a candidate": self._election(exclusion_groups=[group("g", 1, 1, 2, 99)]),
            "a cap stored as a string": self._election(exclusion_groups=[{**group("g", 1, 1, 2), "max_elected": "1"}]),
            "group members stored as strings": self._election(
                exclusion_groups=[{**group("g", 1), "candidate_ids": ["1", "2", "nobody"]}]
            ),
            "a weight stored as a string": self._election(
                ballots=[{"weight": "3", "ranking": [1, 2]}, {"weight": 4, "ranking": [3, 2]}]
            ),
            "a ballot without a weight": self._election(
                ballots=[{"weight": None, "ranking": [1, 2]}, {"weight": 4, "ranking": [3, 2]}]
            ),
            "a ranking that is not a list": self._election(
                ballots=[{"weight": 3, "ranking": None}, {"weight": 4, "ranking": [3, 2]}]
            ),
            # Skipped, so two groups listing the same one do not overlap.
            "group members outside the id range": self._election(
                exclusion_groups=[group("g", 1, 1, 2, -1, 1_000_001), group("h", 1, 3, -1, 1_000_001)]
            ),
        }
        for what, election in accepted.items():
            with self.subTest(what):
                result = tally_meek(**election)
                rounds, script_result = script_count(**election)

                self.assertEqual(len(rounds), len(result["rounds"]))
                for expected, published in zip(rounds, result["rounds"], strict=True):
                    self.assertEqual(script.compare_record(expected, published), [])
                for key in ("quota", "elected", "eliminated", "forced_excluded", "truncated_ballots"):
                    self.assertEqual(script_result[key], result[key], key)

    def test_inputs_the_tally_refuses_are_refused_by_the_script(self) -> None:
        refused = {
            "a cap above the seats": self._election(exclusion_groups=[group("g", 3, 1, 2)]),
            "a cap of 0": self._election(exclusion_groups=[group("g", 0, 1, 2)]),
            "a cap that is not a number": self._election(
                exclusion_groups=[{**group("g", 1, 1, 2), "max_elected": "many"}]
            ),
            "a candidate in two groups": self._election(exclusion_groups=[group("g", 1, 1, 2), group("h", 1, 2, 3)]),
            "a negative weight": self._election(ballots=[{"weight": -1, "ranking": [1]}]),
            "a weight above the limit": self._election(ballots=[{"weight": 1_000_001, "ranking": [1]}]),
            "a weight that is not a number": self._election(ballots=[{"weight": "heavy", "ranking": [1]}]),
        }
        for what, election in refused.items():
            with self.subTest(what):
                with self.assertRaises(ValueError):
                    tally_meek(**election)
                with self.assertRaises(ValueError):
                    script_count(**election)

    def test_a_manifest_the_rule_cannot_count_is_refused_and_says_why(self) -> None:
        script = verify_tally_script()
        alice = {"id": 1, "freeipa_username": "alice", "tiebreak_uuid": uuid_for(1)}
        bob = {"id": 2, "freeipa_username": "bob", "tiebreak_uuid": uuid_for(2)}
        manifest = {
            "number_of_seats": 1,
            "candidates": [alice, bob],
            "exclusion_groups": [],
            "tally_rule": {"max_iterations": 1000},
        }
        self.assertEqual(script.count(manifest, [])["result"]["quota"], "0.000000001")
        for reason, change in (
            ("number_of_seats must be a positive integer", {"number_of_seats": 0}),
            ("number_of_seats must be a positive integer", {"number_of_seats": True}),
            ("candidate ids must be unique integers", {"candidates": [alice, bob | {"id": 1}]}),
            ("candidate ids must be unique integers", {"candidates": [alice, bob | {"id": "2"}]}),
            ("tiebreak_uuid values", {"candidates": [alice, bob | {"tiebreak_uuid": uuid_for(1)}]}),
            ("tiebreak_uuid values", {"candidates": [alice, bob | {"tiebreak_uuid": ""}]}),
            ("max_iterations must be an integer", {"tally_rule": {"max_iterations": 0}}),
            ("max_iterations must be an integer", {"tally_rule": {"max_iterations": 1001}}),
            ("an exclusion group is not an object", {"exclusion_groups": ["alice and bob"]}),
        ):
            with self.subTest(reason=reason, change=change), self.assertRaisesRegex(ValueError, reason):
                script.count(manifest | change, [])

    def test_the_blt_file_leaves_out_weightless_and_unreadable_ballots_and_counts_the_unreadable(self) -> None:
        manifest = {
            "number_of_seats": 1,
            "candidates": [
                {"id": 5, "freeipa_username": "alice", "tiebreak_uuid": uuid_for(2)},
                {"id": 7, "freeipa_username": "bob", "tiebreak_uuid": uuid_for(1)},
            ],
        }
        ballots = [
            {"weight": 2, "ranking_candidate_ids": [7, 5]},
            {"weight": 0, "ranking_candidate_ids": [5]},
            {"weight": 1, "ranking_candidate_ids": []},
            # Read up to the first invalid entry: nothing is left of the first, [5] of the second.
            {"weight": 1, "ranking_candidate_ids": [99, 5]},
            {"weight": 3, "ranking_candidate_ids": [5, 5, 7]},
        ]

        with tempfile.TemporaryDirectory() as tmp:
            blt_path = Path(tmp, "election.blt")
            omitted = verify_tally_script().write_blt(manifest, ballots, str(blt_path))
            written = parse_blt(blt_path)

        self.assertEqual(omitted, 2)
        self.assertEqual(written.ballots, [(2, [2, 1]), (3, [1])])
