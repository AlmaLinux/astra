
import datetime
import re
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.elections_services import ElectionError
from core.freeipa.user import FreeIPAUser
from core.models import (
    AuditLogEntry,
    Ballot,
    Candidate,
    Election,
    ExclusionGroup,
    ExclusionGroupCandidate,
    FreeIPAPermissionGrant,
    Membership,
    MembershipType,
)
from core.permissions import ASTRA_ADD_ELECTION
from core.tests.ballot_chain import compute_chain_hash
from core.tests.utils_test_data import (
    ensure_core_categories,
    grant_permission,
    login_as_freeipa,
    make_freeipa_user,
    patch_freeipa_users,
    seed_row,
)
from core.tokens import election_genesis_chain_hash


class ElectionsListDraftVisibilityTests(TestCase):
    def test_elections_list_hides_drafts_for_non_managers(self) -> None:
        login_as_freeipa(self.client, "viewer")

        now = timezone.now()
        Election.objects.create(
            name="Published election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )
        Election.objects.create(
            name="Draft election",
            description="",
            start_datetime=now + datetime.timedelta(days=10),
            end_datetime=now + datetime.timedelta(days=11),
            number_of_seats=1,
            status=Election.Status.draft,
        )

        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})

        with patch_freeipa_users(viewer):
            resp = self.client.get(reverse("elections"))
            api_resp = self.client.get(reverse("api-elections"), HTTP_ACCEPT="application/json")

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'data-elections-root')
        self.assertContains(resp, reverse("api-elections"))
        self.assertContains(resp, 'data-elections-edit-url-template="/elections/__election_id__/edit/"')
        self.assertNotContains(resp, "Draft election")
        self.assertNotContains(resp, "Published election")

        self.assertEqual(api_resp.status_code, 200)
        payload = api_resp.json()
        self.assertEqual([item["name"] for item in payload["items"]], ["Published election"])
        self.assertNotIn("detail_url", payload["items"][0])
        self.assertNotIn("edit_url", payload["items"][0])

    def test_elections_list_shows_drafts_for_managers_and_links_to_edit(self) -> None:
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)

        now = timezone.now()
        Election.objects.create(
            name="Published election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )
        Election.objects.create(
            name="Draft election",
            description="",
            start_datetime=now + datetime.timedelta(days=10),
            end_datetime=now + datetime.timedelta(days=11),
            number_of_seats=1,
            status=Election.Status.draft,
        )

        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})

        with patch_freeipa_users(admin):
            resp = self.client.get(reverse("elections"))
            api_resp = self.client.get(reverse("api-elections"), HTTP_ACCEPT="application/json")

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'data-elections-root')
        self.assertContains(resp, reverse("election-edit", args=[0]))
        self.assertContains(resp, 'data-elections-edit-url-template="/elections/__election_id__/edit/"')
        self.assertNotContains(resp, "Draft election")
        self.assertNotContains(resp, "Published election")

        self.assertEqual(api_resp.status_code, 200)
        payload = api_resp.json()
        names = [item["name"] for item in payload["items"]]
        self.assertEqual(names, ["Draft election", "Published election"])
        self.assertNotIn("detail_url", payload["items"][0])
        self.assertNotIn("edit_url", payload["items"][0])
        self.assertNotIn("detail_url", payload["items"][1])
        self.assertNotIn("edit_url", payload["items"][1])


class ElectionsListGroupingTests(TestCase):
    def test_elections_list_splits_open_and_past_elections(self) -> None:
        login_as_freeipa(self.client, "viewer")

        now = timezone.now()
        Election.objects.create(
            name="Open election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )
        Election.objects.create(
            name="Past election",
            description="",
            start_datetime=now - datetime.timedelta(days=10),
            end_datetime=now - datetime.timedelta(days=9),
            number_of_seats=1,
            status=Election.Status.closed,
        )

        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
            resp = self.client.get(reverse("elections"))
            api_resp = self.client.get(reverse("api-elections"), HTTP_ACCEPT="application/json")

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'data-elections-root')
        self.assertNotContains(resp, "Open election")
        self.assertNotContains(resp, "Past election")

        self.assertEqual(api_resp.status_code, 200)
        payload = api_resp.json()
        self.assertEqual([item["name"] for item in payload["items"]], ["Open election", "Past election"])
        self.assertNotIn("detail_url", payload["items"][0])
        self.assertNotIn("edit_url", payload["items"][0])
        self.assertNotIn("detail_url", payload["items"][1])
        self.assertNotIn("edit_url", payload["items"][1])


class ElectionsDeletedVisibilityTests(TestCase):
    def test_elections_list_hides_deleted_for_non_managers(self) -> None:
        login_as_freeipa(self.client, "viewer")

        now = timezone.now()
        Election.objects.create(
            name="Visible election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )
        deleted = Election.objects.create(
            name="Deleted election",
            description="",
            start_datetime=now - datetime.timedelta(days=10),
            end_datetime=now - datetime.timedelta(days=9),
            number_of_seats=1,
            status="deleted",
        )

        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
            resp = self.client.get(reverse("elections"))
            api_resp = self.client.get(reverse("api-elections"), HTTP_ACCEPT="application/json")

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'data-elections-root')
        self.assertNotContains(resp, "Visible election")
        self.assertNotContains(resp, "Deleted election")
        self.assertNotContains(resp, reverse("election-detail", args=[deleted.id]))

        self.assertEqual(api_resp.status_code, 200)
        self.assertEqual([item["name"] for item in api_resp.json()["items"]], ["Visible election"])

    def test_elections_list_hides_deleted_for_managers(self) -> None:
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)

        now = timezone.now()
        Election.objects.create(
            name="Visible election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )
        deleted = Election.objects.create(
            name="Deleted election",
            description="",
            start_datetime=now - datetime.timedelta(days=10),
            end_datetime=now - datetime.timedelta(days=9),
            number_of_seats=1,
            status="deleted",
        )

        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=admin):
            resp = self.client.get(reverse("elections"))
            api_resp = self.client.get(reverse("api-elections"), HTTP_ACCEPT="application/json")

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'data-elections-root')
        self.assertNotContains(resp, "Visible election")
        self.assertNotContains(resp, "Deleted election")
        self.assertNotContains(resp, reverse("election-edit", args=[deleted.id]))

        self.assertEqual(api_resp.status_code, 200)
        self.assertEqual([item["name"] for item in api_resp.json()["items"]], ["Visible election"])

    def test_election_detail_returns_404_for_deleted(self) -> None:
        login_as_freeipa(self.client, "viewer")

        now = timezone.now()
        deleted = Election.objects.create(
            name="Deleted election",
            description="",
            start_datetime=now - datetime.timedelta(days=10),
            end_datetime=now - datetime.timedelta(days=9),
            number_of_seats=1,
            status="deleted",
        )

        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
            resp = self.client.get(reverse("election-detail", args=[deleted.id]))
        self.assertEqual(resp.status_code, 404)


class ElectionDetailServerLinksTests(TestCase):
    def test_open_election_detail_links_only_to_pages_that_exist(self) -> None:
        # The audit log and the public JSON exports 404 until voting ends, so an open election's
        # page must not link to them.
        login_as_freeipa(self.client, "viewer")
        now = timezone.now()
        election = Election.objects.create(
            name="Open election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )

        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
            resp = self.client.get(reverse("election-detail", args=[election.id]))
            self.assertEqual(resp.status_code, 200)
            election_links = sorted(
                {href for href in re.findall(r'href="([^"#]+)"', resp.content.decode()) if href.startswith("/elections/")}
            )
            broken = [href for href in election_links if self.client.get(href).status_code >= 400]

        self.assertEqual(broken, [])


@override_settings(ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS=1)
class ElectionDetailManagerUIStatsTests(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        ensure_core_categories()

    def setUp(self) -> None:
        super().setUp()
        # Voter grids name their rows through the batched lookup; every voter is a plain account.
        self.enterContext(
            patch(
                "core.freeipa.user.FreeIPAUser.get_many",
                side_effect=lambda usernames, **_kwargs: {name.lower(): make_freeipa_user(name) for name in usernames},
            )
        )

    def test_turnout_progress_bars_visible_only_to_managers(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Turnout election",
            description="",
            start_datetime=now + datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=2),
            number_of_seats=1,
            status=Election.Status.open,
        )

        mt = MembershipType.objects.create(
            code="voter",
            name="Voter",
            votes=2,
            category_id="individual",
            enabled=True,
        )
        for username in ("voter1", "voter2"):
            Membership.objects.create(
                target_username=username,
                membership_type=mt,
                created_at=now - datetime.timedelta(days=10),
                expires_at=now + datetime.timedelta(days=365),
            )

        ballot_hash = Ballot.compute_hash(
            election_id=election.id,
            credential_public_id="cred-1",
            ranking=[],
            weight=2,
            nonce="0" * 32,
        )
        genesis_hash = election_genesis_chain_hash(election.id)
        chain_hash = compute_chain_hash(previous_chain_hash=genesis_hash, ballot_hash=ballot_hash)
        Ballot.objects.create(
            election=election,
            credential_public_id="cred-1",
            ranking=[],
            weight=2,
            ballot_hash=ballot_hash,
            previous_chain_hash=genesis_hash,
            chain_hash=chain_hash,
        )

        # Non-manager
        login_as_freeipa(self.client, "viewer")
        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})

        with patch_freeipa_users(viewer):
            resp = self.client.get(reverse("election-detail", args=[election.id]))
        self.assertEqual(resp.status_code, 200)

        # Manager
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)
        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})

        with (
            patch_freeipa_users(admin),
            patch("core.elections_eligibility.snapshot_freeipa_users", return_value=[]),
        ):
            resp = self.client.get(reverse("election-detail", args=[election.id]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, reverse("api-election-detail-page", args=[election.id]))

        # ChartJS is loaded for the Vue turnout timeline.
        self.assertContains(resp, 'src="/static/core/vendor/chartjs/chart.umd.min.js"')

        with (
            patch_freeipa_users(admin),
            patch("core.elections_eligibility.snapshot_freeipa_users", return_value=[]),
        ):
            api_resp = self.client.get(reverse("api-election-detail-page", args=[election.id]))
        self.assertEqual(api_resp.status_code, 200)
        election_payload = api_resp.json()["election"]
        self.assertTrue(election_payload["show_turnout_chart"])
        self.assertEqual(election_payload["turnout_stats"]["participating_voter_count"], 1)
        self.assertEqual(election_payload["turnout_stats"]["participating_vote_weight_total"], 2)
        self.assertEqual(election_payload["turnout_rows"], [])

    def test_election_voting_window_renders_in_users_timezone(self) -> None:
        # If the user has a FreeIPA timezone configured, our middleware activates it.
        # The API should therefore provide display datetimes in that timezone for Vue.
        start_utc = timezone.make_aware(datetime.datetime(2026, 1, 2, 12, 0, 0), timezone=timezone.UTC)
        end_utc = timezone.make_aware(datetime.datetime(2026, 1, 2, 14, 0, 0), timezone=timezone.UTC)

        election = Election.objects.create(
            name="TZ election",
            description="",
            start_datetime=start_utc,
            end_datetime=end_utc,
            number_of_seats=1,
            status=Election.Status.open,
        )

        login_as_freeipa(self.client, "viewer")
        viewer = FreeIPAUser(
            "viewer",
            {
                "uid": ["viewer"],
                "memberof_group": [],
                "fasTimezone": "Europe/Paris",
            },
        )

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
            resp = self.client.get(reverse("election-detail", args=[election.id]))
            api_resp = self.client.get(reverse("api-election-detail-page", args=[election.id]))

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, reverse("api-election-detail-page", args=[election.id]))

        self.assertEqual(api_resp.status_code, 200)
        payload = api_resp.json()["election"]
        self.assertEqual(payload["viewer_timezone"], "Europe/Paris")
        self.assertEqual(payload["start_datetime"], start_utc.isoformat())
        self.assertEqual(payload["end_datetime"], end_utc.isoformat())

    def test_turnout_chart_includes_zero_days_since_start(self) -> None:
        today = datetime.date(2026, 1, 2)
        now = timezone.make_aware(datetime.datetime(2026, 1, 2, 12, 0, 0))
        start_dt = timezone.make_aware(datetime.datetime(2025, 12, 30, 9, 0, 0))

        election = Election.objects.create(
            name="Turnout chart gaps",
            description="",
            start_datetime=start_dt,
            end_datetime=now + datetime.timedelta(days=10),
            number_of_seats=1,
            status=Election.Status.open,
        )

        # Minimal eligible voters so turnout widget renders.
        mt = MembershipType.objects.create(
            code="voter",
            name="Voter",
            votes=1,
            category_id="individual",
            enabled=True,
        )
        Membership.objects.create(
            target_username="voter1",
            membership_type=mt,
            created_at=start_dt - datetime.timedelta(days=10),
            expires_at=now + datetime.timedelta(days=365),
        )

        # Create ballot_submitted audit rows on only some days.
        e0 = AuditLogEntry.objects.create(election=election, event_type="ballot_submitted", payload={}, is_public=False)
        e1 = AuditLogEntry.objects.create(election=election, event_type="ballot_submitted", payload={}, is_public=False)
        # 2025-12-30: 1
        AuditLogEntry.objects.filter(pk=e0.pk).update(timestamp=start_dt)
        # 2026-01-01: 1
        AuditLogEntry.objects.filter(pk=e1.pk).update(timestamp=timezone.make_aware(datetime.datetime(2026, 1, 1, 8, 0, 0)))

        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)
        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})

        def _localdate_side_effect(dt: datetime.datetime | None = None) -> datetime.date:
            if dt is None:
                return today
            return timezone.localtime(dt).date()

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=admin),
            patch("core.elections_eligibility.snapshot_freeipa_users", return_value=[]),
            patch("core.views_elections.detail.timezone.localdate", side_effect=_localdate_side_effect),
        ):
            resp = self.client.get(reverse("election-detail", args=[election.id]))

        self.assertEqual(resp.status_code, 200)

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=admin),
            patch("core.elections_eligibility.snapshot_freeipa_users", return_value=[]),
            patch("core.views_elections.detail.timezone.localdate", side_effect=_localdate_side_effect),
        ):
            api_resp = self.client.get(reverse("api-election-detail-page", args=[election.id]))
        self.assertEqual(api_resp.status_code, 200)
        payload = api_resp.json()["election"]

        self.assertEqual(
            payload["turnout_rows"],
            [
                {"day": "2025-12-30", "count": 1},
                {"day": "2026-01-01", "count": 1},
            ],
        )
        self.assertEqual(payload["viewer_timezone"], "UTC")

    def test_turnout_chart_uses_election_end_day_after_close(self) -> None:
        # When an election is closed, the votes-per-day chart should extend only
        # through election.end_datetime (not through "today").
        today = datetime.date(2026, 1, 2)
        now = timezone.make_aware(datetime.datetime(2026, 1, 2, 12, 0, 0))
        start_dt = timezone.make_aware(datetime.datetime(2025, 12, 30, 9, 0, 0))
        end_dt = timezone.make_aware(datetime.datetime(2026, 1, 1, 10, 0, 0))

        election = Election.objects.create(
            name="Turnout chart closed",
            description="",
            start_datetime=start_dt,
            end_datetime=end_dt,
            number_of_seats=1,
            status=Election.Status.closed,
        )

        mt = MembershipType.objects.create(
            code="voter",
            name="Voter",
            votes=1,
            category_id="individual",
            enabled=True,
        )
        Membership.objects.create(
            target_username="voter1",
            membership_type=mt,
            created_at=start_dt - datetime.timedelta(days=10),
            expires_at=now + datetime.timedelta(days=365),
        )

        e0 = AuditLogEntry.objects.create(election=election, event_type="ballot_submitted", payload={}, is_public=False)
        # 2025-12-30
        AuditLogEntry.objects.filter(pk=e0.pk).update(timestamp=start_dt)

        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)
        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})

        def _localdate_side_effect(dt: datetime.datetime | None = None) -> datetime.date:
            if dt is None:
                return today
            return timezone.localtime(dt).date()

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=admin),
            patch("core.elections_eligibility.snapshot_freeipa_users", return_value=[]),
            patch("core.views_elections.detail.timezone.localdate", side_effect=_localdate_side_effect),
        ):
            resp = self.client.get(reverse("election-detail", args=[election.id]))

        self.assertEqual(resp.status_code, 200)
        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=admin),
            patch("core.elections_eligibility.snapshot_freeipa_users", return_value=[]),
            patch("core.views_elections.detail.timezone.localdate", side_effect=_localdate_side_effect),
        ):
            api_resp = self.client.get(reverse("api-election-detail-page", args=[election.id]))
        self.assertEqual(api_resp.status_code, 200)
        payload = api_resp.json()["election"]

        self.assertEqual(payload["turnout_rows"], [{"day": "2025-12-30", "count": 1}])
        self.assertEqual(payload["end_datetime"], end_dt.isoformat())

    def test_turnout_chart_renders_for_tallied_election_for_manager(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Turnout tallied",
            description="",
            start_datetime=now - datetime.timedelta(days=2),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.tallied,
            tally_result={"elected": []},
        )

        mt = MembershipType.objects.create(
            code="voter",
            name="Voter",
            votes=1,
            category_id="individual",
            enabled=True,
        )
        Membership.objects.create(
            target_username="voter1",
            membership_type=mt,
            created_at=now - datetime.timedelta(days=365),
            expires_at=now + datetime.timedelta(days=365),
        )

        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)
        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=admin),
            patch("core.elections_eligibility.snapshot_freeipa_users", return_value=[]),
        ):
            resp = self.client.get(reverse("election-detail", args=[election.id]))

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'src="/static/core/vendor/chartjs/chart.umd.min.js"')

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=admin),
            patch("core.elections_eligibility.snapshot_freeipa_users", return_value=[]),
        ):
            api_resp = self.client.get(reverse("api-election-detail-page", args=[election.id]))
        self.assertEqual(api_resp.status_code, 200)
        self.assertTrue(api_resp.json()["election"]["show_turnout_chart"])

    @override_settings(ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS=30)
    def test_ineligible_voters_render_with_modal_details_for_manager(self) -> None:
        now = timezone.make_aware(datetime.datetime(2026, 2, 1, 12, 0, 0))
        start_dt = timezone.make_aware(datetime.datetime(2026, 2, 10, 12, 0, 0))

        election = Election.objects.create(
            name="Ineligible voter UI election",
            description="",
            start_datetime=start_dt,
            end_datetime=start_dt + datetime.timedelta(days=7),
            number_of_seats=1,
            status=Election.Status.open,
        )

        mt = MembershipType.objects.create(
            code="voter",
            name="Voter",
            votes=1,
            category_id="individual",
            enabled=True,
        )

        Membership.objects.create(
            target_username="bob",
            membership_type=mt,
            # Term start too recent for a 30-day minimum at election start.
            created_at=now,
            expires_at=start_dt + datetime.timedelta(days=365),
        )

        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)
        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})

        freeipa_users = [
            FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []}),
            FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": []}),
        ]

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=admin),
            patch("core.elections_eligibility.snapshot_freeipa_users", return_value=freeipa_users),
        ):
            resp = self.client.get(reverse("election-detail", args=[election.id]))
            api_resp = self.client.get(
                reverse("api-election-detail-ineligible-voters", args=[election.id]),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'data-election-detail-voters')
        self.assertContains(resp, reverse("api-election-detail-eligible-voters", args=[election.id]))
        self.assertContains(resp, reverse("api-election-detail-ineligible-voters", args=[election.id]))
        self.assertNotContains(resp, "bob")

        self.assertEqual(api_resp.status_code, 200)
        payload = api_resp.json()
        self.assertIn("bob", [item["username"] for item in payload["ineligible_voters"]["items"]])

        details = payload["ineligible_voters"]["details_by_username"]["bob"]
        self.assertEqual(details["reason"], "too_new")
        self.assertEqual(details["term_start_date"], "2026-02-01")
        self.assertEqual(details["election_start_date"], "2026-02-10")

    @override_settings(ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS=30)
    def test_ineligible_voter_modal_preserves_zero_days_at_start(self) -> None:
        start_dt = timezone.make_aware(datetime.datetime(2026, 2, 10, 12, 0, 0))

        election = Election.objects.create(
            name="Zero days election",
            description="",
            start_datetime=start_dt,
            end_datetime=start_dt + datetime.timedelta(days=7),
            number_of_seats=1,
            status=Election.Status.open,
        )

        mt = MembershipType.objects.create(
            code="voter",
            name="Voter",
            votes=1,
            category_id="individual",
            enabled=True,
        )

        Membership.objects.create(
            target_username="bob",
            membership_type=mt,
            created_at=start_dt,
            expires_at=start_dt + datetime.timedelta(days=365),
        )

        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)
        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})

        freeipa_users = [
            FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []}),
            FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": []}),
        ]

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=admin),
            patch("core.elections_eligibility.snapshot_freeipa_users", return_value=freeipa_users),
        ):
            resp = self.client.get(reverse("election-detail", args=[election.id]))
            api_resp = self.client.get(
                reverse("api-election-detail-ineligible-voters", args=[election.id]),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'data-election-detail-voters')

        self.assertEqual(api_resp.status_code, 200)
        details = api_resp.json()["ineligible_voters"]["details_by_username"]["bob"]
        self.assertEqual(details["days_at_start"], 0)
        self.assertEqual(details["days_short"], 30)

    @override_settings(ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS=30)
    def test_ineligible_voters_card_is_visible_and_renders_when_empty_for_manager(self) -> None:
        now = timezone.make_aware(datetime.datetime(2026, 2, 1, 12, 0, 0))
        start_dt = timezone.make_aware(datetime.datetime(2026, 2, 10, 12, 0, 0))

        election = Election.objects.create(
            name="Eligible only election",
            description="",
            start_datetime=start_dt,
            end_datetime=start_dt + datetime.timedelta(days=7),
            number_of_seats=1,
            status=Election.Status.open,
        )

        mt = MembershipType.objects.create(
            code="voter",
            name="Voter",
            votes=1,
            category_id="individual",
            enabled=True,
        )

        Membership.objects.create(
            target_username="alice",
            membership_type=mt,
            # Eligible: membership term start is old enough.
            created_at=now - datetime.timedelta(days=365),
            expires_at=start_dt + datetime.timedelta(days=365),
        )

        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)
        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})

        freeipa_users = [FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": []})]

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=admin),
            patch("core.elections_eligibility.snapshot_freeipa_users", return_value=freeipa_users),
        ):
            resp = self.client.get(reverse("election-detail", args=[election.id]))
            api_resp = self.client.get(
                reverse("api-election-detail-ineligible-voters", args=[election.id]),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'data-election-detail-voters')
        self.assertNotContains(resp, "No ineligible voters found.")

        self.assertEqual(api_resp.status_code, 200)
        payload = api_resp.json()
        self.assertEqual(payload["ineligible_voters"]["items"], [])
        self.assertEqual(payload["ineligible_voters"]["pagination"]["count"], 0)

    @override_settings(ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS=30)
    def test_ineligible_voters_username_search_filters_before_pagination(self) -> None:
        now = timezone.make_aware(datetime.datetime(2026, 2, 1, 12, 0, 0))
        start_dt = timezone.make_aware(datetime.datetime(2026, 2, 10, 12, 0, 0))

        election = Election.objects.create(
            name="Ineligible voter search election",
            description="",
            start_datetime=start_dt,
            end_datetime=start_dt + datetime.timedelta(days=7),
            number_of_seats=1,
            status=Election.Status.open,
        )

        mt = MembershipType.objects.create(
            code="voter",
            name="Voter",
            votes=1,
            category_id="individual",
            enabled=True,
        )

        for username in ("bob", "alice"):
            Membership.objects.create(
                target_username=username,
                membership_type=mt,
                created_at=now,
                expires_at=start_dt + datetime.timedelta(days=365),
            )

        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)
        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})

        freeipa_users = [
            FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": []}),
            FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": []}),
        ]

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=admin),
            patch("core.elections_eligibility.snapshot_freeipa_users", return_value=freeipa_users),
        ):
            resp = self.client.get(
                reverse("api-election-detail-ineligible-voters", args=[election.id]),
                {"q": "bo"},
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertEqual([item["username"] for item in payload["ineligible_voters"]["items"]], ["bob"])

    def test_eligible_voters_username_search_filters_grid(self) -> None:
        now = timezone.make_aware(datetime.datetime(2026, 2, 1, 12, 0, 0))
        start_dt = timezone.make_aware(datetime.datetime(2026, 2, 10, 12, 0, 0))

        election = Election.objects.create(
            name="Eligible voter search election",
            description="",
            start_datetime=start_dt,
            end_datetime=start_dt + datetime.timedelta(days=7),
            number_of_seats=1,
            status=Election.Status.open,
        )

        mt = MembershipType.objects.create(
            code="voter",
            name="Voter",
            votes=1,
            category_id="individual",
            enabled=True,
        )

        for username in ("alice", "bob"):
            Membership.objects.create(
                target_username=username,
                membership_type=mt,
                created_at=now - datetime.timedelta(days=365),
                expires_at=start_dt + datetime.timedelta(days=365),
            )

        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)
        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})

        freeipa_users = [
            FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": []}),
            FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": []}),
        ]

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=admin),
            patch("core.elections_eligibility.snapshot_freeipa_users", return_value=freeipa_users),
        ):
            resp = self.client.get(
                reverse("election-detail", args=[election.id]),
                {"eligible_q": "ali"},
            )
            api_resp = self.client.get(
                reverse("api-election-detail-eligible-voters", args=[election.id]),
                {"q": "ali"},
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'data-election-detail-voters')
        self.assertContains(resp, 'data-election-eligible-voters-api-url="/api/v1/elections/')
        self.assertContains(resp, 'data-election-ineligible-voters-api-url="/api/v1/elections/')

        self.assertEqual(api_resp.status_code, 200)
        self.assertEqual([item["username"] for item in api_resp.json()["eligible_voters"]["items"]], ["alice"])

    def test_ineligible_voters_include_group_member_with_no_membership(self) -> None:
        now = timezone.make_aware(datetime.datetime(2026, 2, 1, 12, 0, 0))
        start_dt = timezone.make_aware(datetime.datetime(2026, 2, 10, 12, 0, 0))

        election = Election.objects.create(
            name="Ineligible no-membership electorate",
            description="",
            start_datetime=start_dt,
            end_datetime=start_dt + datetime.timedelta(days=7),
            number_of_seats=1,
            status=Election.Status.open,
            eligible_group_cn="election-electorate",
        )

        # Ensure there is at least one configured vote-bearing membership type.
        MembershipType.objects.create(
            code="voter",
            name="Voter",
            votes=1,
            category_id="individual",
            enabled=True,
        )

        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)
        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=admin),
            patch(
                "core.elections_eligibility._freeipa_group_recursive_member_usernames",
                return_value={"nomember"},
            ),
            patch("core.views_elections.detail.timezone.now", return_value=now),
        ):
            resp = self.client.get(
                reverse("api-election-detail-ineligible-voters", args=[election.id]),
                HTTP_ACCEPT="application/json",
            )

        payload = resp.json()["ineligible_voters"]
        self.assertEqual([item["username"] for item in payload["items"]], ["nomember"])
        self.assertEqual(payload["details_by_username"]["nomember"]["reason"], "no_membership")

    def test_ineligible_voters_include_freeipa_user_with_no_membership_when_no_group_cn(self) -> None:
        now = timezone.make_aware(datetime.datetime(2026, 2, 1, 12, 0, 0))
        start_dt = timezone.make_aware(datetime.datetime(2026, 2, 10, 12, 0, 0))

        election = Election.objects.create(
            name="Ineligible FreeIPA electorate",
            description="",
            start_datetime=start_dt,
            end_datetime=start_dt + datetime.timedelta(days=7),
            number_of_seats=1,
            status=Election.Status.open,
            eligible_group_cn="",
        )

        # Ensure there is at least one configured vote-bearing membership type.
        MembershipType.objects.create(
            code="voter",
            name="Voter",
            votes=1,
            category_id="individual",
            enabled=True,
        )

        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)
        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})

        freeipa_users = [FreeIPAUser("nomember", {"uid": ["nomember"], "memberof_group": []})]

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=admin),
            patch("core.elections_eligibility.snapshot_freeipa_users", return_value=freeipa_users),
            patch("core.views_elections.detail.timezone.now", return_value=now),
        ):
            resp = self.client.get(
                reverse("api-election-detail-ineligible-voters", args=[election.id]),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()["ineligible_voters"]
        self.assertEqual([item["username"] for item in payload["items"]], ["nomember"])
        self.assertEqual(payload["details_by_username"]["nomember"]["reason"], "no_membership")

    def test_ineligible_voters_include_expired_membership_reason_expired(self) -> None:
        now = timezone.make_aware(datetime.datetime(2026, 2, 1, 12, 0, 0))
        start_dt = timezone.make_aware(datetime.datetime(2026, 2, 10, 12, 0, 0))

        election = Election.objects.create(
            name="Ineligible expired membership electorate",
            description="",
            start_datetime=start_dt,
            end_datetime=start_dt + datetime.timedelta(days=7),
            number_of_seats=1,
            status=Election.Status.open,
        )

        mt = MembershipType.objects.create(
            code="voter",
            name="Voter",
            votes=1,
            category_id="individual",
            enabled=True,
        )
        Membership.objects.create(
            target_username="expireduser",
            membership_type=mt,
            created_at=now - datetime.timedelta(days=365),
            expires_at=start_dt - datetime.timedelta(days=1),
        )

        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)
        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})

        freeipa_users = [FreeIPAUser("expireduser", {"uid": ["expireduser"], "memberof_group": []})]

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=admin),
            patch("core.elections_eligibility.snapshot_freeipa_users", return_value=freeipa_users),
        ):
            resp = self.client.get(
                reverse("api-election-detail-ineligible-voters", args=[election.id]),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()["ineligible_voters"]
        self.assertEqual([item["username"] for item in payload["items"]], ["expireduser"])
        self.assertEqual(payload["details_by_username"]["expireduser"]["reason"], "expired")

    def test_exclusion_group_warning_renders_when_groups_exist(self) -> None:
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)

        now = timezone.now()
        election = Election.objects.create(
            name="Exclusion election",
            description="",
            start_datetime=now + datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=2),
            number_of_seats=1,
            status=Election.Status.open,
        )
        c1 = seed_row(Candidate,
            election=election,
            freeipa_username="alice",
            nominated_by="nominator",
            description="",
            url="",
        )
        c2 = seed_row(Candidate,
            election=election,
            freeipa_username="bob",
            nominated_by="nominator",
            description="",
            url="",
        )
        group = seed_row(ExclusionGroup,
            election=election,
            name="Employees of X",
            max_elected=1,
        )
        for member in (c1, c2):
            seed_row(ExclusionGroupCandidate, exclusion_group=group, candidate=member)

        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})

        with (
            patch_freeipa_users(admin),
            patch("core.elections_eligibility.snapshot_freeipa_users", return_value=[]),
        ):
            resp = self.client.get(reverse("election-detail", args=[election.id]))
            api_resp = self.client.get(reverse("api-election-detail-page", args=[election.id]))

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, reverse("api-election-detail-page", args=[election.id]))

        self.assertEqual(api_resp.status_code, 200)
        self.assertEqual(
            api_resp.json()["election"]["exclusion_groups"],
            [
                {
                    "name": "Employees of X",
                    "max_elected": 1,
                    "candidates": [
                        {"username": "alice", "full_name": "alice"},
                        {"username": "bob", "full_name": "bob"},
                    ],
                }
            ],
        )


@override_settings(ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS=1)
class ElectionDetailConcludeElectionTests(TestCase):
    def test_conclude_button_visible_only_to_managers(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Conclude election",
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

        login_as_freeipa(self.client, "viewer")
        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})

        with patch_freeipa_users(viewer):
            resp = self.client.get(reverse("election-detail", args=[election.id]))
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, "Conclude Election")
        self.assertNotContains(resp, reverse("api-election-conclude", args=[election.id]))

        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)
        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})

        with (
            patch_freeipa_users(admin),
            patch("core.elections_eligibility.snapshot_freeipa_users", return_value=[]),
        ):
            resp = self.client.get(reverse("election-detail", args=[election.id]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, reverse("api-election-conclude", args=[election.id]))
        self.assertNotContains(resp, "Election ID")

    def test_conclude_api_closes_and_tallies_by_default(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Conclude election - tally",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            quorum=0,
            status=Election.Status.open,
        )
        c1 = seed_row(Candidate,
            election=election,
            freeipa_username="alice",
            nominated_by="nominator",
        )
        ballot_hash = Ballot.compute_hash(
            election_id=election.id,
            credential_public_id="cred-x",
            ranking=[c1.id],
            weight=1,
            nonce="0" * 32,
        )
        genesis_hash = election_genesis_chain_hash(election.id)
        chain_hash = compute_chain_hash(previous_chain_hash=genesis_hash, ballot_hash=ballot_hash)
        Ballot.objects.create(
            election=election,
            credential_public_id="cred-x",
            ranking=[c1.id],
            weight=1,
            ballot_hash=ballot_hash,
            previous_chain_hash=genesis_hash,
            chain_hash=chain_hash,
        )

        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)
        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=admin):
            resp = self.client.post(
                reverse("api-election-conclude", args=[election.id]),
                data={"confirm": election.name},
                content_type="application/json",
            )
        self.assertEqual(resp.status_code, 200)

        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.tallied)
        self.assertTrue(election.tally_result)

    def test_conclude_api_reports_close_failure(self) -> None:
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)
        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})
        now = timezone.now()

        error_election = Election.objects.create(
            name="Conclude election error message",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=admin),
            patch(
                "core.views_elections.lifecycle.close_tally.close_election",
                side_effect=ElectionError("close exploded"),
            ),
        ):
            error_response = self.client.post(
                reverse("api-election-conclude", args=[error_election.id]),
                data={"skip_tally": True, "confirm": error_election.name},
                content_type="application/json",
            )

        self.assertEqual(error_response.status_code, 400)
        self.assertEqual(error_response.json(), {"ok": False, "error": "close exploded"})

    def test_conclude_api_denied_without_permission(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Conclude election - denied",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )

        login_as_freeipa(self.client, "viewer")
        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
            resp = self.client.post(reverse("api-election-conclude", args=[election.id]), data={}, content_type="application/json")
        self.assertEqual(resp.status_code, 403)


@override_settings(ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS=1)
class ElectionDetailExtendElectionTests(TestCase):
    def test_extend_button_visible_only_to_managers_and_above_conclude(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Extend election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            quorum=50,
            status=Election.Status.open,
        )
        seed_row(Candidate,election=election, freeipa_username="alice", nominated_by="nominator")

        login_as_freeipa(self.client, "viewer")
        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
            resp = self.client.get(reverse("election-detail", args=[election.id]))
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, reverse("api-election-extend-end", args=[election.id]))
        self.assertNotContains(resp, reverse("api-election-conclude", args=[election.id]))

        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)
        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})
        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=admin),
            patch("core.elections_eligibility.snapshot_freeipa_users", return_value=[]),
        ):
            resp = self.client.get(reverse("election-detail", args=[election.id]))
        self.assertEqual(resp.status_code, 200)
        # The Vue picks the actions (extend above conclude) from the API's status; the shell only gives URLs.
        self.assertContains(resp, reverse("api-election-extend-end", args=[election.id]))
        self.assertContains(resp, reverse("api-election-conclude", args=[election.id]))
        self.assertNotContains(resp, "Election ID")


class ElectionDetailTallyElectionTests(TestCase):
    # Which action shows for which status is the Vue's job (electionActionCard.test.ts); the shell
    # only hands the action URLs to election managers.
    def test_tally_url_given_only_to_managers(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Closed untallied election",
            description="",
            start_datetime=now - datetime.timedelta(days=3),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.closed,
        )

        login_as_freeipa(self.client, "viewer")
        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
            response = self.client.get(reverse("election-detail", args=[election.id]))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, reverse("api-election-tally", args=[election.id]))

        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)
        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=admin):
            response = self.client.get(reverse("election-detail", args=[election.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse("api-election-tally", args=[election.id]))

    def test_tally_url_given_to_election_committee_group_member(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Closed election for committee",
            description="",
            start_datetime=now - datetime.timedelta(days=3),
            end_datetime=now - datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.closed,
        )

        login_as_freeipa(self.client, "committee")
        grant_permission(
            settings.FREEIPA_ELECTION_COMMITTEE_GROUP,
            ASTRA_ADD_ELECTION,
            principal_type=FreeIPAPermissionGrant.PrincipalType.group,
        )
        committee_user = FreeIPAUser(
            "committee",
            {
                "uid": ["committee"],
                "memberof_group": [settings.FREEIPA_ELECTION_COMMITTEE_GROUP],
            },
        )

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=committee_user):
            response = self.client.get(reverse("election-detail", args=[election.id]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse("api-election-tally", args=[election.id]))

    def test_extend_api_requires_new_end_after_current_and_logs_the_extension(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Extend election - post",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            quorum=50,
            status=Election.Status.open,
        )
        seed_row(Candidate,election=election, freeipa_username="alice", nominated_by="nominator")

        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)
        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})

        same_end = election.end_datetime
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=admin):
            resp = self.client.post(
                reverse("api-election-extend-end", args=[election.id]),
                {"end_datetime": timezone.localtime(same_end).strftime("%Y-%m-%dT%H:%M"), "confirm": election.name},
                content_type="application/json",
            )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json(), {"ok": False, "error": "End datetime must be later than the current end."})
        election.refresh_from_db()
        self.assertEqual(
            timezone.localtime(election.end_datetime).strftime("%Y-%m-%dT%H:%M"),
            timezone.localtime(same_end).strftime("%Y-%m-%dT%H:%M"),
        )
        self.assertFalse(
            AuditLogEntry.objects.filter(election=election, event_type="election_end_extended").exists()
        )

        new_end = now + datetime.timedelta(days=2)
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=admin):
            resp = self.client.post(
                reverse("api-election-extend-end", args=[election.id]),
                {"end_datetime": timezone.localtime(new_end).strftime("%Y-%m-%dT%H:%M"), "confirm": election.name},
                content_type="application/json",
            )
        self.assertEqual(resp.status_code, 200)

        election.refresh_from_db()
        self.assertEqual(
            timezone.localtime(election.end_datetime).strftime("%Y-%m-%dT%H:%M"),
            timezone.localtime(new_end).strftime("%Y-%m-%dT%H:%M"),
        )

        entries = list(AuditLogEntry.objects.filter(election=election, event_type="election_end_extended"))
        self.assertEqual(len(entries), 1)
        payload = entries[0].payload if isinstance(entries[0].payload, dict) else {}
        self.assertEqual(set(payload) - {"actor"}, {"previous_end_datetime", "new_end_datetime"})

