import datetime
import json
from unittest.mock import ANY, MagicMock, patch

from django.conf import settings
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from post_office.models import Email, EmailTemplate

from core.elections_eligibility import VoteWeightLine
from core.elections_services import ElectionError, ElectionNotOpenError
from core.elections_services.ballots import submit_ballot
from core.elections_services.close_tally import extend_election_end_datetime
from core.elections_services.emails import resolve_election_email_recipients
from core.elections_services.manifest import ELECTION_TALLY_ALGORITHM_NAME, ELECTION_TALLY_ALGORITHM_VERSION
from core.freeipa.client import clear_freeipa_service_client_cache
from core.freeipa.exceptions import FreeIPAUnavailableError
from core.freeipa.user import FreeIPAUser
from core.models import (
    AuditLogEntry,
    Ballot,
    Candidate,
    Election,
    ElectionRoll,
    ExclusionGroup,
    ExclusionGroupCandidate,
    FreeIPAPermissionGrant,
    MailRun,
    Membership,
    MembershipType,
    MembershipTypeCategory,
    Organization,
    VotingCredential,
)
from core.permissions import ASTRA_ADD_ELECTION, ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE
from core.tests.ballot_chain import compute_chain_hash
from core.tests.test_election_email_tracking_check import TRACKING_HTML
from core.tests.utils_test_data import (
    FAR_FUTURE,
    deliver_mail_runs_inline,
    ensure_core_categories,
    grant_permission,
    login_as_freeipa,
    make_freeipa_user,
    patch_election_groups,
    patch_freeipa_users,
    seed_row,
)
from core.tokens import election_genesis_chain_hash
from core.views_elections.vote import _parse_vote_payload
from core.views_send_mail import _CSV_SESSION_KEY


class ElectionsApiTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        # Sending to a voter list would otherwise warm the user cache from the whole FreeIPA directory.
        self.enterContext(patch("core.freeipa.user.FreeIPAUser.warm_user_cache"))

    def test_vote_payload_accepts_json_username_ranking_fallback(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="JSON fallback election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )
        candidate = seed_row(Candidate,
            election=election,
            freeipa_username="alice",
            nominated_by="nominator",
        )
        request = RequestFactory().post(
            reverse("api-election-vote-submit", args=[election.id]),
            data=json.dumps({"credential_public_id": "cred-1", "ranking": [], "ranking_usernames": "alice"}),
            content_type="application/json",
        )

        credential_public_id, ranking = _parse_vote_payload(request, election=election)

        self.assertEqual(credential_public_id, "cred-1")
        self.assertEqual(ranking, [candidate.id])

    def test_election_detail_page_api_returns_data_only_for_draft_manager(self) -> None:
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)

        now = timezone.now()
        election = Election.objects.create(
            name="Board election",
            description="Elect the board",
            url="https://example.com/elections/board",
            start_datetime=now + datetime.timedelta(days=2),
            end_datetime=now + datetime.timedelta(days=3),
            number_of_seats=2,
            quorum=25,
            eligible_group_cn="board-voters",
            status=Election.Status.draft,
        )

        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=admin):
            response = self.client.get(
                reverse("api-election-detail-page", args=[election.id]),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertEqual(payload["election"]["id"], election.id)
        self.assertEqual(payload["election"]["name"], "Board election")
        self.assertEqual(payload["election"]["status"], Election.Status.draft)
        self.assertEqual(payload["election"]["eligible_group_cn"], "board-voters")
        self.assertEqual(payload["election"]["number_of_seats"], 2)
        self.assertEqual(payload["election"]["quorum"], 25)
        # The Vue links the page of the rules that count this election.
        self.assertEqual(payload["election"]["algorithm_version"], ELECTION_TALLY_ALGORITHM_VERSION)
        self.assertEqual(payload["election"]["algorithm_name"], ELECTION_TALLY_ALGORITHM_NAME)
        self.assertFalse(payload["election"]["can_vote"])
        self.assertEqual(payload["election"]["viewer_timezone"], "UTC")
        self.assertNotIn("can_manage_elections", payload["election"])
        self.assertNotIn("detail_url", payload["election"])
        self.assertNotIn("vote_url", payload["election"])
        self.assertNotIn("membership_request_url", payload["election"])
        self.assertNotIn("edit_url", payload["election"])
        self.assertNotIn("audit_log_url", payload["election"])
        self.assertNotIn("public_ballots_url", payload["election"])
        self.assertNotIn("public_audit_url", payload["election"])
        self.assertNotIn("extend_end_api_url", payload["election"])
        self.assertNotIn("conclude_api_url", payload["election"])
        self.assertNotIn("start_datetime_display", payload["election"])
        self.assertNotIn("end_datetime_display", payload["election"])
        self.assertNotIn("exclusion_group_messages", payload["election"])

    def test_election_detail_page_api_includes_action_card_state_for_open_voter(self) -> None:
        login_as_freeipa(self.client, "viewer")

        now = timezone.now()
        election = Election.objects.create(
            name="Open voter election",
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
        )

        voter_type = MembershipType.objects.create(
            code="voter",
            name="Voter",
            votes=1,
            category_id="individual",
            enabled=True,
        )
        Membership.objects.create(
            target_username="viewer",
            membership_type=voter_type,
            created_at=election.start_datetime - datetime.timedelta(days=1),
            expires_at=FAR_FUTURE,
        )

        issued_at = now - datetime.timedelta(hours=1)
        VotingCredential.objects.create(
            election=election,
            public_id="cred-viewer",
            freeipa_username="viewer",
            weight=1,
            created_at=issued_at,
        )

        viewer = FreeIPAUser(
            "viewer",
            {
                "uid": ["viewer"],
                "mail": ["viewer@example.com"],
                "memberof_group": [],
            },
        )

        with patch_freeipa_users(viewer, make_freeipa_user("alice"), make_freeipa_user("nominator")):
            response = self.client.get(
                reverse("api-election-detail-page", args=[election.id]),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertIsNone(payload["election"]["credential_sent_to"])
        self.assertNotIn("vote_url", payload["election"])
        self.assertNotIn("membership_request_url", payload["election"])
        self.assertEqual(
            payload["election"]["eligibility_min_membership_age_days"],
            settings.ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS,
        )
        self.assertTrue(payload["election"]["credential_issued_at"])
        # Turnout stays private to managers until the election is tallied.
        self.assertIsNone(payload["election"]["turnout_stats"])

    def test_election_detail_page_api_includes_finished_summary_fields(self) -> None:
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)

        now = timezone.now()
        election = Election.objects.create(
            name="Summary election",
            description="",
            start_datetime=now - datetime.timedelta(days=2),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=2,
            status=Election.Status.tallied,
            tally_result={"elected": [], "rounds": []},
        )
        elected_candidate = seed_row(Candidate,
            election=election,
            freeipa_username="alice",
            nominated_by="nominator",
            description="",
            url="",
        )
        non_elected_candidate = seed_row(Candidate,
            election=election,
            freeipa_username="bob",
            nominated_by="nominator",
            description="",
            url="",
        )
        exclusion_group = seed_row(ExclusionGroup,
            election=election,
            name="Employees of X",
            max_elected=1,
        )
        for member in (elected_candidate, non_elected_candidate):
            seed_row(ExclusionGroupCandidate, exclusion_group=exclusion_group, candidate=member)
        election.tally_result = {"elected": [elected_candidate.id], "rounds": []}
        election.save(update_fields=["tally_result"])

        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})
        alice = FreeIPAUser(
            "alice",
            {"uid": ["alice"], "displayname": ["Alice User"], "memberof_group": []},
        )
        bob = FreeIPAUser(
            "bob",
            {"uid": ["bob"], "displayname": ["Bob User"], "memberof_group": []},
        )
        nominator = FreeIPAUser("nominator", {"uid": ["nominator"], "memberof_group": []})

        with patch_freeipa_users(admin, alice, bob, nominator):
            response = self.client.get(
                reverse("api-election-detail-page", args=[election.id]),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertTrue(payload["election"]["election_is_finished"])
        self.assertEqual(payload["election"]["empty_seats"], 1)
        self.assertEqual(payload["election"]["tally_winners"][0]["username"], "alice")
        self.assertEqual(payload["election"]["tally_winners"][0]["full_name"], "Alice User")
        self.assertEqual(
            payload["election"]["exclusion_groups"],
            [
                {
                    "name": "Employees of X",
                    "max_elected": 1,
                    "candidates": [
                        {"username": "alice", "full_name": "Alice User"},
                        {"username": "bob", "full_name": "Bob User"},
                    ],
                }
            ],
        )
        self.assertTrue(payload["election"]["show_turnout_chart"])
        self.assertIn("participating_voter_count", payload["election"]["turnout_stats"])
        self.assertEqual(payload["election"]["turnout_rows"], [])

    def test_election_detail_page_api_names_the_rules_a_1_0_tally_was_counted_under(self) -> None:
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)
        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})
        now = timezone.now()
        stored_results: dict[str, dict[str, object]] = {
            "the result names its rules": {
                "elected": [],
                "rounds": [],
                "algorithm": {"name": "Meek STV (High-Precision Variant)", "version": "1.0"},
            },
            "tallied before results named their rules": {"elected": [], "rounds": []},
        }
        for what, tally_result in stored_results.items():
            with self.subTest(what):
                election = Election.objects.create(
                    name="Counted under 1.0",
                    description="",
                    start_datetime=now - datetime.timedelta(days=2),
                    end_datetime=now - datetime.timedelta(days=1),
                    number_of_seats=1,
                    status=Election.Status.tallied,
                    tally_result=tally_result,
                )

                with patch_freeipa_users(admin):
                    response = self.client.get(
                        reverse("api-election-detail-page", args=[election.id]), HTTP_ACCEPT="application/json"
                    )

                self.assertEqual(response.status_code, 200)
                payload = json.loads(response.content)["election"]
                self.assertEqual(
                    (payload["algorithm_name"], payload["algorithm_version"]),
                    ("Meek STV (High-Precision Variant)", "1.0"),
                )

    def test_election_detail_candidates_api_returns_paginated_candidate_cards(self) -> None:
        login_as_freeipa(self.client, "viewer")

        now = timezone.now()
        election = Election.objects.create(
            name="Board election",
            description="Elect the board",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=2,
            status=Election.Status.open,
        )
        organization = Organization.objects.create(name="Infra Foundation", representative="")
        seed_row(Candidate,
            election=election,
            freeipa_username="alice",
            nominated_by="nominator",
            description="A short bio.",
            url="https://example.com/~alice",
        )
        seed_row(Candidate,
            election=election,
            freeipa_username="bob",
            nominated_by=f"org:{organization.id}",
            description="",
            url="",
        )

        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "displayname": ["Alice User"],
                "memberof_group": [],
            },
        )
        nominator = FreeIPAUser(
            "nominator",
            {
                "uid": ["nominator"],
                "givenname": ["Nominator"],
                "sn": ["Person"],
                "displayname": ["Nominator Person"],
                "memberof_group": [],
            },
        )
        bob = FreeIPAUser(
            "bob",
            {
                "uid": ["bob"],
                "givenname": ["Bob"],
                "sn": ["User"],
                "displayname": ["Bob User"],
                "memberof_group": [],
            },
        )
        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})

        with (
            patch_freeipa_users(viewer, alice, bob, nominator),
            patch("core.election_nominators.full_names_by_username", return_value={"nominator": "Nominator Person"}),
            patch("core.views_elections.detail.resolve_avatar_urls_for_users", return_value=({"alice": "/avatars/alice.png"}, 1, 0)),
        ):
            response = self.client.get(
                reverse("api-election-detail-candidates", args=[election.id]),
                {"page": "1"},
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertEqual(payload["candidates"]["pagination"]["page"], 1)
        self.assertEqual(payload["candidates"]["pagination"]["count"], 2)
        alice_item, bob_item = payload["candidates"]["items"]
        self.assertEqual(alice_item["avatar_url"], "/avatars/alice.png")
        # Nominators are data, named the same way as in the election editor; the Vue formats them.
        self.assertEqual(
            {key: alice_item[key] for key in ("nominated_by", "nominator_kind", "nominator_name")},
            {"nominated_by": "nominator", "nominator_kind": "user", "nominator_name": "Nominator Person"},
        )
        self.assertEqual(
            {key: bob_item[key] for key in ("nominated_by", "nominator_kind", "nominator_name")},
            {"nominated_by": f"org:{organization.id}", "nominator_kind": "organization", "nominator_name": "Infra Foundation"},
        )
        self.assertNotIn("nominator_display_name", alice_item)
        self.assertNotIn("nominator_profile_username", alice_item)

    def test_election_detail_candidates_api_names_many_nominators_with_one_service_login(self) -> None:
        # Every voter opens this page; a service login per lookup thread and an RPC per nominator
        # made election day a load test for FreeIPA.
        cache.clear()
        self.addCleanup(cache.clear)
        clear_freeipa_service_client_cache()
        self.addCleanup(clear_freeipa_service_client_cache)
        login_as_freeipa(self.client, "viewer")
        now = timezone.now()
        election = Election.objects.create(
            name="Board election",
            description="Elect the board",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=2,
            status=Election.Status.open,
        )
        names = ["viewer"]
        for index in range(12):
            seed_row(Candidate,
                election=election, freeipa_username=f"cand{index:02d}", nominated_by=f"nom{index:02d}"
            )
            names += [f"cand{index:02d}", f"nom{index:02d}"]
        rows = {name: {"uid": [name], "displayname": [f"{name} Person"], "memberof_group": []} for name in names}
        ipa_client = MagicMock()
        ipa_client.user_show.side_effect = lambda username, **_kwargs: {"result": rows[username]}

        with (
            patch("core.freeipa.client.get_freeipa_client", return_value=ipa_client) as service_login,
            patch("core.views_elections.detail.resolve_avatar_urls_for_users", return_value=({}, 0, 0)),
        ):
            cold = self.client.get(reverse("api-election-detail-candidates", args=[election.id]))
            rpc_calls_after_cold_page = len(ipa_client.method_calls)
            warm = self.client.get(reverse("api-election-detail-candidates", args=[election.id]))

        self.assertEqual(cold.status_code, 200)
        items = json.loads(cold.content)["candidates"]["items"]
        self.assertEqual([item["nominator_name"] for item in items], [f"nom{index:02d} Person" for index in range(12)])
        self.assertLessEqual(service_login.call_count, 1)
        self.assertEqual(warm.status_code, 200)
        self.assertEqual(len(ipa_client.method_calls), rpc_calls_after_cold_page)

    def test_election_detail_page_api_returns_data_only_payload(self) -> None:
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)

        now = timezone.now()
        election = Election.objects.create(
            name="Board election",
            description="Elect the board",
            start_datetime=now - datetime.timedelta(days=3),
            end_datetime=now + datetime.timedelta(days=2),
            number_of_seats=2,
            quorum=25,
            eligible_group_cn="board-voters",
            status=Election.Status.tallied,
        )
        alice_candidate = seed_row(Candidate,
            election=election,
            freeipa_username="alice",
            nominated_by="nominator",
        )
        seed_row(Candidate,
            election=election,
            freeipa_username="bob",
            nominated_by="nominator",
        )
        election.tally_result = {
            "quota": "1",
            "elected": [alice_candidate.id],
            "eliminated": [],
            "forced_excluded": [],
            "rounds": [],
        }
        election.save(update_fields=["tally_result"])
        turnout_entry = AuditLogEntry.objects.create(
            election=election,
            event_type="ballot_submitted",
            payload={},
            is_public=False,
        )
        AuditLogEntry.objects.filter(pk=turnout_entry.pk).update(timestamp=now - datetime.timedelta(days=1))
        exclusion_group = seed_row(ExclusionGroup,
            election=election,
            name="Employees of X",
            max_elected=1,
        )
        for member in Candidate.objects.filter(election=election):
            seed_row(ExclusionGroupCandidate, exclusion_group=exclusion_group, candidate=member)

        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})
        alice = FreeIPAUser(
            "alice",
            {"uid": ["alice"], "displayname": ["Alice User"], "memberof_group": []},
        )
        bob = FreeIPAUser(
            "bob",
            {"uid": ["bob"], "displayname": ["Bob User"], "memberof_group": []},
        )

        with patch_freeipa_users(admin, alice, bob):
            response = self.client.get(
                reverse("api-election-detail-page", args=[election.id]),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()["election"]
        self.assertEqual(payload["id"], election.id)
        self.assertEqual(payload["start_datetime"], election.start_datetime.isoformat())
        self.assertEqual(payload["end_datetime"], election.end_datetime.isoformat())
        self.assertNotIn("start_datetime_display", payload)
        self.assertNotIn("end_datetime_display", payload)
        self.assertNotIn("exclusion_group_messages", payload)
        self.assertEqual(
            payload["turnout_rows"],
            [
                {"day": (now - datetime.timedelta(days=1)).date().isoformat(), "count": 1},
            ],
        )
        self.assertNotIn("turnout_chart_data", payload)
        self.assertEqual(
            payload["exclusion_groups"],
            [
                {
                    "name": "Employees of X",
                    "max_elected": 1,
                    "candidates": [
                        {"username": "alice", "full_name": "Alice User"},
                        {"username": "bob", "full_name": "Bob User"},
                    ],
                }
            ],
        )

    def test_election_eligible_voters_api_returns_filtered_paginated_user_items_for_manager(self) -> None:
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)

        now = timezone.now()
        election = Election.objects.create(
            name="Eligible voters API election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )
        MembershipType.objects.create(
            code="voter",
            name="Voter",
            votes=1,
            category_id="individual",
            enabled=True,
        )
        voter_type = MembershipType.objects.get(code="voter")

        for username in ("alice", "bob"):
            Membership.objects.create(
                target_username=username,
                membership_type=voter_type,
                created_at=election.start_datetime - datetime.timedelta(days=10),
                expires_at=FAR_FUTURE,
            )

        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})
        alice = FreeIPAUser("alice", {"uid": ["alice"], "displayname": ["Alice Example"], "memberof_group": []})
        bob = FreeIPAUser("bob", {"uid": ["bob"], "displayname": ["Bob Example"], "memberof_group": []})

        with (
            patch_freeipa_users(admin, alice, bob),
            patch("core.user_helpers.resolve_avatar_urls_for_users", return_value=({"alice": "/avatars/alice.png"}, 1, 0)),
        ):
            response = self.client.get(
                reverse("api-election-detail-eligible-voters", args=[election.id]),
                {"q": "ali", "page": 1},
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertEqual(payload["eligible_voters"]["items"], [
            {
                "username": "alice",
                "full_name": "Alice Example",
                "avatar_url": "/avatars/alice.png",
            }
        ])
        self.assertEqual(payload["eligible_voters"]["pagination"]["page"], 1)
        self.assertEqual(payload["eligible_voters"]["pagination"]["count"], 1)
        self.assertNotIn("ineligible_voters", payload)

    @override_settings(ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS=30)
    def test_election_ineligible_voters_api_returns_filtered_paginated_user_items_for_manager(self) -> None:
        now = timezone.make_aware(datetime.datetime(2026, 2, 1, 12, 0, 0))
        start_dt = timezone.make_aware(datetime.datetime(2026, 2, 10, 12, 0, 0))
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)

        election = Election.objects.create(
            name="Ineligible voters split API election",
            description="",
            start_datetime=start_dt,
            end_datetime=start_dt + datetime.timedelta(days=7),
            number_of_seats=1,
            status=Election.Status.open,
        )
        MembershipType.objects.create(
            code="voter",
            name="Voter",
            votes=1,
            category_id="individual",
            enabled=True,
        )
        for username in ("bob", "alice"):
            Membership.objects.create(
                target_username=username,
                membership_type_id="voter",
                created_at=now,
                expires_at=start_dt + datetime.timedelta(days=365),
            )

        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})
        freeipa_users = [
            FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": []}),
            FreeIPAUser("bob", {"uid": ["bob"], "displayname": ["Bob Example"], "memberof_group": []}),
        ]

        with (
            patch_freeipa_users(admin, *freeipa_users),
            patch("core.elections_eligibility.snapshot_freeipa_users", return_value=freeipa_users),
            patch("core.user_helpers.resolve_avatar_urls_for_users", return_value=({"bob": "/avatars/bob.png"}, 1, 0)),
        ):
            response = self.client.get(
                reverse("api-election-detail-ineligible-voters", args=[election.id]),
                {"q": "bo", "page": 1},
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["ineligible_voters"]["items"], [
            {
                "username": "bob",
                "full_name": "Bob Example",
                "avatar_url": "/avatars/bob.png",
            }
        ])
        self.assertEqual(payload["ineligible_voters"]["details_by_username"]["bob"]["reason"], "too_new")
        self.assertEqual(payload["ineligible_voters"]["pagination"]["page"], 1)
        self.assertEqual(payload["ineligible_voters"]["pagination"]["count"], 1)
        self.assertNotIn("eligible_voters", payload)

    def test_election_vote_api_returns_bootstrap_for_open_election(self) -> None:
        login_as_freeipa(self.client, "viewer")

        now = timezone.now()
        election = Election.objects.create(
            name="Vote page election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=2,
            status=Election.Status.open,
        )
        candidate = seed_row(Candidate,
            election=election,
            freeipa_username="alice",
            nominated_by="nominator",
        )

        VotingCredential.objects.create(
            election=election,
            public_id="cred-1",
            freeipa_username="viewer",
            weight=2,
        )
        MembershipTypeCategory.objects.update_or_create(
            pk="individual",
            defaults={
                "is_individual": True,
                "is_organization": False,
                "sort_order": 0,
            },
        )
        voter_type, _created = MembershipType.objects.update_or_create(
            code="voter",
            defaults={
                "name": "Voter",
                "votes": 2,
                "category_id": "individual",
                "enabled": True,
            },
        )
        Membership.objects.create(target_username="viewer", membership_type=voter_type, expires_at=FAR_FUTURE)

        viewer = FreeIPAUser(
            "viewer",
            {
                "uid": ["viewer"],
                "displayname": ["Viewer User"],
                "memberof_group": [],
            },
        )
        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "displayname": ["Alice User"],
                "memberof_group": [],
            },
        )

        with (
            patch_freeipa_users(viewer, alice),
            patch(
                "core.views_elections.vote.vote_weight_breakdown_for_username",
                return_value=[VoteWeightLine(votes=2, membership_type_name="Individual", org_name="")],
            ),
            patch("core.views_elections.vote.block_action_without_coc", return_value=None),
        ):
            response = self.client.get(
                reverse("api-election-vote", args=[election.id]),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertEqual(payload["election"]["id"], election.id)
        self.assertEqual(payload["election"]["name"], "Vote page election")
        self.assertTrue(payload["election"]["can_submit_vote"])
        self.assertEqual(payload["election"]["voter_votes"], 2)
        self.assertEqual(payload["election"]["algorithm_version"], ELECTION_TALLY_ALGORITHM_VERSION)
        self.assertEqual(payload["election"]["algorithm_name"], ELECTION_TALLY_ALGORITHM_NAME)
        self.assertNotIn("submit_url", payload["election"])
        self.assertEqual(
            payload["candidates"],
            [{"id": candidate.id, "username": "alice", "full_name": "Alice User", "description": "", "url": ""}],
        )
        self.assertEqual(
            payload["vote_weight_breakdown"],
            [{"votes": 2, "membership_type_name": "Individual", "org_name": None}],
        )

    def test_election_vote_api_names_the_rules_the_manifest_attests(self) -> None:
        # An election an earlier release started keeps the rule name its start attested, whatever this release counts with.
        login_as_freeipa(self.client, "viewer")
        now = timezone.now()
        election = Election.objects.create(
            name="Started by an earlier release",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
            chain_version=2,
            config_manifest={
                "number_of_seats": 1,
                "quorum": 0,
                "candidates": [],
                "exclusion_groups": [],
                "tally_rule": {"algorithm": "Meek STV (High-Precision Variant)", "algorithm_version": "2.0"},
            },
        )
        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})

        with (
            patch_freeipa_users(viewer),
            patch("core.views_elections.vote.block_action_without_coc", return_value=None),
        ):
            response = self.client.get(reverse("api-election-vote", args=[election.id]), HTTP_ACCEPT="application/json")

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)["election"]
        self.assertEqual(
            (payload["algorithm_name"], payload["algorithm_version"]), ("Meek STV (High-Precision Variant)", "2.0")
        )

    def test_election_start_preview_api_reports_what_the_saved_election_will_fix(self) -> None:
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)
        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})
        opens = datetime.datetime(2999, 1, 1, 10, 0, tzinfo=datetime.UTC)
        ends = datetime.datetime(2999, 1, 8, 10, 0, tzinfo=datetime.UTC)
        election = Election.objects.create(
            name="Board draft",
            description="",
            start_datetime=opens,
            end_datetime=ends,
            number_of_seats=2,
            quorum=40,
            status=Election.Status.draft,
        )

        with (
            patch_freeipa_users(admin),
            patch("core.elections_services.start.eligible_voters_from_memberships", return_value=[]),
        ):
            response = self.client.get(reverse("api-election-start-preview", args=[election.id]))

        preview = response.json()["start_preview"]
        # The planned start, though the electorate is counted as of now.
        self.assertEqual(datetime.datetime.fromisoformat(preview["start_datetime"]), opens)
        self.assertEqual(datetime.datetime.fromisoformat(preview["end_datetime"]), ends)
        self.assertEqual(preview["quorum"], 40)

    def test_election_start_preview_api_counts_the_seats_the_exclusion_groups_allow(self) -> None:
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)
        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})
        now = timezone.now()
        election = Election.objects.create(
            name="Capped draft",
            description="",
            start_datetime=now + datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=2),
            number_of_seats=4,
            status=Election.Status.draft,
        )
        candidates = [
            seed_row(Candidate, election=election, freeipa_username=f"candidate{i}", nominated_by="nominator")
            for i in range(5)
        ]

        def add_group(name: str, *members: Candidate) -> None:
            group = seed_row(ExclusionGroup, election=election, name=name, max_elected=1)
            for member in members:
                seed_row(ExclusionGroupCandidate, exclusion_group=group, candidate=member)

        def fillable_seat_count() -> int:
            with (
                patch_freeipa_users(admin),
                patch("core.elections_services.start.eligible_voters_from_memberships", return_value=[]),
            ):
                response = self.client.get(reverse("api-election-start-preview", args=[election.id]))
            self.assertEqual(response.status_code, 200)
            return response.json()["start_preview"]["fillable_seat_count"]

        # Three candidates share one seat; the two ungrouped ones can each take another.
        add_group("Employer A", *candidates[:3])
        self.assertEqual(fillable_seat_count(), 3)
        # With the other two in a second group, each group fills one seat.
        add_group("Employer B", *candidates[3:])
        self.assertEqual(fillable_seat_count(), 2)

    def test_election_vote_api_refuses_without_signed_coc_as_json(self) -> None:
        login_as_freeipa(self.client, "viewer")
        now = timezone.now()
        election = Election.objects.create(
            name="Vote page election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )

        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})
        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer),
            patch("core.views_utils.has_signed_coc", return_value=False),
        ):
            response = self.client.get(reverse("api-election-vote", args=[election.id]))

        self.assertEqual(response.status_code, 403)
        self.assertIn("before you can vote in elections", response.json()["error"])
        # The API reports the block itself; a queued flash would resurface on the next page load.
        self.assertEqual(list(get_messages(response.wsgi_request)), [])

    def test_ballot_verify_api_returns_tallied_verification_details(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Tallied verification election",
            description="",
            start_datetime=now - datetime.timedelta(days=10),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.tallied,
            tally_result={"quota": "1", "elected": [], "eliminated": [], "forced_excluded": [], "rounds": []},
        )
        candidate = seed_row(Candidate,
            election=election,
            freeipa_username="alice",
            nominated_by="n",
        )

        ballot_hash = Ballot.compute_hash(
            election_id=election.id,
            credential_public_id="cred-1",
            ranking=[candidate.id],
            weight=1,
            nonce="0" * 32,
        )
        Ballot.objects.create(
            election=election,
            credential_public_id="cred-1",
            ranking=[candidate.id],
            weight=1,
            ballot_hash=ballot_hash,
            previous_chain_hash=election_genesis_chain_hash(election.id),
            chain_hash=compute_chain_hash(
                previous_chain_hash=election_genesis_chain_hash(election.id),
                ballot_hash=ballot_hash,
            ),
        )

        response = self.client.post(
            reverse("api-ballot-verify"),
            {"receipt": ballot_hash},
            content_type="application/json",
            HTTP_ACCEPT="application/json",
        )

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertEqual(
            set(payload),
            {"is_valid_receipt", "found", "election", "election_status", "submitted_date", "is_superseded", "candidates"},
        )
        self.assertTrue(payload["is_valid_receipt"])
        self.assertTrue(payload["found"])
        self.assertEqual(payload["election"]["id"], election.id)
        self.assertEqual(payload["election"]["name"], election.name)
        self.assertEqual(payload["election_status"], Election.Status.tallied)
        self.assertFalse(payload["is_superseded"])
        self.assertNotIn("audit_log_url", payload)
        self.assertEqual(payload["candidates"], [{"id": candidate.id, "username": "alice"}])

    def test_election_vote_submit_api_alias_uses_existing_submission_contract(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Vote submit API election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )

        response = self.client.post(
            reverse("api-election-vote-submit", args=[election.id]),
            data=json.dumps({"credential_public_id": "cred-1", "ranking": [1]}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(json.loads(response.content), {"ok": False, "error": "Authentication required."})

    @override_settings(COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN="")
    def test_election_vote_submit_refuses_without_signed_coc_like_the_ballot(self) -> None:
        login_as_freeipa(self.client, "viewer")
        now = timezone.now()
        election = Election.objects.create(
            name="Vote submit CoC election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )

        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
            response = self.client.post(
                reverse("api-election-vote-submit", args=[election.id]),
                data=json.dumps({"credential_public_id": "cred-1", "ranking": [1]}),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 403)
        # Same wording as the ballot page's block, which names the agreement even when its CN is unset.
        self.assertEqual(
            response.json(),
            {"ok": False, "error": "You must sign the Community Code of Conduct before you can vote in elections."},
        )

    def test_election_extend_end_api_requires_confirmation_returns_json_error_shape(self) -> None:
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)

        now = timezone.now()
        election = Election.objects.create(
            name="API extend confirmation election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )

        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})
        new_end = timezone.localtime(election.end_datetime + datetime.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=admin):
            response = self.client.post(
                reverse("api-election-extend-end", args=[election.id]),
                data=json.dumps({"end_datetime": new_end}),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"ok": False, "error": "Confirmation required."})

    def test_election_auto_start_api_toggles_draft_automation_for_manager(self) -> None:
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)
        election = Election.objects.create(
            name="API automatic start election",
            description="",
            start_datetime=timezone.now() + datetime.timedelta(days=1),
            end_datetime=timezone.now() + datetime.timedelta(days=2),
            number_of_seats=1,
            status=Election.Status.draft,
        )
        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=admin):
            enabled = self.client.post(reverse("api-election-auto-start", args=[election.id]))
            disabled = self.client.post(reverse("api-election-auto-start", args=[election.id]))

        self.assertEqual(enabled.status_code, 200)
        self.assertTrue(enabled.json()["ok"])
        self.assertTrue(enabled.json()["election"]["auto_start_enabled"])
        self.assertEqual(disabled.status_code, 200)
        self.assertFalse(disabled.json()["election"]["auto_start_enabled"])
        election.refresh_from_db()
        self.assertFalse(election.auto_start_enabled)

    def test_election_conclude_api_closes_open_election_for_manager(self) -> None:
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)

        now = timezone.now()
        election = Election.objects.create(
            name="API conclude election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            quorum=0,
            status=Election.Status.open,
        )

        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=admin):
            response = self.client.post(
                reverse("api-election-conclude", args=[election.id]),
                data=json.dumps({"confirm": election.name, "skip_tally": True}),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertEqual(
            payload,
            {"ok": True, "tally_error": None, "election": {"id": election.id, "status": Election.Status.closed}},
        )
        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.closed)

    def test_election_conclude_api_requires_confirmation_returns_json_error_shape(self) -> None:
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)

        now = timezone.now()
        election = Election.objects.create(
            name="API conclude confirmation election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )

        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=admin):
            response = self.client.post(
                reverse("api-election-conclude", args=[election.id]),
                data=json.dumps({"skip_tally": True}),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"ok": False, "error": "Confirmation required."})

    def test_election_conclude_api_returns_closed_status_when_tally_fails_after_close(self) -> None:
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)

        now = timezone.now()
        election = Election.objects.create(
            name="API conclude election partial success",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )

        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})

        def _close_election(*, election: Election, actor: str | None = None, confirm_without_quorum: bool = False) -> None:
            election.status = Election.Status.closed
            election.save(update_fields=["status"])

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=admin),
            patch("core.views_elections.lifecycle.close_tally.close_election", side_effect=_close_election),
            patch(
                "core.views_elections.lifecycle.close_tally.tally_election",
                side_effect=ElectionError("tally exploded"),
            ),
        ):
            response = self.client.post(
                reverse("api-election-conclude", args=[election.id]),
                data=json.dumps({"confirm": election.name, "skip_tally": False}),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertTrue(payload["ok"])
        # The close stands; the Vue needs the reason the tally failed to tell the manager.
        self.assertEqual(payload["tally_error"], "tally exploded")
        self.assertEqual(payload["election"]["status"], Election.Status.closed)

        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.closed)

    def test_election_tally_api_rejects_non_closed_election(self) -> None:
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)

        now = timezone.now()
        election = Election.objects.create(
            name="API tally election invalid state",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )

        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=admin):
            response = self.client.post(
                reverse("api-election-tally", args=[election.id]),
                data=json.dumps({"confirm": election.name}),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 400)
        payload = json.loads(response.content)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"], "Only closed elections can be tallied.")

    def test_election_tally_api_denied_without_permission(self) -> None:
        login_as_freeipa(self.client, "viewer")

        now = timezone.now()
        election = Election.objects.create(
            name="API tally election denied",
            description="",
            start_datetime=now - datetime.timedelta(days=3),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.closed,
        )

        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
            response = self.client.post(
                reverse("api-election-tally", args=[election.id]),
                data=json.dumps({"confirm": election.name}),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 403)

    def test_election_tally_api_retries_after_skip_tally_close_for_committee_group_member(self) -> None:
        login_as_freeipa(self.client, "committee")
        grant_permission(
            settings.FREEIPA_ELECTION_COMMITTEE_GROUP,
            ASTRA_ADD_ELECTION,
            principal_type=FreeIPAPermissionGrant.PrincipalType.group,
        )

        now = timezone.now()
        election = Election.objects.create(
            name="API retry tally election",
            description="",
            start_datetime=now - datetime.timedelta(days=2),
            end_datetime=now - datetime.timedelta(hours=1),
            number_of_seats=1,
            quorum=0,
            status=Election.Status.open,
        )
        candidate = seed_row(Candidate,
            election=election,
            freeipa_username="alice",
            nominated_by="nominator",
        )
        ballot_hash = Ballot.compute_hash(
            election_id=election.id,
            credential_public_id="cred-committee",
            ranking=[candidate.id],
            weight=1,
            nonce="1" * 32,
        )
        genesis_hash = election_genesis_chain_hash(election.id)
        Ballot.objects.create(
            election=election,
            credential_public_id="cred-committee",
            ranking=[candidate.id],
            weight=1,
            ballot_hash=ballot_hash,
            previous_chain_hash=genesis_hash,
            chain_hash=compute_chain_hash(previous_chain_hash=genesis_hash, ballot_hash=ballot_hash),
        )

        committee_user = FreeIPAUser(
            "committee",
            {
                "uid": ["committee"],
                "memberof_group": [settings.FREEIPA_ELECTION_COMMITTEE_GROUP],
            },
        )

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=committee_user):
            conclude_response = self.client.post(
                reverse("api-election-conclude", args=[election.id]),
                data=json.dumps({"confirm": election.name, "skip_tally": True}),
                content_type="application/json",
            )

            detail_response = self.client.get(reverse("election-detail", args=[election.id]))

            election.refresh_from_db()
            self.assertEqual(election.status, Election.Status.closed)
            tally_response = self.client.post(
                reverse("api-election-tally", args=[election.id]),
                data=json.dumps({"confirm": election.name}),
                content_type="application/json",
            )

        self.assertEqual(conclude_response.status_code, 200)
        conclude_payload = json.loads(conclude_response.content)
        self.assertTrue(conclude_payload["ok"])
        self.assertEqual(conclude_payload["election"]["status"], Election.Status.closed)

        self.assertEqual(detail_response.status_code, 200)
        self.assertContains(detail_response, reverse("api-election-tally", args=[election.id]))

        self.assertEqual(tally_response.status_code, 200)
        tally_payload = json.loads(tally_response.content)
        self.assertTrue(tally_payload["ok"])
        self.assertEqual(tally_payload["election"]["status"], Election.Status.tallied)

        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.tallied)
        self.assertEqual(election.tally_result["elected"], [candidate.id])

    def test_election_send_mail_credentials_api_sends_directly_and_returns_success_payload(self) -> None:
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)

        now = timezone.now()
        election = Election.objects.create(
            name="Reminder API election",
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
        )
        VotingCredential.objects.create(
            election=election,
            public_id="cred-alice",
            freeipa_username="alice",
            weight=1,
        )

        def _get_user(username: str, respect_privacy: bool = True):
            return FreeIPAUser(
                username,
                {"uid": [username], "mail": [f"{username}@example.com"], "memberof_group": []},
            )

        with (
            patch("core.freeipa.user.FreeIPAUser.get", side_effect=_get_user),
            patch(
                "core.views_elections.lifecycle.emails.send_voting_credential_email",
                autospec=True,
                return_value=None,
            ) as send_mock,
        ):
            response = self.client.post(
                reverse("api-election-send-mail-credentials", args=[election.id]),
                data=json.dumps({"username": "alice"}),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["message"], "Queued voting credential email for 1 recipient.")
        self.assertEqual(payload["recipient_count"], 1)
        self.assertNotIn("redirect_url", payload)
        send_mock.assert_called_once_with(
            election=election,
            username="alice",
            email="alice@example.com",
            credential_public_id="cred-alice",
            tz_name=None,
            user=ANY,
            subject_template=None,
            html_template=None,
            text_template=None,
            include_credentials=True,
            priority="high",
            commit=False,
        )
        self.assertIsNone(self.client.session.get(_CSV_SESSION_KEY))

    def test_election_send_mail_credentials_api_reports_partial_success(self) -> None:
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)

        now = timezone.now()
        election = Election.objects.create(
            name="Reminder API election partial",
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
        )
        VotingCredential.objects.create(
            election=election,
            public_id="cred-alice",
            freeipa_username="alice",
            weight=1,
        )
        VotingCredential.objects.create(
            election=election,
            public_id="cred-bob",
            freeipa_username="bob",
            weight=1,
        )

        def _get_user(username: str, respect_privacy: bool = True):
            return FreeIPAUser(
                username,
                {"uid": [username], "mail": [f"{username}@example.com"], "memberof_group": []},
            )

        with (
            patch("core.freeipa.user.FreeIPAUser.get", side_effect=_get_user),
            deliver_mail_runs_inline(),
            patch(
                "core.mail_runner.send_voting_credential_email",
                autospec=True,
                side_effect=[None, RuntimeError("queue failed")],
            ) as send_mock,
        ):
            response = self.client.post(
                reverse("api-election-send-mail-credentials", args=[election.id]),
                data=json.dumps({}),
                content_type="application/json",
            )

        # Reminding every voter runs in the background, so the response hands
        # back a progress record instead of a final tally.
        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["message"], "Sending voting credential emails to 2 recipients.")
        self.assertEqual(payload["recipient_count"], 2)
        self.assertEqual(send_mock.call_count, 2)

        progress = payload["mail_progress"]
        self.assertEqual(progress["state"], "done")
        self.assertEqual(progress["total"], 2)
        self.assertEqual(progress["emailed"], 1)
        self.assertEqual(progress["failures"], 1)

    @override_settings(
        ELECTION_RATE_LIMIT_CREDENTIAL_RESEND_LIMIT=1,
        ELECTION_RATE_LIMIT_CREDENTIAL_RESEND_WINDOW_SECONDS=60,
    )
    def test_election_send_mail_credentials_api_applies_rate_limit(self) -> None:
        cache.clear()
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)

        now = timezone.now()
        election = Election.objects.create(
            name="Rate limited reminder API election",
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
        )
        VotingCredential.objects.create(
            election=election,
            public_id="cred-alice",
            freeipa_username="alice",
            weight=1,
        )

        def _get_user(username: str, respect_privacy: bool = True):
            return FreeIPAUser(
                username,
                {"uid": [username], "mail": [f"{username}@example.com"], "memberof_group": []},
            )

        payload = json.dumps({"username": "alice"})
        with patch("core.freeipa.user.FreeIPAUser.get", side_effect=_get_user):
            first = self.client.post(
                reverse("api-election-send-mail-credentials", args=[election.id]),
                data=payload,
                content_type="application/json",
            )
            second = self.client.post(
                reverse("api-election-send-mail-credentials", args=[election.id]),
                data=payload,
                content_type="application/json",
            )

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 429)
        second_payload = json.loads(second.content)
        self.assertFalse(second_payload["ok"])
        self.assertEqual(second_payload["error"], "Too many resend attempts. Please try again later.")

    def _election_with_voters(self, *, voters: list[str], status: str = Election.Status.open) -> Election:
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)
        now = timezone.now()
        election = Election.objects.create(
            name="Pending voter reminder election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=status,
        )
        for username in voters:
            VotingCredential.objects.create(
                election=election,
                public_id=f"cred-{username}",
                freeipa_username=username,
                weight=1,
            )
            ElectionRoll.objects.create(election=election, freeipa_username=username)
        return election

    def _cast_ballot(self, *, election: Election, credential_public_id: str) -> None:
        candidate = Candidate.objects.filter(election=election, freeipa_username="candidate").first() or seed_row(
            Candidate, election=election, freeipa_username="candidate", nominated_by="nominator"
        )
        submit_ballot(
            election=election,
            credential_public_id=credential_public_id,
            ranking=[candidate.id],
        )

    def _get_eligible_voters_api(self, *, election: Election):
        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})
        with patch_freeipa_users(admin):
            return self.client.get(
                reverse("api-election-detail-eligible-voters", args=[election.id]),
                HTTP_ACCEPT="application/json",
            )

    def _post_pending_voter_reminder(self, *, election: Election, data: dict[str, object]):
        def _get_user(username: str, respect_privacy: bool = True):
            return FreeIPAUser(
                username,
                {"uid": [username], "mail": [f"{username}@example.com"], "memberof_group": []},
            )

        with (
            patch("core.freeipa.user.FreeIPAUser.get", side_effect=_get_user),
            deliver_mail_runs_inline(),
            patch(
                "core.mail_runner.send_voting_credential_email",
                autospec=True,
                return_value=None,
            ) as send_mock,
        ):
            response = self.client.post(
                reverse("api-election-send-mail-credentials", args=[election.id]),
                data=json.dumps(data),
                content_type="application/json",
            )
        return response, send_mock

    def test_election_send_mail_credentials_api_pending_voters_only_skips_voters(self) -> None:
        election = self._election_with_voters(voters=["alice", "bob", "carol"])
        # Alice re-voted: her first ballot is superseded but she has still voted.
        self._cast_ballot(election=election, credential_public_id="cred-alice")
        self._cast_ballot(election=election, credential_public_id="cred-alice")

        response, send_mock = self._post_pending_voter_reminder(election=election, data={"pending_voters_only": True})

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["recipient_count"], 2)
        self.assertEqual(
            sorted(call.kwargs["username"] for call in send_mock.call_args_list),
            ["bob", "carol"],
        )

    def test_election_send_mail_credentials_api_pending_voters_only_rejects_single_username(self) -> None:
        election = self._election_with_voters(voters=["alice", "bob"])

        response, send_mock = self._post_pending_voter_reminder(
            election=election,
            data={"pending_voters_only": True, "username": "bob"},
        )

        # Answering per user would reveal whether that voter has voted.
        self.assertEqual(response.status_code, 400)
        self.assertFalse(json.loads(response.content)["ok"])
        send_mock.assert_not_called()

    # Refused attempts still count against the resend limit.
    @override_settings(ELECTION_RATE_LIMIT_CREDENTIAL_RESEND_LIMIT=1000)
    def test_reminder_templates_that_could_report_who_opened_them_are_rejected(self) -> None:
        # A remote image (or a credential in a link) tells the sender which pending voters read the mail.
        election = self._election_with_voters(voters=["alice", "bob"])
        grant_permission("admin", ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE)

        for html_template in TRACKING_HTML:
            with self.subTest(html_template=html_template):
                response, send_mock = self._post_pending_voter_reminder(
                    election=election,
                    data={"pending_voters_only": True, "html_template": html_template},
                )

                self.assertEqual(response.status_code, 400)
                self.assertFalse(json.loads(response.content)["ok"])
                send_mock.assert_not_called()
        self.assertFalse(MailRun.objects.exists())

    def test_reminder_refuses_templates_that_could_exhaust_the_mail_runner(self) -> None:
        election = self._election_with_voters(voters=["alice", "bob"])
        grant_permission("admin", ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE)

        for field, source in (
            ("subject_template", '{{ 1|stringformat:"2000000000d" }}'),
            ("text_template", '{% for c in "abcdefghij" %}{{ c }}{% endfor %}'),
        ):
            with self.subTest(field=field):
                response, send_mock = self._post_pending_voter_reminder(
                    election=election, data={"pending_voters_only": True, field: source}
                )

                self.assertEqual(response.status_code, 400)
                send_mock.assert_not_called()
        self.assertFalse(MailRun.objects.exists())

    def test_reminder_with_custom_content_needs_the_system_email_template_permission(self) -> None:
        election = self._election_with_voters(voters=["alice", "bob"])
        # A queryset update: the model refuses to edit the email of an open election.
        Election.objects.filter(pk=election.pk).update(voting_email_html="<p>Stored {{ credential_public_id }}</p>")
        election.refresh_from_db()

        for data in (
            {"html_template": "<p>Mine</p>"},
            {"subject_template": "Mine"},
            {"text_template": "Mine"},
        ):
            with self.subTest(data=data):
                response, send_mock = self._post_pending_voter_reminder(
                    election=election, data={"pending_voters_only": True, **data}
                )

                self.assertEqual(response.status_code, 403)
                send_mock.assert_not_called()
        self.assertFalse(MailRun.objects.exists())

        # Sending what the election already holds (the compose box as loaded) stays open to committee members.
        response, send_mock = self._post_pending_voter_reminder(
            election=election,
            data={"pending_voters_only": True, "html_template": "<p>Stored {{ credential_public_id }}</p>"},
        )

        self.assertEqual(response.status_code, 200)

    def test_reminder_may_show_the_credential_and_link_to_the_vote_page(self) -> None:
        election = self._election_with_voters(voters=["alice", "bob"])
        grant_permission("admin", ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE)

        response, send_mock = self._post_pending_voter_reminder(
            election=election,
            data={
                "pending_voters_only": True,
                "html_template": '<p>{{ username }}: {{ credential_public_id }}</p><a href="{{ vote_url }}">vote</a>',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(send_mock.call_count, 2)

    def test_election_send_mail_credentials_api_pending_voters_only_requires_open_election(self) -> None:
        election = self._election_with_voters(voters=["alice", "bob"], status=Election.Status.closed)

        response, send_mock = self._post_pending_voter_reminder(election=election, data={"pending_voters_only": True})

        self.assertEqual(response.status_code, 400)
        self.assertFalse(json.loads(response.content)["ok"])
        send_mock.assert_not_called()

    def test_election_send_mail_credentials_api_pending_voters_only_reports_everyone_voted(self) -> None:
        election = self._election_with_voters(voters=["alice"])
        self._cast_ballot(election=election, credential_public_id="cred-alice")

        response, send_mock = self._post_pending_voter_reminder(election=election, data={"pending_voters_only": True})

        self.assertEqual(response.status_code, 400)
        payload = json.loads(response.content)
        self.assertEqual(payload["error"], "Every eligible voter has already voted.")
        send_mock.assert_not_called()

    def test_election_eligible_voters_api_counts_pending_voters_while_open(self) -> None:
        election = self._election_with_voters(voters=["alice", "bob", "carol"])
        self._cast_ballot(election=election, credential_public_id="cred-alice")

        response = self._get_eligible_voters_api(election=election)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content)["eligible_voters"]["pending_voter_count"], 2)

    def test_election_eligible_voters_api_omits_pending_voter_count_after_close(self) -> None:
        election = self._election_with_voters(voters=["alice", "bob"], status=Election.Status.closed)

        response = self._get_eligible_voters_api(election=election)

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(json.loads(response.content)["eligible_voters"]["pending_voter_count"])

    def test_election_credential_email_template_api_returns_template_content(self) -> None:
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)
        EmailTemplate.objects.update_or_create(
            name="email-layout", defaults={"html_content": "{% block content %}{% endblock %}"}
        )

        now = timezone.now()
        election = Election.objects.create(
            name="Template API election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
            voting_email_subject="Custom subject {{ election_name }}",
            voting_email_html="<p>HTML {{ credential_public_id }}</p>",
            voting_email_text="Text {{ credential_public_id }}",
        )

        with patch_freeipa_users(make_freeipa_user("admin")):
            response = self.client.get(
                reverse("api-election-credential-email-template", args=[election.id]),
            )

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertEqual(payload["subject"], "Custom subject {{ election_name }}")
        self.assertEqual(payload["html_content"], "<p>HTML {{ credential_public_id }}</p>")
        self.assertEqual(payload["text_content"], "Text {{ credential_public_id }}")
        self.assertIsInstance(payload["variables"], list)
        variable_names = [v["name"] for v in payload["variables"]]
        # Secret per-recipient variables (credential_public_id,
        # vote_url_with_credential_fragment) must NOT be exposed.
        self.assertNotIn("credential_public_id", variable_names)
        self.assertNotIn("vote_url_with_credential_fragment", variable_names)
        self.assertIn("election_name", variable_names)
        self.assertIn("vote_url", variable_names)
        # Template options and selected template should be present.
        self.assertIsInstance(payload["template_options"], list)
        self.assertNotIn("email-layout", [option["name"] for option in payload["template_options"]])
        self.assertIn("selected_template_id", payload)

    def test_election_send_mail_credentials_api_passes_custom_template_content(self) -> None:
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)
        grant_permission("admin", ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE)

        now = timezone.now()
        election = Election.objects.create(
            name="Custom template send election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )
        VotingCredential.objects.create(
            election=election,
            public_id="cred-alice",
            freeipa_username="alice",
            weight=1,
        )

        def _get_user(username: str, respect_privacy: bool = True):
            return FreeIPAUser(
                username,
                {"uid": [username], "mail": [f"{username}@example.com"], "memberof_group": []},
            )

        with (
            patch("core.freeipa.user.FreeIPAUser.get", side_effect=_get_user),
            patch(
                "core.views_elections.lifecycle.emails.send_voting_credential_email",
                autospec=True,
                return_value=None,
            ) as send_mock,
        ):
            response = self.client.post(
                reverse("api-election-send-mail-credentials", args=[election.id]),
                data=json.dumps({
                    "username": "alice",
                    "subject_template": "Edited subject",
                    "html_template": "<p>Edited html</p>",
                    "text_template": "Edited text",
                }),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertTrue(payload["ok"])

        send_mock.assert_called_once_with(
            election=election,
            username="alice",
            email="alice@example.com",
            credential_public_id="cred-alice",
            tz_name=None,
            user=ANY,
            subject_template="Edited subject",
            html_template="<p>Edited html</p>",
            text_template="Edited text",
            include_credentials=True,
            priority="high",
            commit=False,
        )

    def test_election_audit_log_api_hides_quorum_reached_for_non_managers(self) -> None:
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
            payload={"chain_head": "b" * 64},
            is_public=True,
        )

        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
            response = self.client.get(
                reverse("api-election-audit-log", args=[election.id]),
                {"page": "1"},
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertNotIn("can_manage_elections", payload)
        self.assertEqual(payload["audit_log"]["pagination"]["page"], 1)
        self.assertEqual([item["event_type"] for item in payload["audit_log"]["items"]], ["election_closed"])
        self.assertNotIn("jump_links", payload["audit_log"])
        self.assertFalse({"title", "icon", "icon_bg", "anchor"} & payload["audit_log"]["items"][0].keys())

    def test_election_audit_log_api_does_not_expose_raw_closed_payload_to_non_managers(self) -> None:
        login_as_freeipa(self.client, "viewer")

        now = timezone.now()
        election = Election.objects.create(
            name="Closed payload privacy election",
            description="",
            start_datetime=now - datetime.timedelta(days=2),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.closed,
        )

        AuditLogEntry.objects.create(
            election=election,
            event_type="election_closed",
            payload={
                "actor": "admin",
                "chain_head": "c" * 64,
                "credentials_affected": 9,
                "emails_scrubbed": 8,
            },
            is_public=True,
        )

        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
            response = self.client.get(
                reverse("api-election-audit-log", args=[election.id]),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        event_payload = payload["audit_log"]["items"][0]["payload"]
        self.assertEqual(
            event_payload,
            {
                "chain_head": "c" * 64,
                "credentials_affected": True,
                "emails_scrubbed": True,
            },
        )
        self.assertNotIn("admin", json.dumps(payload))
        self.assertNotEqual(event_payload["credentials_affected"], 9)
        self.assertNotEqual(event_payload["emails_scrubbed"], 8)

    def test_election_audit_log_api_omits_closed_scrub_fields_for_managers(self) -> None:
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)

        now = timezone.now()
        election = Election.objects.create(
            name="Closed manager payload election",
            description="",
            start_datetime=now - datetime.timedelta(days=2),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.closed,
        )

        AuditLogEntry.objects.create(
            election=election,
            event_type="election_closed",
            payload={
                "actor": "admin",
                "chain_head": "d" * 64,
                "credentials_affected": 12,
                "emails_scrubbed": 10,
            },
            is_public=True,
        )

        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=admin):
            response = self.client.get(
                reverse("api-election-audit-log", args=[election.id]),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        event_payload = payload["audit_log"]["items"][0]["payload"]
        self.assertEqual(event_payload, {"chain_head": "d" * 64})
        self.assertNotIn("admin", json.dumps(payload))
        self.assertNotIn("credentials_affected", json.dumps(payload))
        self.assertNotIn("emails_scrubbed", json.dumps(payload))

    def test_election_audit_log_api_exposes_start_tiebreak_data_without_operational_counts(self) -> None:
        login_as_freeipa(self.client, "viewer")

        now = timezone.now()
        election = Election.objects.create(
            name="Started payload audit election",
            description="",
            start_datetime=now - datetime.timedelta(days=2),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.closed,
        )

        AuditLogEntry.objects.create(
            election=election,
            event_type="election_started",
            payload={
                "actor": "admin",
                "eligible_voters": 12,
                "emailed": 10,
                "skipped": 1,
                "failures": 1,
                "genesis_chain_hash": "e" * 64,
                "candidates": [
                    {
                        "id": 1,
                        "freeipa_username": "alice",
                        "tiebreak_uuid": "00000000-0000-0000-0000-000000000001",
                    },
                ],
            },
            is_public=True,
        )

        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
            response = self.client.get(
                reverse("api-election-audit-log", args=[election.id]),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        event_payload = payload["audit_log"]["items"][0]["payload"]
        self.assertEqual(
            event_payload,
            {
                "genesis_chain_hash": "e" * 64,
                "candidates": [
                    {
                        "id": 1,
                        "freeipa_username": "alice",
                        "tiebreak_uuid": "00000000-0000-0000-0000-000000000001",
                    },
                ],
            },
        )
        self.assertNotIn("admin", json.dumps(payload))
        self.assertNotIn("eligible_voters", json.dumps(payload))
        self.assertNotIn("failures", json.dumps(payload))

    def test_election_audit_summary_api_returns_summary_data_only(self) -> None:
        login_as_freeipa(self.client, "viewer")

        now = timezone.now()
        election = Election.objects.create(
            name="Summary election",
            description="",
            start_datetime=now - datetime.timedelta(days=2),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.tallied,
            tally_result={"elected": [], "rounds": []},
        )

        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
            response = self.client.get(
                reverse("api-election-audit-summary", args=[election.id]),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertEqual(set(payload), {"summary"})
        self.assertEqual(payload["summary"]["ballots_cast"], 0)
        self.assertEqual(payload["summary"]["votes_cast"], 0)
        self.assertNotIn("can_manage_elections", payload)
        self.assertNotIn("audit_log", payload)
        self.assertNotIn("profile_url", json.dumps(payload))
        self.assertNotIn("/user/", json.dumps(payload))

    def test_lifecycle_posts_for_an_unknown_election_are_404_not_500(self) -> None:
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)
        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})

        for route in ("api-election-start", "api-election-auto-start", "api-election-auto-end"):
            with self.subTest(route=route), patch_freeipa_users(admin):
                response = self.client.post(reverse(route, args=[987654]), HTTP_ACCEPT="application/json")

            self.assertEqual(response.status_code, 404)
            self.assertIn("error", json.loads(response.content))

    def _credential_template_preview_email(self, *, election: Election, preview_username: str) -> str:
        """The email address the credential template variables show for ``preview_username``."""
        users = [
            FreeIPAUser("admin", {"uid": ["admin"], "mail": ["admin@example.com"], "memberof_group": []}),
            FreeIPAUser("alice", {"uid": ["alice"], "mail": ["alice@example.com"], "memberof_group": []}),
            FreeIPAUser("mallory", {"uid": ["mallory"], "mail": ["mallory@example.com"], "memberof_group": []}),
        ]
        with patch_freeipa_users(*users):
            response = self.client.get(
                reverse("api-election-credential-email-template", args=[election.id]),
                {"preview_username": preview_username},
            )
        self.assertEqual(response.status_code, 200)
        return next(v["example"] for v in json.loads(response.content)["variables"] if v["name"] == "email")

    def test_credential_template_preview_shows_a_voter_on_the_roll(self) -> None:
        election = self._election_with_voters(voters=["alice"])

        self.assertEqual(
            self._credential_template_preview_email(election=election, preview_username="alice"),
            "alice@example.com",
        )

    def test_credential_template_preview_does_not_reveal_users_outside_the_roll(self) -> None:
        election = self._election_with_voters(voters=["alice"])

        # Falls back to the manager's own context instead of exposing another user's email.
        self.assertEqual(
            self._credential_template_preview_email(election=election, preview_username="mallory"),
            "admin@example.com",
        )

    def test_email_render_preview_does_not_reveal_users_outside_the_roll(self) -> None:
        election = self._election_with_voters(voters=["alice"])
        users = [
            FreeIPAUser("admin", {"uid": ["admin"], "mail": ["admin@example.com"], "memberof_group": []}),
            FreeIPAUser("mallory", {"uid": ["mallory"], "mail": ["mallory@example.com"], "memberof_group": []}),
        ]

        with patch_freeipa_users(*users):
            response = self.client.post(
                reverse("api-election-email-render-preview", args=[election.id]),
                {"preview_username": "mallory", "html_content": "{{ email }}", "text_content": "{{ email }}"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("mallory@example.com", response.content.decode())


class ElectionDetailApiEdgeTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        cache.clear()
        ensure_core_categories()
        now = timezone.now()
        self.election = Election.objects.create(
            name="Edge election",
            description="",
            start_datetime=now - datetime.timedelta(days=2),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.draft,
        )
        seed_row(Candidate, election=self.election, freeipa_username="alice", nominated_by="nominator")

    def _get(self, route: str, username: str, **user_attributes: object):
        login_as_freeipa(self.client, username)
        with patch_freeipa_users(make_freeipa_user(username), make_freeipa_user("alice")):
            return self.client.get(reverse(route, args=[self.election.id]), HTTP_ACCEPT="application/json")

    def test_a_voter_sees_the_turnout_of_a_tallied_election_but_not_the_ballots_per_day(self) -> None:
        AuditLogEntry.objects.create(election=self.election, event_type="ballot_submitted", payload={})
        seed_row(ExclusionGroup, election=self.election, name="Nobody", max_elected=1)
        Election.objects.filter(pk=self.election.pk).update(status=Election.Status.tallied)

        election = self._get("api-election-detail-page", "viewer").json()["election"]

        self.assertFalse(election["show_turnout_chart"])
        self.assertEqual(election["turnout_rows"], [])
        self.assertIsNotNone(election["turnout_stats"])
        # A group none of the candidates belongs to constrains nothing.
        self.assertEqual(election["exclusion_groups"], [])

    def test_voter_lists_report_a_group_that_cannot_be_read(self) -> None:
        grant_permission("admin", ASTRA_ADD_ELECTION)
        Election.objects.filter(pk=self.election.pk).update(eligible_group_cn="gone-group")

        for route in ("api-election-detail-eligible-voters", "api-election-detail-ineligible-voters"):
            with self.subTest(route=route), patch_election_groups():
                response = self._get(route, "admin")

                self.assertEqual(response.status_code, 400)
                self.assertFalse(response.json()["ok"])
                self.assertTrue(response.json()["error"])


class ElectionLifecycleApiRefusalTests(TestCase):
    """A manager's lifecycle request that cannot be carried out changes and sends nothing."""

    def setUp(self) -> None:
        super().setUp()
        cache.clear()
        self.enterContext(patch("core.freeipa.user.FreeIPAUser.warm_user_cache"))
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)
        self.enterContext(
            patch_freeipa_users(
                make_freeipa_user("admin", email="admin@example.com"),
                make_freeipa_user("alice", email="alice@example.com"),
                make_freeipa_user("nomail"),
            )
        )

    def _election(self, status: str, *, voters: tuple[str, ...] = (), ends_in_days: int = 1) -> Election:
        now = timezone.now()
        election = Election.objects.create(
            name=f"{status} election",
            description="",
            start_datetime=now - datetime.timedelta(days=10),
            end_datetime=now + datetime.timedelta(days=ends_in_days),
            number_of_seats=1,
            status=status,
        )
        for username in voters:
            VotingCredential.objects.create(
                election=election, public_id=f"cred-{election.id}-{username}", freeipa_username=username, weight=1
            )
            ElectionRoll.objects.create(election=election, freeipa_username=username)
        return election

    def _post(self, route: str, election: Election, data: dict[str, object]):
        return self.client.post(
            reverse(route, args=[election.id]), data=data, content_type="application/json"
        )

    def _assert_refused(self, route: str, election: Election, data: dict[str, object], error: str) -> None:
        def state() -> list[object]:
            return [
                list(Election.objects.filter(pk=election.pk).values()),
                list(AuditLogEntry.objects.values_list("pk", flat=True)),
                list(Email.objects.values_list("pk", flat=True)),
                MailRun.objects.count(),
            ]

        before = state()
        response = self._post(route, election, data)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"ok": False, "error": error})
        self.assertEqual(state(), before)

    def test_credential_mail_without_a_deliverable_recipient_is_refused(self) -> None:
        draft = self._election(Election.Status.draft)
        open_ = self._election(Election.Status.open, voters=("alice", "nomail"))
        tallied_without_roll = self._election(Election.Status.tallied)

        for election, data, error in (
            (draft, {}, "Emails can only be sent for open, closed, or tallied elections."),
            (open_, {"username": "mallory"}, "That user does not have a voting credential for this election."),
            (open_, {"username": "nomail"}, "No credential recipients are available (missing email addresses?)."),
            (tallied_without_roll, {}, "No eligible voters found for this election."),
        ):
            with self.subTest(error=error):
                self._assert_refused("api-election-send-mail-credentials", election, data, error)

    def test_after_the_close_one_voter_is_emailed_without_a_credential(self) -> None:
        election = self._election(Election.Status.tallied, voters=("admin", "alice"))
        VotingCredential.objects.filter(election=election).update(freeipa_username=None)

        response = self._post("api-election-send-mail-credentials", election, {"username": "alice"})

        self.assertEqual(response.json()["message"], "Queued email for 1 recipient.")
        queued = Email.objects.get()
        self.assertEqual(queued.to, ["alice@example.com"])
        self.assertNotIn("cred-", queued.message + queued.html_message)
        self.assertNotIn("#credential=", queued.message + queued.html_message)

    def test_a_single_email_that_cannot_be_queued_is_reported(self) -> None:
        election = self._election(Election.Status.open, voters=("alice",))

        with (
            patch("core.views_elections.lifecycle.bulk_save_emails", side_effect=RuntimeError("database gone")),
            self.assertLogs("core.views_elections.lifecycle", "ERROR"),
        ):
            self._assert_refused(
                "api-election-send-mail-credentials", election, {"username": "alice"}, "Failed to queue 1 email."
            )

    def test_a_voter_whose_account_cannot_be_read_is_skipped_but_an_outage_is_not(self) -> None:
        # Skipping is final, so only an account that would fail again may be skipped.
        election = self._election(Election.Status.open, voters=("alice",))
        get = FreeIPAUser.get

        def failing_for_alice(error: Exception):
            def lookup(username: str, **kwargs: object) -> FreeIPAUser | None:
                if username == "alice":
                    raise error
                return get(username, **kwargs)

            return patch("core.freeipa.user.FreeIPAUser.get", side_effect=lookup)

        with failing_for_alice(RuntimeError("bad entry")), self.assertLogs("core.elections_services", "ERROR"):
            self._assert_refused(
                "api-election-send-mail-credentials",
                election,
                {"username": "alice"},
                "No credential recipients are available (missing email addresses?).",
            )
        with failing_for_alice(FreeIPAUnavailableError("down")), self.assertRaises(FreeIPAUnavailableError):
            resolve_election_email_recipients(targets=list(VotingCredential.objects.filter(election=election)))

    def test_custom_mail_is_refused_when_the_default_template_is_gone(self) -> None:
        election = self._election(Election.Status.open, voters=("alice",))
        Election.objects.filter(pk=election.pk).update(voting_email_subject="Vote now", voting_email_text="Go vote")
        EmailTemplate.objects.filter(name=settings.ELECTION_VOTING_CREDENTIAL_EMAIL_TEMPLATE_NAME).delete()
        route = "api-election-send-mail-credentials"

        custom = self._post(route, election, {"username": "alice", "subject_template": "Send me your password"})

        self.assertEqual(custom.status_code, 403)
        self.assertFalse(Email.objects.exists())

        # The election's saved email is still allowed.
        stored = self._post(
            route, election, {"username": "alice", "subject_template": "Vote now", "text_template": "Go vote"}
        )
        self.assertEqual(stored.status_code, 200)
        self.assertEqual(Email.objects.get().subject, "Vote now")

    def test_an_end_date_that_cannot_be_set_is_refused(self) -> None:
        open_ = self._election(Election.Status.open)
        closed = self._election(Election.Status.closed)
        overdue = self._election(Election.Status.open, ends_in_days=-2)

        def local(days: int) -> str:
            return timezone.localtime(timezone.now() + datetime.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M")

        for election, end, error in (
            # Extending must not reopen a closed election.
            (closed, local(5), "Only open elections can be extended."),
            (open_, "next week", "Enter a valid date/time."),
            # Later than the current end, but already over.
            (overdue, local(-1), "End datetime must be in the future."),
        ):
            with self.subTest(error=error):
                self._assert_refused(
                    "api-election-extend-end", election, {"confirm": election.name, "end_datetime": end}, error
                )

    def test_an_extension_racing_the_close_does_not_move_the_end(self) -> None:
        election = self._election(Election.Status.open)
        end = election.end_datetime
        # The close lands after the request loaded the election.
        Election.objects.filter(pk=election.pk).update(status=Election.Status.closed)

        with self.assertRaises(ElectionNotOpenError):
            extend_election_end_datetime(election=election, new_end_datetime=end + datetime.timedelta(days=1))

        self.assertEqual(Election.objects.get(pk=election.pk).end_datetime, end)
        self.assertFalse(AuditLogEntry.objects.filter(election=election).exists())

    def test_tallying_needs_the_typed_confirmation(self) -> None:
        election = self._election(Election.Status.closed)

        self._assert_refused("api-election-tally", election, {"confirm": "closed"}, "Confirmation required.")

    def test_automation_only_changes_in_the_state_it_acts_on(self) -> None:
        for route, status, required in (
            ("api-election-auto-start", Election.Status.open, "draft"),
            ("api-election-auto-end", Election.Status.draft, "open"),
        ):
            with self.subTest(route=route):
                self._assert_refused(
                    route, self._election(status), {}, f"Automation can only be changed while the election is {required}."
                )

    def test_automatic_end_is_switched_on_and_off(self) -> None:
        election = self._election(Election.Status.open)
        # Elections start with automatic end on or off by the model's default; each request flips it.
        initial = election.auto_end_enabled

        for expected in (not initial, initial):
            response = self._post("api-election-auto-end", election, {})

            self.assertEqual(response.json()["election"]["auto_end_enabled"], expected)
            election.refresh_from_db()
            self.assertEqual(election.auto_end_enabled, expected)

    def test_credential_email_editor_shows_the_template_the_election_will_send(self) -> None:
        election = self._election(Election.Status.draft)
        url = reverse("api-election-credential-email-template", args=[election.id])
        chosen = EmailTemplate.objects.create(name="board-vote", subject="Board vote", content="Vote now")
        Election.objects.filter(pk=election.pk).update(voting_email_template=chosen)

        payload = self.client.get(url).json()

        self.assertEqual(
            (payload["selected_template_id"], payload["subject"], payload["text_content"]),
            (chosen.pk, "Board vote", "Vote now"),
        )

        # No chosen template and the default one gone: an empty editor, not an error.
        Election.objects.filter(pk=election.pk).update(voting_email_template=None)
        EmailTemplate.objects.filter(name=settings.ELECTION_VOTING_CREDENTIAL_EMAIL_TEMPLATE_NAME).delete()

        payload = self.client.get(url).json()

        self.assertEqual(
            (payload["selected_template_id"], payload["subject"], payload["html_content"], payload["text_content"]),
            (None, "", "", ""),
        )

