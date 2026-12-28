"""The audit log shows the tie-break lot the start entry records."""
import datetime

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.freeipa.user import FreeIPAUser
from core.models import AuditLogEntry, Candidate, Election
from core.tests.utils_test_data import login_as_freeipa, patch_freeipa_users, seed_row
from core.tokens import election_genesis_chain_hash


def _make_election(status: str) -> Election:
    now = timezone.now()
    return Election.objects.create(
        name=f"Tiebreak hardening test ({status})",
        description="",
        start_datetime=now - datetime.timedelta(days=2),
        end_datetime=now - datetime.timedelta(days=1),
        number_of_seats=1,
        status=status,
    )


def _make_candidate(election: Election, username: str = "alice") -> Candidate:
    return seed_row(Candidate,
        election=election,
        freeipa_username=username,
        nominated_by="nominator",
    )


class ElectionStartedAuditLogTemplateTests(TestCase):
    """Audit log template must render candidate tiebreak UUIDs from election_started payload."""

    def test_audit_log_renders_candidates_from_election_started(self) -> None:
        login_as_freeipa(self.client, "viewer")

        election = _make_election(Election.Status.closed)
        c1 = _make_candidate(election, username="alice")
        c2 = _make_candidate(election, username="charlie")

        genesis_hash = election_genesis_chain_hash(election.id)
        AuditLogEntry.objects.create(
            election=election,
            event_type="election_started",
            payload={
                "eligible_voters": 2,
                "emailed": 2,
                "skipped": 0,
                "failures": 0,
                "genesis_chain_hash": genesis_hash,
                "candidates": [
                    {"id": c1.id, "freeipa_username": "alice", "tiebreak_uuid": str(c1.tiebreak_uuid)},
                    {"id": c2.id, "freeipa_username": "charlie", "tiebreak_uuid": str(c2.tiebreak_uuid)},
                ],
            },
            is_public=True,
        )

        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})
        with patch_freeipa_users(viewer):
            resp = self.client.get(reverse("election-audit-log", args=[election.id]))
            api_resp = self.client.get(
                reverse("api-election-audit-log", args=[election.id]),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'data-election-audit-log-root')
        self.assertContains(resp, reverse("api-election-audit-log", args=[election.id]))
        self.assertEqual(api_resp.status_code, 200)
        event_payload = api_resp.json()["audit_log"]["items"][0]["payload"]
        self.assertEqual(
            event_payload,
            {
                "genesis_chain_hash": genesis_hash,
                "candidates": [
                    {"id": c1.id, "freeipa_username": "alice", "tiebreak_uuid": str(c1.tiebreak_uuid)},
                    {"id": c2.id, "freeipa_username": "charlie", "tiebreak_uuid": str(c2.tiebreak_uuid)},
                ],
            },
        )

