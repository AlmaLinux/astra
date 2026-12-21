
import datetime
import json
import re
from unittest.mock import patch

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.elections_services.close_tally import tally_election
from core.elections_services.manifest import ELECTION_TALLY_ALGORITHM_NAME, ELECTION_TALLY_ALGORITHM_VERSION
from core.freeipa.user import FreeIPAUser
from core.models import AuditLogEntry, Ballot, Candidate, Election
from core.permissions import ASTRA_ADD_ELECTION
from core.tests.ballot_chain import compute_chain_hash
from core.tests.utils_test_data import (
    grant_permission,
    login_as_freeipa,
    make_freeipa_user,
    patch_freeipa_users,
    seed_row,
)
from core.tokens import election_genesis_chain_hash
from core.views_elections._helpers import _elected_candidate_display


class ElectionAuditLogPageTests(TestCase):
    def test_election_detail_shows_audit_log_button_when_tallied(self) -> None:
        login_as_freeipa(self.client, "viewer")

        now = timezone.now()
        election = Election.objects.create(
            name="Audit election",
            description="",
            start_datetime=now - datetime.timedelta(days=2),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.tallied,
            tally_result={"quota": "1", "elected": [], "eliminated": [], "forced_excluded": [], "rounds": []},
        )
        seed_row(Candidate,
            election=election,
            freeipa_username="alice",
            nominated_by="nominator",
        )

        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})
        alice = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": []})
        nominator = FreeIPAUser("nominator", {"uid": ["nominator"], "memberof_group": []})

        with patch_freeipa_users(viewer, alice, nominator):
            resp = self.client.get(reverse("election-detail", args=[election.id]))

        self.assertEqual(resp.status_code, 200)

        audit_url = reverse("election-audit-log", args=[election.id])
        ballots_url = reverse("election-public-ballots", args=[election.id])
        audit_json_url = reverse("election-public-audit", args=[election.id])

        self.assertContains(resp, f'data-election-audit-log-url="{audit_url}"')

        # Keep the Audit Log URL above the existing download URLs in the action-card shell.
        html = resp.content.decode("utf-8")
        self.assertLess(html.find(audit_url), html.find(ballots_url))
        self.assertLess(html.find(audit_url), html.find(audit_json_url))

    def test_audit_log_page_is_vue_shell_without_context_builder(self) -> None:
        login_as_freeipa(self.client, "viewer")

        now = timezone.now()
        election = Election.objects.create(
            name="Audit log shell",
            description="",
            start_datetime=now - datetime.timedelta(days=2),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.closed,
        )

        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})
        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer),
            patch("core.views_elections.audit._audit_log_page") as audit_log_page,
            patch("core.views_elections.audit._audit_summary") as audit_summary,
        ):
            resp = self.client.get(reverse("election-audit-log", args=[election.id]))

        self.assertEqual(resp.status_code, 200)
        audit_log_page.assert_not_called()
        audit_summary.assert_not_called()
        self.assertContains(resp, 'data-election-audit-log-root')
        self.assertContains(resp, reverse("api-election-audit-log", args=[election.id]))
        self.assertContains(resp, reverse("api-election-audit-summary", args=[election.id]))

    def _shell(self, election: Election) -> str:
        login_as_freeipa(self.client, "viewer")
        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
            return self.client.get(reverse("election-audit-log", args=[election.id])).content.decode()

    def _closed_election(self, **fields: object) -> Election:
        now = timezone.now()
        return Election.objects.create(
            name="Versioned audit log",
            description="",
            start_datetime=now - datetime.timedelta(days=2),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            **fields,
        )

    def test_a_closed_untallied_election_shows_the_rules_it_will_be_counted_with(self) -> None:
        # tally_result is empty until the tally, which used to make the page claim "Unknown" and 1.0.
        html = self._shell(self._closed_election(status=Election.Status.closed))

        self.assertIn(f'data-election-audit-algorithm-name="{ELECTION_TALLY_ALGORITHM_NAME}"', html)
        self.assertIn(
            f'data-election-audit-algorithm-version="{ELECTION_TALLY_ALGORITHM_VERSION}"', html
        )
        self.assertIn(
            reverse("election-algorithm-version", args=[ELECTION_TALLY_ALGORITHM_VERSION]), html
        )

    def test_a_tally_without_a_stored_version_links_the_1_0_page(self) -> None:
        election = self._closed_election(status=Election.Status.tallied, tally_result={"elected": []})

        html = self._shell(election)

        self.assertIn('data-election-audit-algorithm-version="1.0"', html)
        self.assertIn('data-election-audit-algorithm-name="Meek STV (High-Precision Variant)"', html)
        self.assertIn(reverse("election-algorithm-version", args=["1.0"]), html)

    def test_audit_log_api_returns_timeline_with_tally_rounds(self) -> None:
        login_as_freeipa(self.client, "viewer")

        now = timezone.now()
        election = Election.objects.create(
            name="Audit log timeline",
            description="",
            start_datetime=now - datetime.timedelta(days=2),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.closed,
        )
        c1 = seed_row(Candidate,
            election=election,
            freeipa_username="alice",
            nominated_by="nominator",
        )
        ballot_hash = Ballot.compute_hash(
            election_id=election.id,
            credential_public_id="cred-1",
            ranking=[c1.id],
            weight=1,
            nonce="0" * 32,
        )
        genesis_hash = election_genesis_chain_hash(election.id)
        chain_hash = compute_chain_hash(previous_chain_hash=genesis_hash, ballot_hash=ballot_hash)
        Ballot.objects.create(
            election=election,
            credential_public_id="cred-1",
            ranking=[c1.id],
            weight=1,
            ballot_hash=ballot_hash,
            previous_chain_hash=genesis_hash,
            chain_hash=chain_hash,
        )

        tally_election(election=election, confirm_without_quorum=True)
        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.tallied)

        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})
        with patch_freeipa_users(viewer, make_freeipa_user("alice"), make_freeipa_user("nominator")):
            page_resp = self.client.get(reverse("election-audit-log", args=[election.id]))
            api_resp = self.client.get(reverse("api-election-audit-log", args=[election.id]), HTTP_ACCEPT="application/json")
            summary_resp = self.client.get(reverse("api-election-audit-summary", args=[election.id]), HTTP_ACCEPT="application/json")

        self.assertEqual(page_resp.status_code, 200)
        self.assertContains(page_resp, 'data-election-audit-log-root')
        self.assertNotContains(page_resp, "Iteration 1")

        self.assertEqual(api_resp.status_code, 200)
        payload = api_resp.json()
        event_text = "\n".join(str(item.get("summary_text") or "") for item in payload["audit_log"]["items"])
        # The Meek tally always emits iteration summaries.
        self.assertIn("Iteration 1", event_text)
        # Candidate IDs should not appear in summaries/audit text.
        self.assertNotIn(f"(#{c1.id})", event_text)
        # Quota is the votes held by continuing candidates / (seats + 1) = 1 / 2, plus 10^-9.
        self.assertEqual(summary_resp.status_code, 200)
        self.assertEqual(str(summary_resp.json()["summary"]["quota"]), "0.500000001")

    def test_audit_log_shows_full_name_and_username_for_elected_candidates_in_both_sections(self) -> None:
        login_as_freeipa(self.client, "viewer")

        now = timezone.now()
        election = Election.objects.create(
            name="Audit log elected display",
            description="",
            start_datetime=now - datetime.timedelta(days=2),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.tallied,
            tally_result={
                "quota": "1",
                "elected": [],
                "eliminated": [],
                "forced_excluded": [],
                "rounds": [],
            },
        )
        candidate = seed_row(Candidate,
            election=election,
            freeipa_username="alice",
            nominated_by="nominator",
        )
        election.tally_result = {
            "quota": "1",
            "elected": [candidate.id],
            "eliminated": [],
            "forced_excluded": [],
            "rounds": [],
        }
        election.save(update_fields=["tally_result"])

        AuditLogEntry.objects.create(
            election=election,
            event_type="tally_completed",
            payload={"elected": [candidate.id]},
            is_public=True,
        )

        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})
        alice = FreeIPAUser("alice", {"uid": ["alice"], "cn": ["Alice Candidate"], "memberof_group": []})

        with patch_freeipa_users(viewer, alice):
            page_resp = self.client.get(reverse("election-audit-log", args=[election.id]))
            api_resp = self.client.get(reverse("api-election-audit-log", args=[election.id]), HTTP_ACCEPT="application/json")
            summary_resp = self.client.get(reverse("api-election-audit-summary", args=[election.id]), HTTP_ACCEPT="application/json")

        self.assertEqual(page_resp.status_code, 200)
        self.assertContains(page_resp, 'data-election-audit-log-root')
        self.assertNotContains(page_resp, "Alice Candidate")

        self.assertEqual(api_resp.status_code, 200)
        completed = next(item for item in api_resp.json()["audit_log"]["items"] if item["event_type"] == "tally_completed")
        self.assertEqual(completed["elected_users"], [{"username": "alice", "full_name": "Alice Candidate"}])

        self.assertEqual(summary_resp.status_code, 200)
        self.assertEqual(summary_resp.json()["summary"]["tally_elected_users"], [{"username": "alice", "full_name": "Alice Candidate"}])

    def test_summary_lists_the_candidate_ids_verify_ballot_hash_needs(self) -> None:
        login_as_freeipa(self.client, "viewer")
        election = self._closed_election(status=Election.Status.closed)
        bob = seed_row(Candidate, election=election, freeipa_username="bob", nominated_by="nominator")
        alice = seed_row(Candidate, election=election, freeipa_username="alice", nominated_by="nominator")

        with patch_freeipa_users(make_freeipa_user("viewer")):
            resp = self.client.get(reverse("api-election-audit-summary", args=[election.id]), HTTP_ACCEPT="application/json")

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            resp.json()["summary"]["candidates"],
            [{"id": alice.id, "username": "alice"}, {"id": bob.id, "username": "bob"}],
        )

    def test_tally_round_keeps_previous_round_elected_candidate_marked_elected(self) -> None:
        login_as_freeipa(self.client, "viewer")

        now = timezone.now()
        election = Election.objects.create(
            name="Audit log cumulative elected",
            description="",
            start_datetime=now - datetime.timedelta(days=2),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.tallied,
            tally_result={"quota": "1", "elected": [], "eliminated": [], "forced_excluded": [], "rounds": []},
        )
        candidate = seed_row(Candidate,
            election=election,
            freeipa_username="alice",
            nominated_by="nominator",
        )

        round_one = AuditLogEntry.objects.create(
            election=election,
            event_type="tally_round",
            payload={
                "round": 1,
                "iteration": 1,
                "retained_totals": {str(candidate.id): "1.0000"},
                "retention_factors": {str(candidate.id): "1.0000"},
                "elected": [candidate.id],
                "eliminated": None,
            },
            is_public=True,
        )
        round_two = AuditLogEntry.objects.create(
            election=election,
            event_type="tally_round",
            payload={
                "round": 2,
                "iteration": 2,
                "retained_totals": {str(candidate.id): "1.0000"},
                "retention_factors": {str(candidate.id): "1.0000"},
                "elected": [],
                "eliminated": None,
            },
            is_public=True,
        )
        AuditLogEntry.objects.filter(id=round_one.id).update(timestamp=now - datetime.timedelta(minutes=2))
        AuditLogEntry.objects.filter(id=round_two.id).update(timestamp=now - datetime.timedelta(minutes=1))

        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
            api_resp = self.client.get(reverse("api-election-audit-log", args=[election.id]), HTTP_ACCEPT="application/json")

        self.assertEqual(api_resp.status_code, 200)

        events = api_resp.json()["audit_log"]["items"]
        round_two_event = next(
            event
            for event in events
            if event.get("event_type") == "tally_round" and event["payload"].get("round") == 2
        )
        candidate_row = next(row for row in round_two_event["round_rows"] if row["candidate_id"] == candidate.id)

        self.assertTrue(candidate_row["is_elected"])
        self.assertFalse(candidate_row["is_eliminated"])
        self.assertNotIn("candidate_profile_url", candidate_row)

    def test_tally_round_keeps_candidates_out_of_the_count_marked_eliminated(self) -> None:
        login_as_freeipa(self.client, "viewer")

        now = timezone.now()
        election = Election.objects.create(
            name="Audit log cumulative eliminated",
            description="",
            start_datetime=now - datetime.timedelta(days=2),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.tallied,
            tally_result={"quota": "1", "elected": [], "eliminated": [], "forced_excluded": [], "rounds": []},
        )
        winner, lowest, doomed, last = (
            seed_row(Candidate, election=election, freeipa_username=name, nominated_by="nominator")
            for name in ("alice", "bob", "carol", "dave")
        )
        ids = [winner.id, lowest.id, doomed.id, last.id]

        def tally_round(number: int, **events: object) -> None:
            payload: dict[str, object] = {
                "round": number,
                "iteration": number,
                "retained_totals": {str(cid): "1.000000000" for cid in ids},
                "retention_factors": {str(cid): "1.000000000" for cid in ids},
                "elected": [],
                "eliminated": None,
                "forced_exclusions": [],
                "defeated_remaining": [],
                **events,
            }
            entry = AuditLogEntry.objects.create(election=election, event_type="tally_round", payload=payload, is_public=True)
            AuditLogEntry.objects.filter(id=entry.id).update(timestamp=now - datetime.timedelta(minutes=10 - number))

        # bob is eliminated in round 1, carol leaves under a group limit in round 2, dave is eliminated
        # at the end of the count in round 3.
        tally_round(1, eliminated=lowest.id)
        tally_round(2, elected=[winner.id], forced_exclusions=[{"candidate_id": doomed.id, "triggered_by": winner.id}])
        tally_round(3, defeated_remaining=[last.id])

        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
            api_resp = self.client.get(reverse("api-election-audit-log", args=[election.id]), HTTP_ACCEPT="application/json")
        self.assertEqual(api_resp.status_code, 200)

        eliminated_by_round = {
            event["payload"]["round"]: {
                row["candidate_username"] for row in event["round_rows"] if row["is_eliminated"]
            }
            for event in api_resp.json()["audit_log"]["items"]
            if event["event_type"] == "tally_round"
        }
        self.assertEqual(eliminated_by_round, {1: {"bob"}, 2: {"bob", "carol"}, 3: {"bob", "carol", "dave"}})

    def test_audit_log_page_loads_payloads_only_for_the_entries_on_the_page(self) -> None:
        login_as_freeipa(self.client, "viewer")

        now = timezone.now()
        election = Election.objects.create(
            name="Audit log many rounds",
            description="",
            start_datetime=now - datetime.timedelta(days=2),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.tallied,
            tally_result={"quota": "1", "elected": [], "eliminated": [], "forced_excluded": [], "rounds": []},
        )
        candidate = seed_row(Candidate, election=election, freeipa_username="alice", nominated_by="nominator")
        for round_number in range(1, 91):
            AuditLogEntry.objects.create(
                election=election,
                event_type="tally_round",
                payload={
                    "round": round_number,
                    "iteration": round_number,
                    "retained_totals": {str(candidate.id): "1.0000"},
                    "retention_factors": {str(candidate.id): "1.0000"},
                    "elected": [candidate.id] if round_number == 1 else [],
                    "eliminated": None,
                },
                is_public=True,
            )

        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})
        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer),
            CaptureQueriesContext(connection) as queries,
        ):
            resp = self.client.get(reverse("api-election-audit-log", args=[election.id]), HTTP_ACCEPT="application/json")

        self.assertEqual(resp.status_code, 200)
        items = resp.json()["audit_log"]["items"]
        self.assertEqual(len(items), 60)
        # The elected mark of a round depends on earlier rounds, including ones off this page.
        oldest_on_page = min(items, key=lambda item: item["payload"]["round"])
        self.assertTrue(all(row["is_elected"] for row in oldest_on_page["round_rows"]))
        # Whole payloads (retained totals of every round) are fetched for the page's entries only.
        for query in queries.captured_queries:
            select_list = query["sql"].split(" FROM ")[0]
            if re.search(r'"core_auditlogentry"\."payload"(?! ->)', select_list):
                self.assertIn('"core_auditlogentry"."id" IN', query["sql"])

    def test_elected_candidate_display_returns_only_identity_fields(self) -> None:
        users_by_username = {
            "alice": FreeIPAUser("alice", {"uid": ["alice"], "cn": ["Alice Candidate"], "memberof_group": []})
        }

        winners = _elected_candidate_display(
            [1],
            candidate_username_by_id={1: "alice"},
            users_by_username=users_by_username,
        )

        self.assertEqual(winners, [{"username": "alice", "full_name": "Alice Candidate"}])

    def test_audit_log_page_renders_tally_sankey_chart(self) -> None:
        login_as_freeipa(self.client, "viewer")

        now = timezone.now()
        election = Election.objects.create(
            name="Audit log sankey",
            description="",
            start_datetime=now - datetime.timedelta(days=2),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.closed,
        )
        c1 = seed_row(Candidate,
            election=election,
            freeipa_username="alice",
            nominated_by="nominator",
        )
        ballot_hash = Ballot.compute_hash(
            election_id=election.id,
            credential_public_id="cred-1",
            ranking=[c1.id],
            weight=1,
            nonce="0" * 32,
        )
        genesis_hash = election_genesis_chain_hash(election.id)
        chain_hash = compute_chain_hash(previous_chain_hash=genesis_hash, ballot_hash=ballot_hash)
        Ballot.objects.create(
            election=election,
            credential_public_id="cred-1",
            ranking=[c1.id],
            weight=1,
            ballot_hash=ballot_hash,
            previous_chain_hash=genesis_hash,
            chain_hash=chain_hash,
        )

        tally_election(election=election, confirm_without_quorum=True)
        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.tallied)

        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})
        with patch_freeipa_users(viewer, make_freeipa_user("alice"), make_freeipa_user("nominator")):
            page_resp = self.client.get(reverse("election-audit-log", args=[election.id]))
            api_resp = self.client.get(reverse("api-election-audit-log", args=[election.id]), HTTP_ACCEPT="application/json")
            summary_resp = self.client.get(reverse("api-election-audit-summary", args=[election.id]), HTTP_ACCEPT="application/json")

        self.assertEqual(page_resp.status_code, 200)
        self.assertContains(page_resp, 'data-election-audit-log-root')
        self.assertContains(page_resp, "chartjs-chart-sankey.js", html=False)
        self.assertNotContains(page_resp, "Tally round 1")

        self.assertEqual(api_resp.status_code, 200)
        self.assertTrue(
            any(
                item["event_type"] == "tally_round" and item["payload"].get("round") == 1
                for item in api_resp.json()["audit_log"]["items"]
            )
        )

        self.assertEqual(summary_resp.status_code, 200)
        self.assertGreater(len(summary_resp.json()["summary"]["sankey_flows"]), 0)

    def test_audit_log_groups_ballot_submissions_by_day_for_managers(self) -> None:
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)

        now = timezone.now()
        election = Election.objects.create(
            name="Long election",
            description="",
            start_datetime=now - datetime.timedelta(days=10),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.closed,
        )

        day1 = (now - datetime.timedelta(days=3)).replace(hour=10, minute=0, second=0, microsecond=0)
        day2 = (now - datetime.timedelta(days=2)).replace(hour=11, minute=0, second=0, microsecond=0)

        e1 = AuditLogEntry.objects.create(
            election=election,
            event_type="ballot_submitted",
            payload={"ballot_hash": "hash-1"},
            is_public=False,
        )
        e2 = AuditLogEntry.objects.create(
            election=election,
            event_type="ballot_submitted",
            payload={"ballot_hash": "hash-2"},
            is_public=False,
        )
        e3 = AuditLogEntry.objects.create(
            election=election,
            event_type="ballot_submitted",
            payload={"ballot_hash": "hash-3"},
            is_public=False,
        )
        e4 = AuditLogEntry.objects.create(
            election=election,
            event_type="ballot_submitted",
            payload={"ballot_hash": "hash-4"},
            is_public=False,
        )

        AuditLogEntry.objects.filter(id=e1.id).update(timestamp=day1)
        AuditLogEntry.objects.filter(id=e2.id).update(timestamp=day1 + datetime.timedelta(hours=1))
        AuditLogEntry.objects.filter(id=e3.id).update(timestamp=day1 + datetime.timedelta(hours=2))
        AuditLogEntry.objects.filter(id=e4.id).update(timestamp=day2)

        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=admin):
            page_resp = self.client.get(reverse("election-audit-log", args=[election.id]))
            api_resp = self.client.get(reverse("api-election-audit-log", args=[election.id]), HTTP_ACCEPT="application/json")

        self.assertEqual(page_resp.status_code, 200)
        self.assertContains(page_resp, 'data-election-audit-log-root')
        self.assertNotContains(page_resp, "hash-1")

        self.assertEqual(api_resp.status_code, 200)
        payload = api_resp.json()
        self.assertTrue(
            any(item["event_type"] == "ballots_submitted_summary" for item in payload["audit_log"]["items"])
        )
        summaries = [
            item for item in payload["audit_log"]["items"] if item["event_type"] == "ballots_submitted_summary"
        ]
        self.assertEqual(sorted(item["ballots_count"] for item in summaries), [1, 3])
        self.assertNotIn("hash-", json.dumps(summaries))
        # A day's item carries the date and count only: no per-ballot time, not even the first or last.
        for item in summaries:
            self.assertEqual(
                set(item), {"timestamp", "event_type", "payload", "ballot_date", "ballots_count"}
            )
            self.assertEqual(item["timestamp"], f"{item['ballot_date']}T00:00:00+00:00")

    def test_audit_log_renders_election_closed_and_anonymized_events_prettily(self) -> None:
        login_as_freeipa(self.client, "viewer")

        now = timezone.now()
        election = Election.objects.create(
            name="Closed election",
            description="",
            start_datetime=now - datetime.timedelta(days=2),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.closed,
        )

        # Create election_closed event
        AuditLogEntry.objects.create(
            election=election,
            event_type="election_closed",
            payload={"chain_head": "a" * 64},
            is_public=True,
        )

        # Create election_anonymized event
        AuditLogEntry.objects.create(
            election=election,
            event_type="election_anonymized",
            payload={"credentials_affected": 5, "emails_scrubbed": 10},
            is_public=True,
        )

        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
            page_resp = self.client.get(reverse("election-audit-log", args=[election.id]))
            api_resp = self.client.get(reverse("api-election-audit-log", args=[election.id]), HTTP_ACCEPT="application/json")

        self.assertEqual(page_resp.status_code, 200)
        self.assertContains(page_resp, 'data-election-audit-log-root')
        self.assertNotContains(page_resp, "aaaaaaaaaaaaaaaa")

        self.assertEqual(api_resp.status_code, 200)
        events = api_resp.json()["audit_log"]["items"]
        closed = next(item for item in events if item["event_type"] == "election_closed")
        self.assertNotIn("title", closed)
        self.assertEqual(closed["payload"]["chain_head"], "a" * 64)

        anonymized = next(item for item in events if item["event_type"] == "election_anonymized")
        self.assertEqual(anonymized["payload"]["credentials_affected"], 5)
        self.assertEqual(anonymized["payload"]["emails_scrubbed"], 10)

    def _timeline(self, election: Election, *, manager: bool) -> dict[str, dict[str, object]]:
        """The audit log API's items by event type (each type is written once in these tests)."""
        username = "admin" if manager else "viewer"
        login_as_freeipa(self.client, username)
        if manager:
            grant_permission(username, ASTRA_ADD_ELECTION)
        user = FreeIPAUser(username, {"uid": [username], "memberof_group": []})
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=user):
            response = self.client.get(
                reverse("api-election-audit-log", args=[election.id]), HTTP_ACCEPT="application/json"
            )
        self.assertEqual(response.status_code, 200)
        return {item["event_type"]: item for item in response.json()["audit_log"]["items"]}

    def test_audit_log_api_serves_the_payload_of_every_event_the_page_shows(self) -> None:
        election = self._closed_election(status=Election.Status.closed)
        manifest = {"number_of_seats": 1, "quorum": 20}
        for event_type, payload, is_public in (
            ("chain_head_checkpoint", {"chain_head": "c" * 64}, True),
            (
                "election_started",
                {
                    "genesis_chain_hash": "g" * 64,
                    "chain_version": 2,
                    "config_manifest_sha256": "d" * 64,
                    "config_manifest": manifest,
                    "candidates": [],
                },
                True,
            ),
            ("rekor_attestation_disabled", {}, True),
            ("rekor_attestation_failed", {"error_type": "Timeout"}, True),
            ("election_credentials_delivered", {"eligible_voters": 9, "emailed": 7, "skipped": 1, "failures": 1}, False),
            ("election_auto_start_failed", {"scheduled_for": "2026-01-01T00:00:00+00:00", "reason": "no candidates"}, False),
            ("election_close_failed", {"error": "boom", "error_type": "ElectionError"}, False),
            ("tally_failed", {"error": "bust", "error_type": "ElectionError"}, False),
            ("election_hidden", {"actor": "admin", "previous_status": "closed"}, False),
            ("tally_round", {"round": 1, "iteration": 1, "quota": "2.5", "retained_totals": {}}, True),
        ):
            AuditLogEntry.objects.create(election=election, event_type=event_type, payload=payload, is_public=is_public)

        manager_view = self._timeline(election, manager=True)

        self.assertEqual(manager_view["chain_head_checkpoint"]["payload"], {"chain_head": "c" * 64})
        started = manager_view["election_started"]["payload"]
        self.assertEqual(
            {key: started[key] for key in ("chain_version", "config_manifest_sha256", "number_of_seats", "quorum")},
            {"chain_version": 2, "config_manifest_sha256": "d" * 64, "number_of_seats": 1, "quorum": 20},
        )
        self.assertNotIn("config_manifest", started)
        self.assertEqual(
            manager_view["election_credentials_delivered"]["payload"],
            {"eligible_voters": 9, "emailed": 7, "skipped": 1, "failures": 1},
        )
        self.assertEqual(
            manager_view["election_auto_start_failed"]["payload"],
            {"scheduled_for": "2026-01-01T00:00:00+00:00", "reason": "no candidates"},
        )
        for event_type in ("election_close_failed", "tally_failed"):
            self.assertEqual(manager_view[event_type]["payload"]["error"], "boom" if "close" in event_type else "bust")
        self.assertEqual(manager_view["tally_round"]["payload"]["quota"], "2.5")
        self.assertIn("election_hidden", manager_view)

        public_view = self._timeline(election, manager=False)
        for private in (
            "election_credentials_delivered",
            "election_auto_start_failed",
            "election_close_failed",
            "tally_failed",
            "election_hidden",
        ):
            self.assertNotIn(private, public_view)
        # Only the event name goes out for the failed attempt: its error type stays out of the public log.
        self.assertEqual(public_view["rekor_attestation_failed"]["payload"], {})

    def test_audit_log_api_says_which_attested_entries_are_recorded_in_rekor(self) -> None:
        election = self._closed_election(status=Election.Status.closed)
        recorded = AuditLogEntry.objects.create(
            election=election, event_type="election_started", payload={}, is_public=True
        )
        AuditLogEntry.objects.filter(pk=recorded.pk).update(
            rekor_log_id="uuid-1",
            rekor_endpoint="https://rekor.example",
            rekor_log_index=77,
            rekor_integrated_time=datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.UTC),
        )
        AuditLogEntry.objects.create(election=election, event_type="election_closed", payload={}, is_public=True)
        AuditLogEntry.objects.create(election=election, event_type="election_anonymized", payload={}, is_public=True)

        timeline = self._timeline(election, manager=False)

        self.assertEqual(
            timeline["election_started"]["rekor"],
            {
                "is_recorded": True,
                "log_id": "uuid-1",
                "endpoint": "https://rekor.example",
                "log_index": 77,
                "integrated_time": "2026-01-02T03:04:05+00:00",
            },
        )
        self.assertEqual(timeline["election_closed"]["rekor"], {"is_recorded": False})
        self.assertNotIn("rekor", timeline["election_anonymized"])

    def test_audit_log_hides_quorum_reached_for_non_managers(self) -> None:
        login_as_freeipa(self.client, "viewer")

        now = timezone.now()
        election = Election.objects.create(
            name="Quorum privacy election",
            description="",
            start_datetime=now - datetime.timedelta(days=2),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.closed,
        )

        AuditLogEntry.objects.create(
            election=election,
            event_type="quorum_reached",
            payload={"quorum_percent": 50},
            is_public=True,
        )
        AuditLogEntry.objects.create(
            election=election,
            event_type="election_closed",
            payload={
                "chain_head": "b" * 64,
                "credentials_affected": 9,
                "emails_scrubbed": 8,
            },
            is_public=True,
        )

        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
            page_resp = self.client.get(reverse("election-audit-log", args=[election.id]))
            api_resp = self.client.get(reverse("api-election-audit-log", args=[election.id]), HTTP_ACCEPT="application/json")

        self.assertEqual(page_resp.status_code, 200)
        self.assertContains(page_resp, 'data-election-audit-log-root')
        self.assertNotContains(page_resp, "Quorum reached")

        self.assertEqual(api_resp.status_code, 200)
        events = api_resp.json()["audit_log"]["items"]
        self.assertNotIn("quorum_reached", {item["event_type"] for item in events})
        closed = next(item for item in events if item["event_type"] == "election_closed")
        self.assertEqual(closed["payload"]["chain_head"], "b" * 64)
        self.assertTrue(closed["payload"]["credentials_affected"])
        self.assertTrue(closed["payload"]["emails_scrubbed"])

    def test_audit_log_shows_election_anonymized_counts_for_managers(self) -> None:
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)

        now = timezone.now()
        election = Election.objects.create(
            name="Anonymized manager visibility election",
            description="",
            start_datetime=now - datetime.timedelta(days=2),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.closed,
        )

        AuditLogEntry.objects.create(
            election=election,
            event_type="election_anonymized",
            payload={"credentials_affected": 5, "emails_scrubbed": 10},
            is_public=False,
        )

        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=admin):
            page_resp = self.client.get(reverse("election-audit-log", args=[election.id]))
            api_resp = self.client.get(reverse("api-election-audit-log", args=[election.id]), HTTP_ACCEPT="application/json")

        self.assertEqual(page_resp.status_code, 200)
        self.assertContains(page_resp, 'data-election-audit-log-root')
        self.assertNotContains(page_resp, "Election anonymized")

        self.assertEqual(api_resp.status_code, 200)
        anonymized = next(item for item in api_resp.json()["audit_log"]["items"] if item["event_type"] == "election_anonymized")
        self.assertEqual(anonymized["payload"]["credentials_affected"], 5)
        self.assertEqual(anonymized["payload"]["emails_scrubbed"], 10)

    def test_audit_log_shows_quorum_reached_for_election_managers(self) -> None:
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)

        now = timezone.now()
        election = Election.objects.create(
            name="Quorum manager visibility election",
            description="",
            start_datetime=now - datetime.timedelta(days=2),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.closed,
        )

        AuditLogEntry.objects.create(
            election=election,
            event_type="quorum_reached",
            payload={"quorum_percent": 50},
            is_public=True,
        )
        AuditLogEntry.objects.create(
            election=election,
            event_type="election_closed",
            payload={
                "chain_head": "e" * 64,
                "credentials_affected": 12,
                "emails_scrubbed": 10,
            },
            is_public=True,
        )

        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=admin):
            page_resp = self.client.get(reverse("election-audit-log", args=[election.id]))
            api_resp = self.client.get(reverse("api-election-audit-log", args=[election.id]), HTTP_ACCEPT="application/json")

        self.assertEqual(page_resp.status_code, 200)
        self.assertContains(page_resp, 'data-election-audit-log-root')
        self.assertNotContains(page_resp, "Quorum reached")

        self.assertEqual(api_resp.status_code, 200)
        events = api_resp.json()["audit_log"]["items"]
        self.assertIn("quorum_reached", {item["event_type"] for item in events})
        closed = next(item for item in events if item["event_type"] == "election_closed")
        self.assertEqual(closed["payload"], {"chain_head": "e" * 64})
