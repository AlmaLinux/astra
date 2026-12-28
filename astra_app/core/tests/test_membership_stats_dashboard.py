import datetime
from unittest.mock import patch

from django.conf import settings
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.freeipa.user import FreeIPAUser
from core.models import (
    FreeIPAPermissionGrant,
    Membership,
    MembershipLog,
    MembershipRequest,
    MembershipType,
    MembershipTypeCategory,
    Organization,
)
from core.permissions import ASTRA_VIEW_MEMBERSHIP
from core.tests.utils_test_data import (
    ensure_membership_type,
    grant_permission,
    login_as_freeipa,
    patch_freeipa_users,
)


def _epoch_ms(value: datetime.datetime) -> int:
    return int(value.astimezone(datetime.UTC).timestamp() * 1000)


def _period_start_ms_from_iso_date(label: str) -> int:
    year, month, day = [int(part) for part in label.split("-")]
    local_tz = timezone.get_current_timezone()
    return _epoch_ms(datetime.datetime(year, month, day, tzinfo=local_tz))


def _period_start_ms_from_iso_month(label: str) -> int:
    year, month = [int(part) for part in label.split("-")]
    local_tz = timezone.get_current_timezone()
    return _epoch_ms(datetime.datetime(year, month, 1, tzinfo=local_tz))


class MembershipStatsDashboardTests(TestCase):
    def _grant_membership_stats_permission(self) -> None:
        grant_permission(
            settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
            ASTRA_VIEW_MEMBERSHIP,
            principal_type=FreeIPAPermissionGrant.PrincipalType.group,
        )

    def _reviewer_user(self) -> FreeIPAUser:
        return FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "displayname": ["Reviewer User"],
                "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
            },
        )

    def _retention_detail_row(self, payload: dict[str, object], cohort_month: str) -> dict[str, object]:
        for row in payload["charts"]["retention_cohorts_12m"]:
            if row["cohort_month"] == cohort_month:
                return row
        self.fail(f"Missing retention cohort row for {cohort_month}")

    def _create_membership_type_for_requests(self) -> None:
        MembershipTypeCategory.objects.update_or_create(
            name="individual",
            defaults={
                "is_individual": True,
                "is_organization": False,
                "sort_order": 0,
            },
        )
        ensure_membership_type("individual")

    def _create_decided_membership_request(
        self,
        *,
        username: str,
        requested_at: datetime.datetime,
        decided_at: datetime.datetime,
        status: str = MembershipRequest.Status.approved,
    ) -> None:
        request = MembershipRequest.objects.create(
            requested_username=username,
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )
        MembershipRequest.objects.filter(pk=request.pk).update(
            requested_at=requested_at,
            decided_at=decided_at,
            status=status,
        )

    def _create_membership_log(
        self,
        *,
        username: str,
        action: str,
        created_at: datetime.datetime,
        expires_at: datetime.datetime | None,
    ) -> None:
        log = MembershipLog.objects.create(
            actor_username="committee",
            target_username=username,
            membership_type_id="individual",
            action=action,
            expires_at=expires_at,
        )
        MembershipLog.objects.filter(pk=log.pk).update(created_at=created_at, expires_at=expires_at)

    def test_membership_sponsors_page_uses_bulk_freeipa_lookup_for_multiple_representatives(self) -> None:
        MembershipTypeCategory.objects.update_or_create(
            name="sponsorship",
            defaults={
                "is_individual": False,
                "is_organization": True,
                "sort_order": 0,
            },
        )
        MembershipType.objects.update_or_create(
            code="sponsor-standard",
            defaults={
                "name": "Sponsor Standard",
                "group_cn": "sponsor-standard",
                "category_id": "sponsorship",
                "enabled": True,
            },
        )

        first_org = Organization.objects.create(name="First Sponsor", representative="repone")
        second_org = Organization.objects.create(name="Second Sponsor", representative="reptwo")

        Membership.objects.create(
            target_organization=first_org,
            membership_type_id="sponsor-standard",
            expires_at=timezone.now() + datetime.timedelta(days=7),
        )
        Membership.objects.create(
            target_organization=second_org,
            membership_type_id="sponsor-standard",
            expires_at=timezone.now() + datetime.timedelta(days=14),
        )

        self._grant_membership_stats_permission()

        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "displayname": ["Reviewer User"],
                "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
            },
        )

        rep_one = FreeIPAUser(
            "repone",
            {
                "uid": ["repone"],
                "displayname": ["Representative One"],
                "memberof_group": [],
            },
        )
        rep_two = FreeIPAUser(
            "reptwo",
            {
                "uid": ["reptwo"],
                "displayname": ["Representative Two"],
                "memberof_group": [],
            },
        )

        def _get_user(username: str) -> FreeIPAUser | None:
            if username == "reviewer":
                return reviewer
            raise AssertionError(f"Unexpected per-user FreeIPA lookup for representative username={username}")

        query = {"page": "1", "page_size": "25"}

        with patch(
            "core.freeipa.user.FreeIPAUser.get_many",
            return_value={"repone": rep_one, "reptwo": rep_two},
        ) as mocked_lookup:
            with patch("core.freeipa.user.FreeIPAUser.get", side_effect=_get_user):
                resp = self.client.get(reverse("api-membership-sponsors"), data=query, HTTP_ACCEPT="application/json")

        self.assertEqual(resp.status_code, 200)
        mocked_lookup.assert_called_once()
        payload = resp.json()
        full_names = [row["representative"]["full_name"] for row in payload["data"]]
        self.assertIn("Representative One", full_names)
        self.assertIn("Representative Two", full_names)

    def test_membership_stats_data_requires_permission(self) -> None:
        login_as_freeipa(self.client, "viewer")

        viewer = FreeIPAUser(
            "viewer",
            {
                "uid": ["viewer"],
                "displayname": ["Viewer User"],
                "memberof_group": [],
            },
        )

        with patch_freeipa_users(viewer):
            resp = self.client.get(reverse("api-stats-membership-summary-detail"))

        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.json(), {"ok": False, "error": "Permission denied."})

    def test_membership_stats_page_forwards_days_query_to_json_data_url(self) -> None:
        self._grant_membership_stats_permission()

        login_as_freeipa(self.client, "reviewer")
        reviewer = self._reviewer_user()

        with patch_freeipa_users(reviewer):
            resp = self.client.get(reverse("membership-stats"), {"days": "90"})

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'data-membership-stats-current-days="90"')

    def test_membership_stats_page_invalid_days_defaults_to_365_in_data_url(self) -> None:
        self._grant_membership_stats_permission()

        login_as_freeipa(self.client, "reviewer")
        reviewer = self._reviewer_user()

        with patch_freeipa_users(reviewer):
            resp = self.client.get(reverse("membership-stats"), {"days": "bogus"})

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'data-membership-stats-current-days="365"')

    def test_membership_stats_data_days_all_includes_all_time_trends(self) -> None:
        cache.clear()
        self._grant_membership_stats_permission()
        self._create_membership_type_for_requests()

        now = timezone.now()
        self._create_decided_membership_request(
            username="recent",
            requested_at=now - datetime.timedelta(days=10),
            decided_at=now - datetime.timedelta(days=9),
        )
        self._create_decided_membership_request(
            username="historical",
            requested_at=now - datetime.timedelta(days=500),
            decided_at=now - datetime.timedelta(days=499),
        )

        login_as_freeipa(self.client, "reviewer")
        reviewer = self._reviewer_user()

        with patch_freeipa_users(reviewer):
            with patch("core.freeipa.user.FreeIPAUser.all", return_value=[]):
                resp_365 = self.client.get(reverse("api-stats-membership-trends-charts-detail"), {"days": "365"})

        self.assertEqual(resp_365.status_code, 200)

        cache.clear()

        with patch_freeipa_users(reviewer):
            with patch("core.freeipa.user.FreeIPAUser.all", return_value=[]):
                resp_all = self.client.get(reverse("api-stats-membership-trends-charts-detail"), {"days": "all"})

        self.assertEqual(resp_all.status_code, 200)

        requests_365 = int(sum(row["count"] for row in resp_365.json()["charts"]["requests_trend"]))
        requests_all = int(sum(row["count"] for row in resp_all.json()["charts"]["requests_trend"]))
        decisions_365 = int(sum(row["count"] for row in resp_365.json()["charts"]["decisions_trend"]))
        decisions_all = int(sum(row["count"] for row in resp_all.json()["charts"]["decisions_trend"]))

        self.assertEqual(requests_365, 1)
        self.assertEqual(requests_all, 2)
        self.assertEqual(decisions_365, 1)
        self.assertEqual(decisions_all, 2)

    def test_membership_stats_bucketed_charts_do_not_depend_on_viewer_timezone(self) -> None:
        self._grant_membership_stats_permission()
        self._create_membership_type_for_requests()

        # 22:00 UTC is already the next day in Auckland, so a per-viewer zone would shift the bucket.
        frozen_now = datetime.datetime(2026, 3, 10, 12, 0, 0, tzinfo=datetime.UTC)
        event_at = datetime.datetime(2026, 3, 5, 22, 0, 0, tzinfo=datetime.UTC)
        self._create_decided_membership_request(username="tz", requested_at=event_at, decided_at=event_at)
        self._create_membership_log(
            username="tz",
            action=MembershipLog.Action.approved,
            created_at=event_at,
            expires_at=event_at + datetime.timedelta(days=200),
        )

        login_as_freeipa(self.client, "reviewer")

        def fetch(route: str, tz_name: str) -> dict[str, object]:
            cache.clear()
            reviewer = FreeIPAUser(
                "reviewer",
                {
                    "uid": ["reviewer"],
                    "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
                    "fasTimezone": [tz_name],
                },
            )
            with patch("django.utils.timezone.now", return_value=frozen_now):
                with patch_freeipa_users(reviewer):
                    with patch("core.freeipa.user.FreeIPAUser.all", return_value=[]):
                        resp = self.client.get(reverse(route), {"days": "30"})
            self.assertEqual(resp.status_code, 200)
            return resp.json()

        for route in (
            "api-stats-membership-trends-charts-detail",
            "api-stats-membership-active-memberships-chart-detail",
        ):
            with self.subTest(route=route):
                auckland = fetch(route, "Pacific/Auckland")
                utc = fetch(route, "UTC")
                auckland.pop("generated_at", None)
                utc.pop("generated_at", None)
                self.assertEqual(auckland, utc)

    def test_membership_stats_data_cache_key_differs_by_days_preset(self) -> None:
        cache.clear()
        self._grant_membership_stats_permission()

        login_as_freeipa(self.client, "reviewer")
        reviewer = self._reviewer_user()
        seen_keys: list[str] = []

        def _cache_get_or_set(key: str, compute_payload, timeout: int) -> dict[str, object]:
            seen_keys.append(key)
            return compute_payload()

        with patch("core.views_membership.stats.cache.get_or_set", side_effect=_cache_get_or_set):
            with patch_freeipa_users(reviewer):
                with patch("core.freeipa.user.FreeIPAUser.all", return_value=[]):
                    resp_30 = self.client.get(reverse("api-stats-membership-trends-charts-detail"), {"days": "30"})
                    resp_365 = self.client.get(reverse("api-stats-membership-trends-charts-detail"), {"days": "365"})

        self.assertEqual(resp_30.status_code, 200)
        self.assertEqual(resp_365.status_code, 200)
        self.assertEqual(len(seen_keys), 2)
        self.assertNotEqual(seen_keys[0], seen_keys[1])

    def test_membership_stats_data_exposes_approval_time_metrics_in_whole_hours(self) -> None:
        cache.clear()
        self._grant_membership_stats_permission()
        self._create_membership_type_for_requests()

        now = timezone.now()
        self._create_decided_membership_request(
            username="hours-a",
            requested_at=now - datetime.timedelta(days=3),
            decided_at=now - datetime.timedelta(days=1),
        )
        self._create_decided_membership_request(
            username="hours-b",
            requested_at=now - datetime.timedelta(days=5),
            decided_at=now - datetime.timedelta(days=3),
        )
        # Imported history can carry a decision dated before its request; it is not a duration.
        self._create_decided_membership_request(
            username="backwards",
            requested_at=now - datetime.timedelta(days=1),
            decided_at=now - datetime.timedelta(days=9),
        )

        login_as_freeipa(self.client, "reviewer")
        reviewer = self._reviewer_user()
        with patch_freeipa_users(reviewer):
            with patch("core.freeipa.user.FreeIPAUser.all", return_value=[]):
                resp = self.client.get(reverse("api-stats-membership-summary-detail"), {"days": "all"})

        self.assertEqual(resp.status_code, 200)
        approval_metrics = resp.json()["summary"].get("approval_time")
        self.assertEqual(approval_metrics["sample_size"], 2)
        self.assertEqual(approval_metrics["mean_hours"], 48)
        self.assertEqual(approval_metrics["median_hours"], 48)
        self.assertEqual(approval_metrics["p90_hours"], 48)

    def test_membership_stats_approval_metrics_window_uses_decided_at(self) -> None:
        cache.clear()
        self._grant_membership_stats_permission()
        self._create_membership_type_for_requests()

        now = timezone.now()
        # Requested outside the 30-day window, but decided inside it.
        self._create_decided_membership_request(
            username="inside-by-decision",
            requested_at=now - datetime.timedelta(days=120),
            decided_at=now - datetime.timedelta(days=20),
        )
        # Decided outside the 30-day window.
        self._create_decided_membership_request(
            username="outside-window",
            requested_at=now - datetime.timedelta(days=60),
            decided_at=now - datetime.timedelta(days=40),
        )

        login_as_freeipa(self.client, "reviewer")
        reviewer = self._reviewer_user()
        with patch_freeipa_users(reviewer):
            with patch("core.freeipa.user.FreeIPAUser.all", return_value=[]):
                resp = self.client.get(reverse("api-stats-membership-summary-detail"), {"days": "30"})

        self.assertEqual(resp.status_code, 200)
        approval_metrics = resp.json()["summary"].get("approval_time")
        self.assertEqual(approval_metrics["sample_size"], 1)
        self.assertEqual(approval_metrics["mean_hours"], 2400)

    @override_settings(MEMBERSHIP_STATS_APPROVAL_OUTLIER_DAYS=30)
    def test_membership_stats_approval_metrics_outlier_cutoff_is_configurable(self) -> None:
        cache.clear()
        self._grant_membership_stats_permission()
        self._create_membership_type_for_requests()

        now = timezone.now()
        self._create_decided_membership_request(
            username="short",
            requested_at=now - datetime.timedelta(days=12),
            decided_at=now - datetime.timedelta(days=10),
        )
        self._create_decided_membership_request(
            username="long",
            requested_at=now - datetime.timedelta(days=45),
            decided_at=now - datetime.timedelta(days=2),
        )

        login_as_freeipa(self.client, "reviewer")
        reviewer = self._reviewer_user()
        with patch_freeipa_users(reviewer):
            with patch("core.freeipa.user.FreeIPAUser.all", return_value=[]):
                resp = self.client.get(reverse("api-stats-membership-summary-detail"), {"days": "all"})

        self.assertEqual(resp.status_code, 200)
        approval_metrics = resp.json()["summary"].get("approval_time")
        self.assertEqual(approval_metrics["sample_size"], 1)
        self.assertEqual(approval_metrics["mean_hours"], 48)

    def test_membership_stats_retention_classifies_expired_without_renewal_as_lapsed(self) -> None:
        cache.clear()
        self._grant_membership_stats_permission()
        self._create_membership_type_for_requests()

        now = timezone.now()
        first_approved_at = now - datetime.timedelta(days=500)
        first_expires_at = first_approved_at + datetime.timedelta(days=90)

        self._create_membership_log(
            username="expired-no-renewal-user",
            action=MembershipLog.Action.approved,
            created_at=first_approved_at,
            expires_at=first_expires_at,
        )

        login_as_freeipa(self.client, "reviewer")
        reviewer = self._reviewer_user()
        with patch_freeipa_users(reviewer):
            with patch("core.freeipa.user.FreeIPAUser.all", return_value=[]):
                resp = self.client.get(reverse("api-stats-membership-retention-chart-detail"))

        self.assertEqual(resp.status_code, 200)
        cohort_label = first_approved_at.astimezone(datetime.UTC).strftime("%Y-%m")
        row = self._retention_detail_row(resp.json(), cohort_label)
        self.assertEqual(row["retained"], 0)
        self.assertEqual(row["lapsed_then_renewed"], 0)
        self.assertEqual(row["lapsed_not_renewed"], 1)

    def test_membership_stats_retention_classifies_terminated_without_renewal_as_lapsed(self) -> None:
        cache.clear()
        self._grant_membership_stats_permission()
        self._create_membership_type_for_requests()

        now = timezone.now()
        first_approved_at = now - datetime.timedelta(days=500)
        first_expires_at = first_approved_at + datetime.timedelta(days=365)
        terminated_at = first_approved_at + datetime.timedelta(days=30)

        self._create_membership_log(
            username="terminated-no-renewal-user",
            action=MembershipLog.Action.approved,
            created_at=first_approved_at,
            expires_at=first_expires_at,
        )
        self._create_membership_log(
            username="terminated-no-renewal-user",
            action=MembershipLog.Action.terminated,
            created_at=terminated_at,
            expires_at=None,
        )

        login_as_freeipa(self.client, "reviewer")
        reviewer = self._reviewer_user()
        with patch_freeipa_users(reviewer):
            with patch("core.freeipa.user.FreeIPAUser.all", return_value=[]):
                resp = self.client.get(reverse("api-stats-membership-retention-chart-detail"))

        self.assertEqual(resp.status_code, 200)
        cohort_label = first_approved_at.astimezone(datetime.UTC).strftime("%Y-%m")
        row = self._retention_detail_row(resp.json(), cohort_label)
        self.assertEqual(row["retained"], 0)
        self.assertEqual(row["lapsed_then_renewed"], 0)
        self.assertEqual(row["lapsed_not_renewed"], 1)

    def test_membership_stats_retention_approval_on_expiry_boundary_is_retained(self) -> None:
        cache.clear()
        self._grant_membership_stats_permission()
        self._create_membership_type_for_requests()

        now = timezone.now()
        first_approved_at = now - datetime.timedelta(days=500)
        first_expires_at = first_approved_at + datetime.timedelta(days=90)

        self._create_membership_log(
            username="expiry-boundary-retained-user",
            action=MembershipLog.Action.approved,
            created_at=first_approved_at,
            expires_at=first_expires_at,
        )
        self._create_membership_log(
            username="expiry-boundary-retained-user",
            action=MembershipLog.Action.approved,
            created_at=first_expires_at,
            expires_at=first_expires_at + datetime.timedelta(days=90),
        )

        login_as_freeipa(self.client, "reviewer")
        reviewer = self._reviewer_user()
        with patch_freeipa_users(reviewer):
            with patch("core.freeipa.user.FreeIPAUser.all", return_value=[]):
                resp = self.client.get(reverse("api-stats-membership-retention-chart-detail"))

        self.assertEqual(resp.status_code, 200)
        cohort_label = first_approved_at.astimezone(datetime.UTC).strftime("%Y-%m")
        row = self._retention_detail_row(resp.json(), cohort_label)
        self.assertEqual(row["retained"], 1)
        self.assertEqual(row["lapsed_then_renewed"], 0)
        self.assertEqual(row["lapsed_not_renewed"], 0)

    def test_membership_stats_retention_approval_after_expiry_is_lapsed_then_renewed(self) -> None:
        cache.clear()
        self._grant_membership_stats_permission()
        self._create_membership_type_for_requests()

        now = timezone.now()
        first_approved_at = now - datetime.timedelta(days=500)
        first_expires_at = first_approved_at + datetime.timedelta(days=90)
        renewed_at = first_expires_at + datetime.timedelta(days=1)

        self._create_membership_log(
            username="expiry-plus-one-user",
            action=MembershipLog.Action.approved,
            created_at=first_approved_at,
            expires_at=first_expires_at,
        )
        self._create_membership_log(
            username="expiry-plus-one-user",
            action=MembershipLog.Action.approved,
            created_at=renewed_at,
            expires_at=renewed_at + datetime.timedelta(days=90),
        )

        login_as_freeipa(self.client, "reviewer")
        reviewer = self._reviewer_user()
        with patch_freeipa_users(reviewer):
            with patch("core.freeipa.user.FreeIPAUser.all", return_value=[]):
                resp = self.client.get(reverse("api-stats-membership-retention-chart-detail"))

        self.assertEqual(resp.status_code, 200)
        cohort_label = first_approved_at.astimezone(datetime.UTC).strftime("%Y-%m")
        row = self._retention_detail_row(resp.json(), cohort_label)
        self.assertEqual(row["retained"], 0)
        self.assertEqual(row["lapsed_then_renewed"], 1)
        self.assertEqual(row["lapsed_not_renewed"], 0)

    def test_membership_stats_retention_empty_window_has_no_data(self) -> None:
        cache.clear()
        self._grant_membership_stats_permission()
        self._create_membership_type_for_requests()

        login_as_freeipa(self.client, "reviewer")
        reviewer = self._reviewer_user()
        with patch_freeipa_users(reviewer):
            with patch("core.freeipa.user.FreeIPAUser.all", return_value=[]):
                summary_resp = self.client.get(reverse("api-stats-membership-summary-detail"))
                charts_resp = self.client.get(reverse("api-stats-membership-retention-chart-detail"))

        self.assertEqual(summary_resp.status_code, 200)
        summary = summary_resp.json()["summary"]["retention_cohort_12m"]
        self.assertEqual(summary["cohorts"], 0)
        self.assertEqual(summary["users"], 0)

        self.assertEqual(charts_resp.status_code, 200)
        self.assertEqual(charts_resp.json()["charts"]["retention_cohorts_12m"], [])

    @override_settings(MEMBERSHIP_STATS_RETENTION_COHORTS_LIMIT=12)
    def test_membership_stats_retention_respects_configured_12_cohort_limit(self) -> None:
        cache.clear()
        self._grant_membership_stats_permission()
        self._create_membership_type_for_requests()

        base = timezone.now().astimezone(datetime.UTC).replace(day=1, hour=12, minute=0, second=0, microsecond=0)
        for idx in range(13):
            approved_at = base - datetime.timedelta(days=(idx + 13) * 31)
            self._create_membership_log(
                username=f"cohort-user-{idx}",
                action=MembershipLog.Action.approved,
                created_at=approved_at,
                expires_at=approved_at + datetime.timedelta(days=60),
            )

        login_as_freeipa(self.client, "reviewer")
        reviewer = self._reviewer_user()
        with patch_freeipa_users(reviewer):
            with patch("core.freeipa.user.FreeIPAUser.all", return_value=[]):
                resp = self.client.get(reverse("api-stats-membership-retention-chart-detail"))

        self.assertEqual(resp.status_code, 200)
        cohorts = resp.json()["charts"]["retention_cohorts_12m"]
        self.assertEqual(len(cohorts), 12)

    @override_settings(MEMBERSHIP_STATS_RETENTION_COHORTS_LIMIT=24)
    def test_membership_stats_retention_honors_configured_cohort_limit_above_12(self) -> None:
        cache.clear()
        self._grant_membership_stats_permission()
        self._create_membership_type_for_requests()

        base = timezone.now().astimezone(datetime.UTC).replace(day=1, hour=12, minute=0, second=0, microsecond=0)
        for idx in range(13):
            approved_at = base - datetime.timedelta(days=(idx + 13) * 31)
            self._create_membership_log(
                username=f"wide-cohort-user-{idx}",
                action=MembershipLog.Action.approved,
                created_at=approved_at,
                expires_at=approved_at + datetime.timedelta(days=60),
            )

        login_as_freeipa(self.client, "reviewer")
        reviewer = self._reviewer_user()
        with patch_freeipa_users(reviewer):
            with patch("core.freeipa.user.FreeIPAUser.all", return_value=[]):
                resp = self.client.get(reverse("api-stats-membership-retention-chart-detail"))

        self.assertEqual(resp.status_code, 200)
        cohorts = resp.json()["charts"]["retention_cohorts_12m"]
        self.assertEqual(len(cohorts), 13)

    @override_settings(MEMBERSHIP_EXPIRING_SOON_DAYS=30)
    def test_summary_expiring_soon_follows_the_configured_window(self) -> None:
        cache.clear()
        MembershipTypeCategory.objects.update_or_create(
            name="individual",
            defaults={"is_individual": True, "is_organization": False, "sort_order": 0},
        )
        ensure_membership_type("individual")
        now = timezone.now()
        Membership.objects.create(
            target_username="soon", membership_type_id="individual", expires_at=now + datetime.timedelta(days=20)
        )
        Membership.objects.create(
            target_username="later", membership_type_id="individual", expires_at=now + datetime.timedelta(days=60)
        )

        self._grant_membership_stats_permission()
        login_as_freeipa(self.client, "reviewer")
        with patch_freeipa_users(self._reviewer_user()):
            with patch("core.freeipa.user.FreeIPAUser.all", return_value=[]):
                response = self.client.get(reverse("api-stats-membership-summary-detail"))

        self.assertEqual(response.status_code, 200)
        summary = response.json()["summary"]
        self.assertEqual(summary["expiring_soon"], 1)
        self.assertEqual(summary["expiring_soon_days"], 30)

    def test_membership_stats_data_ignores_profile_privacy_for_aggregated_counts(self) -> None:
        cache.clear()

        MembershipTypeCategory.objects.update_or_create(
            name="individual",
            defaults={
                "is_individual": True,
                "is_organization": False,
                "sort_order": 0,
            },
        )
        ensure_membership_type("individual")
        Membership.objects.update_or_create(
            target_username="alice",
            membership_type_id="individual",
            defaults={"expires_at": timezone.now() + datetime.timedelta(days=30)},
        )

        self._grant_membership_stats_permission()
        login_as_freeipa(self.client, "reviewer")
        reviewer = self._reviewer_user()
        country_attr = str(settings.SELF_SERVICE_ADDRESS_COUNTRY_ATTR).strip()
        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                country_attr: ["US"],
                "fasIsPrivate": ["TRUE"],
                "memberof_group": [],
            },
            respect_privacy=False,
        )

        def _all_users(*, respect_privacy: bool = True) -> list[FreeIPAUser]:
            self.assertFalse(respect_privacy)
            return [alice]

        with patch_freeipa_users(reviewer):
            with patch("core.freeipa.user.FreeIPAUser.all", side_effect=_all_users):
                summary_resp = self.client.get(reverse("api-stats-membership-summary-detail"))
                composition_resp = self.client.get(reverse("api-stats-membership-composition-charts-detail"))

        self.assertEqual(summary_resp.status_code, 200)
        self.assertEqual(summary_resp.json()["summary"]["total_freeipa_users"], 1)
        self.assertEqual(summary_resp.json()["summary"]["active_individual_memberships"], 1)
        self.assertEqual(composition_resp.status_code, 200)
        active_members = composition_resp.json()["charts"]["nationality_active_members"]
        self.assertEqual({row["country_code"]: row["count"] for row in active_members}, {"US": 1})

    def test_membership_stats_expirations_chart_excludes_expiry_exactly_at_now(self) -> None:
        frozen_now = datetime.datetime(2026, 1, 1, 12, 0, 0, tzinfo=datetime.UTC)

        MembershipTypeCategory.objects.update_or_create(
            name="individual",
            defaults={
                "is_individual": True,
                "is_organization": False,
                "sort_order": 0,
            },
        )

        ensure_membership_type("individual")

        Membership.objects.create(
            target_username="boundary-now",
            membership_type_id="individual",
            expires_at=frozen_now,
        )
        Membership.objects.create(
            target_username="future",
            membership_type_id="individual",
            expires_at=frozen_now + datetime.timedelta(days=1),
        )

        self._grant_membership_stats_permission()

        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "displayname": ["Reviewer User"],
                "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
            },
        )

        with patch("django.utils.timezone.now", return_value=frozen_now):
            with patch_freeipa_users(reviewer):
                with patch("core.freeipa.user.FreeIPAUser.all", return_value=[]):
                    resp = self.client.get(reverse("api-stats-membership-trends-charts-detail"))

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        expirations_counts = [row["count"] for row in payload["charts"]["expirations_upcoming"]]
        self.assertEqual(sum(expirations_counts), 1)

    def test_membership_stats_data_includes_nationality_distributions(self) -> None:
        cache.clear()

        MembershipTypeCategory.objects.update_or_create(
            name="individual",
            defaults={
                "is_individual": True,
                "is_organization": False,
                "sort_order": 0,
            },
        )

        ensure_membership_type("individual")

        Membership.objects.update_or_create(
            target_username="alice",
            membership_type_id="individual",
            defaults={"expires_at": timezone.now() + datetime.timedelta(days=30)},
        )
        self._grant_membership_stats_permission()

        login_as_freeipa(self.client, "reviewer")

        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "displayname": ["Reviewer User"],
                "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
            },
        )

        country_attr = str(settings.SELF_SERVICE_ADDRESS_COUNTRY_ATTR).strip()
        alice = FreeIPAUser("alice", {"uid": ["alice"], country_attr: ["US"], "memberof_group": []})
        bob = FreeIPAUser("bob", {"uid": ["bob"], country_attr: ["CA"], "memberof_group": []})
        carol = FreeIPAUser(
            "carol",
            {
                "uid": ["carol"],
                country_attr: ["MX"],
                "nsaccountlock": [True],
                "memberof_group": [],
            },
        )

        with patch_freeipa_users(reviewer, alice, bob, carol):
            with patch("core.freeipa.user.FreeIPAUser.all", return_value=[alice, bob, carol]):
                summary_resp = self.client.get(reverse("api-stats-membership-summary-detail"))
                composition_resp = self.client.get(reverse("api-stats-membership-composition-charts-detail"))

        self.assertEqual(summary_resp.status_code, 200)
        self.assertEqual(summary_resp.json()["summary"]["total_freeipa_users"], 3)

        self.assertEqual(composition_resp.status_code, 200)
        charts = composition_resp.json()["charts"]

        self.assertEqual(
            {row["country_code"]: row["count"] for row in charts["nationality_all_users"]},
            {"US": 1, "CA": 1},
        )
        self.assertEqual(
            {row["country_code"]: row["count"] for row in charts["nationality_active_members"]},
            {"US": 1},
        )

    def test_membership_stats_data_deduplicates_mirror_plus_other_memberships_per_target(self) -> None:
        cache.clear()
        Membership.objects.all().delete()

        MembershipTypeCategory.objects.update_or_create(
            name="individual",
            defaults={
                "is_individual": True,
                "is_organization": False,
                "sort_order": 0,
            },
        )
        MembershipTypeCategory.objects.update_or_create(
            name="mirror",
            defaults={
                "is_individual": True,
                "is_organization": True,
                "sort_order": 1,
            },
        )
        MembershipTypeCategory.objects.update_or_create(
            name="sponsorship",
            defaults={
                "is_individual": False,
                "is_organization": True,
                "sort_order": 2,
            },
        )

        ensure_membership_type("individual")
        ensure_membership_type("mirror", sort_order=1)
        MembershipType.objects.update_or_create(
            code="sponsor-standard",
            defaults={
                "name": "Sponsor Standard",
                "group_cn": "almalinux-sponsor-standard",
                "category_id": "sponsorship",
                "sort_order": 2,
                "enabled": True,
            },
        )

        Membership.objects.create(
            target_username="alice",
            membership_type_id="individual",
            expires_at=timezone.now() + datetime.timedelta(days=30),
        )
        Membership.objects.create(
            target_username="alice",
            membership_type_id="mirror",
            expires_at=timezone.now() + datetime.timedelta(days=30),
        )

        org = Organization.objects.create(name="Dual Membership Org", representative="orgrep")
        Membership.objects.create(
            target_organization=org,
            membership_type_id="mirror",
            expires_at=timezone.now() + datetime.timedelta(days=30),
        )
        Membership.objects.create(
            target_organization=org,
            membership_type_id="sponsor-standard",
            expires_at=timezone.now() + datetime.timedelta(days=30),
        )

        self._grant_membership_stats_permission()
        login_as_freeipa(self.client, "reviewer")
        reviewer = self._reviewer_user()

        with patch_freeipa_users(reviewer):
            with patch("core.freeipa.user.FreeIPAUser.all", return_value=[]):
                resp = self.client.get(reverse("api-stats-membership-summary-detail"))

        self.assertEqual(resp.status_code, 200)
        summary = resp.json()["summary"]
        self.assertEqual(summary["active_individual_memberships"], 1, summary)
        self.assertEqual(summary["active_org_sponsorships"], 1, summary)

    def test_membership_stats_active_members_geo_uses_individual_population_only(self) -> None:
        cache.clear()

        MembershipTypeCategory.objects.update_or_create(
            name="individual",
            defaults={
                "is_individual": True,
                "is_organization": False,
                "sort_order": 0,
            },
        )
        MembershipTypeCategory.objects.update_or_create(
            name="committee",
            defaults={
                "is_individual": False,
                "is_organization": False,
                "sort_order": 1,
            },
        )

        ensure_membership_type("individual")
        MembershipType.objects.update_or_create(
            code="committee",
            defaults={
                "name": "Committee",
                "group_cn": "almalinux-committee",
                "category_id": "committee",
                "sort_order": 1,
                "enabled": True,
            },
        )

        Membership.objects.update_or_create(
            target_username="alice",
            membership_type_id="individual",
            defaults={"expires_at": timezone.now() + datetime.timedelta(days=30)},
        )
        Membership.objects.update_or_create(
            target_username="bob",
            membership_type_id="committee",
            defaults={"expires_at": timezone.now() + datetime.timedelta(days=30)},
        )

        self._grant_membership_stats_permission()
        login_as_freeipa(self.client, "reviewer")

        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "displayname": ["Reviewer User"],
                "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
            },
        )
        country_attr = str(settings.SELF_SERVICE_ADDRESS_COUNTRY_ATTR).strip()
        alice = FreeIPAUser("alice", {"uid": ["alice"], country_attr: ["US"], "memberof_group": []})
        bob = FreeIPAUser("bob", {"uid": ["bob"], country_attr: ["CA"], "memberof_group": []})

        with patch_freeipa_users(reviewer, alice, bob):
            with patch("core.freeipa.user.FreeIPAUser.all", return_value=[alice, bob]):
                resp = self.client.get(reverse("api-stats-membership-composition-charts-detail"))

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        active = payload["charts"]["nationality_active_members"]
        self.assertEqual({row["country_code"]: row["count"] for row in active}, {"US": 1})

    def test_membership_stats_geo_groups_invalid_and_unset_country_codes(self) -> None:
        cache.clear()

        MembershipTypeCategory.objects.update_or_create(
            name="individual",
            defaults={
                "is_individual": True,
                "is_organization": False,
                "sort_order": 0,
            },
        )
        ensure_membership_type("individual")

        Membership.objects.update_or_create(
            target_username="badcode",
            membership_type_id="individual",
            defaults={"expires_at": timezone.now() + datetime.timedelta(days=30)},
        )
        Membership.objects.update_or_create(
            target_username="unset",
            membership_type_id="individual",
            defaults={"expires_at": timezone.now() + datetime.timedelta(days=30)},
        )

        self._grant_membership_stats_permission()
        login_as_freeipa(self.client, "reviewer")

        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "displayname": ["Reviewer User"],
                "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
            },
        )
        country_attr = str(settings.SELF_SERVICE_ADDRESS_COUNTRY_ATTR).strip()
        badcode = FreeIPAUser("badcode", {"uid": ["badcode"], country_attr: ["XX"], "memberof_group": []})
        unset = FreeIPAUser("unset", {"uid": ["unset"], "memberof_group": []})

        with patch_freeipa_users(reviewer, badcode, unset):
            with patch("core.freeipa.user.FreeIPAUser.all", return_value=[badcode, unset]):
                resp = self.client.get(reverse("api-stats-membership-composition-charts-detail"))

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        all_users = payload["charts"]["nationality_all_users"]
        all_counts = {row["country_code"]: row["count"] for row in all_users}
        self.assertEqual(all_counts.get("Unknown/Unset"), 2)

        active_members = payload["charts"]["nationality_active_members"]
        active_counts = {row["country_code"]: row["count"] for row in active_members}
        self.assertEqual(active_counts.get("Unknown/Unset"), 2)


class MembershipStatsSplitApiTests(TestCase):
    """Tests for the new /api/v1/stats/... split endpoints."""

    def setUp(self) -> None:
        cache.clear()
        grant_permission(
            settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
            ASTRA_VIEW_MEMBERSHIP,
            principal_type=FreeIPAPermissionGrant.PrincipalType.group,
        )
        login_as_freeipa(self.client, "reviewer")
        self._reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "displayname": ["Reviewer User"],
                "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
            },
        )

    def _create_membership_type(
        self,
        *,
        code: str = "individual",
        name: str = "Individual",
        category_name: str = "individual",
        is_individual: bool = True,
        is_organization: bool = False,
    ) -> None:
        MembershipTypeCategory.objects.update_or_create(
            name=category_name,
            defaults={
                "is_individual": is_individual,
                "is_organization": is_organization,
                "sort_order": 0,
            },
        )
        MembershipType.objects.update_or_create(
            code=code,
            defaults={
                "name": name,
                "group_cn": f"almalinux-{code}",
                "category_id": category_name,
                "sort_order": 0,
                "enabled": True,
            },
        )

    def _create_membership_log_event(
        self,
        *,
        username: str = "",
        action: str,
        created_at: datetime.datetime,
        expires_at: datetime.datetime | None,
        membership_type_id: str = "individual",
        organization: Organization | None = None,
    ) -> None:
        log = MembershipLog.objects.create(
            actor_username="committee",
            target_username=username,
            target_organization=organization,
            membership_type_id=membership_type_id,
            action=action,
            expires_at=expires_at,
        )
        MembershipLog.objects.filter(pk=log.pk).update(created_at=created_at, expires_at=expires_at)

    def test_summary_detail_endpoint_returns_200_with_expected_shape(self) -> None:
        with patch_freeipa_users(self._reviewer):
            with patch("core.freeipa.user.FreeIPAUser.all", return_value=[]):
                resp = self.client.get(reverse("api-stats-membership-summary-detail"))
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertIn("summary", payload)
        self.assertIn("generated_at", payload)
        self.assertIn("days_param", payload)
        self.assertIn("total_freeipa_users", payload["summary"])
        self.assertIn("approval_time", payload["summary"])
        self.assertIn("retention_cohort_12m", payload["summary"])

    def test_summary_detail_endpoint_invalid_days_returns_400(self) -> None:
        with patch_freeipa_users(self._reviewer):
            resp = self.client.get(reverse("api-stats-membership-summary-detail"), {"days": "7"})
        self.assertEqual(resp.status_code, 400)

    def test_composition_detail_endpoint_requires_permission(self) -> None:
        FreeIPAPermissionGrant.objects.all().delete()
        with patch_freeipa_users(self._reviewer):
            resp = self.client.get(reverse("api-stats-membership-composition-charts-detail"))
        self.assertEqual(resp.status_code, 403)

    def test_trends_detail_endpoint_requires_permission(self) -> None:
        FreeIPAPermissionGrant.objects.all().delete()
        with patch_freeipa_users(self._reviewer):
            resp = self.client.get(reverse("api-stats-membership-trends-charts-detail"))
        self.assertEqual(resp.status_code, 403)

    def test_trends_detail_endpoint_invalid_days_returns_400(self) -> None:
        with patch_freeipa_users(self._reviewer):
            resp = self.client.get(reverse("api-stats-membership-trends-charts-detail"), {"days": "7"})
        self.assertEqual(resp.status_code, 400)

    def test_retention_detail_endpoint_requires_permission(self) -> None:
        FreeIPAPermissionGrant.objects.all().delete()
        with patch_freeipa_users(self._reviewer):
            resp = self.client.get(reverse("api-stats-membership-retention-chart-detail"))
        self.assertEqual(resp.status_code, 403)

    def test_stats_page_renders_vue_root_with_new_api_urls(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        with patch_freeipa_users(self._reviewer):
            resp = self.client.get(reverse("membership-stats"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "data-membership-stats-root")
        self.assertContains(resp, reverse("api-stats-membership-summary-detail"))
        self.assertContains(resp, reverse("api-stats-membership-composition-charts-detail"))
        self.assertContains(resp, reverse("api-stats-membership-trends-charts-detail"))
        self.assertContains(resp, reverse("api-stats-membership-retention-chart-detail"))
        self.assertContains(resp, reverse("api-stats-membership-active-memberships-chart-detail"))

    def test_composition_detail_endpoint_returns_raw_rows_instead_of_chart_labels(self) -> None:
        with patch_freeipa_users(self._reviewer):
            with patch("core.freeipa.user.FreeIPAUser.all", return_value=[]):
                resp = self.client.get(reverse("api-stats-membership-composition-charts-detail"))
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        charts = payload["charts"]
        self.assertIn("membership_types", charts)
        self.assertIn("nationality_all_users", charts)
        self.assertIn("nationality_active_members", charts)
        self.assertEqual(charts["membership_types"], [])
        self.assertEqual(charts["nationality_all_users"], [])
        self.assertEqual(charts["nationality_active_members"], [])

    def test_trends_detail_endpoint_returns_raw_period_rows_instead_of_chart_labels(self) -> None:
        with patch_freeipa_users(self._reviewer):
            with patch("core.freeipa.user.FreeIPAUser.all", return_value=[]):
                resp = self.client.get(reverse("api-stats-membership-trends-charts-detail"))
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        charts = payload["charts"]
        self.assertEqual(charts["requests_trend"], [])
        self.assertEqual(charts["decisions_trend"], [])
        self.assertEqual(charts["expirations_upcoming"], [])
        self.assertEqual(
            payload["chart_period_buckets"],
            {
                "requests_trend": "week",
                "decisions_trend": "week",
                "expirations_upcoming": "month",
            },
        )

    def test_trends_detail_endpoint_uses_daily_periods_for_30_day_window(self) -> None:
        frozen_now = datetime.datetime(2026, 2, 15, 12, 0, 0, tzinfo=datetime.UTC)
        self._create_membership_type()
        membership_type = MembershipType.objects.get(code="individual")
        pending_request = MembershipRequest.objects.create(
            requested_username="member-one",
            membership_type=membership_type,
            status=MembershipRequest.Status.pending,
        )
        MembershipRequest.objects.filter(pk=pending_request.pk).update(
            requested_at=datetime.datetime(2026, 2, 1, 10, 0, 0, tzinfo=datetime.UTC),
        )
        approved_request = MembershipRequest.objects.create(
            requested_username="member-two",
            membership_type=membership_type,
            status=MembershipRequest.Status.pending,
        )
        MembershipRequest.objects.filter(pk=approved_request.pk).update(
            requested_at=datetime.datetime(2026, 2, 3, 10, 0, 0, tzinfo=datetime.UTC),
            decided_at=datetime.datetime(2026, 2, 4, 9, 0, 0, tzinfo=datetime.UTC),
            status=MembershipRequest.Status.approved,
        )

        with patch("django.utils.timezone.now", return_value=frozen_now):
            with patch_freeipa_users(self._reviewer):
                resp = self.client.get(reverse("api-stats-membership-trends-charts-detail"), {"days": "30"})

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertEqual(payload["charts"]["requests_trend"], [
            {"period": "2026-02-01", "period_start_ms": _period_start_ms_from_iso_date("2026-02-01"), "count": 1},
            {"period": "2026-02-03", "period_start_ms": _period_start_ms_from_iso_date("2026-02-03"), "count": 1},
        ])
        self.assertEqual(payload["charts"]["decisions_trend"], [
            {
                "period": "2026-02-04",
                "period_start_ms": _period_start_ms_from_iso_date("2026-02-04"),
                "status": MembershipRequest.Status.approved,
                "count": 1,
            },
        ])
        self.assertEqual(payload["period_bucket"], "day")
        self.assertEqual(
            payload["chart_period_buckets"],
            {
                "requests_trend": "day",
                "decisions_trend": "day",
                "expirations_upcoming": "month",
            },
        )

    def test_trends_detail_endpoint_uses_weekly_periods_for_365_day_window(self) -> None:
        frozen_now = datetime.datetime(2026, 2, 15, 12, 0, 0, tzinfo=datetime.UTC)
        self._create_membership_type()
        membership_type = MembershipType.objects.get(code="individual")
        first_pending_request = MembershipRequest.objects.create(
            requested_username="member-one",
            membership_type=membership_type,
            status=MembershipRequest.Status.pending,
        )
        MembershipRequest.objects.filter(pk=first_pending_request.pk).update(
            requested_at=datetime.datetime(2026, 1, 6, 10, 0, 0, tzinfo=datetime.UTC),
        )
        second_pending_request = MembershipRequest.objects.create(
            requested_username="member-two",
            membership_type=membership_type,
            status=MembershipRequest.Status.pending,
        )
        MembershipRequest.objects.filter(pk=second_pending_request.pk).update(
            requested_at=datetime.datetime(2026, 1, 10, 10, 0, 0, tzinfo=datetime.UTC),
        )
        rejected_request = MembershipRequest.objects.create(
            requested_username="member-three",
            membership_type=membership_type,
            status=MembershipRequest.Status.pending,
        )
        MembershipRequest.objects.filter(pk=rejected_request.pk).update(
            requested_at=datetime.datetime(2026, 1, 20, 10, 0, 0, tzinfo=datetime.UTC),
            decided_at=datetime.datetime(2026, 1, 22, 11, 0, 0, tzinfo=datetime.UTC),
            status=MembershipRequest.Status.rejected,
        )

        with patch("django.utils.timezone.now", return_value=frozen_now):
            with patch_freeipa_users(self._reviewer):
                resp = self.client.get(reverse("api-stats-membership-trends-charts-detail"), {"days": "365"})

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertEqual(payload["charts"]["requests_trend"], [
            {"period": "2026-01-05", "period_start_ms": _period_start_ms_from_iso_date("2026-01-05"), "count": 2},
            {"period": "2026-01-19", "period_start_ms": _period_start_ms_from_iso_date("2026-01-19"), "count": 1},
        ])
        self.assertEqual(payload["charts"]["decisions_trend"], [
            {
                "period": "2026-01-19",
                "period_start_ms": _period_start_ms_from_iso_date("2026-01-19"),
                "status": MembershipRequest.Status.rejected,
                "count": 1,
            },
        ])
        self.assertEqual(payload["period_bucket"], "week")
        self.assertEqual(
            payload["chart_period_buckets"],
            {
                "requests_trend": "week",
                "decisions_trend": "week",
                "expirations_upcoming": "month",
            },
        )

    def test_active_memberships_over_time_detail_endpoint_returns_raw_period_membership_type_rows(self) -> None:
        frozen_now = datetime.datetime(2026, 2, 15, 12, 0, 0, tzinfo=datetime.UTC)
        self._create_membership_type()
        self._create_membership_type(
            code="sponsor-standard",
            name="Sponsor Standard",
            category_name="sponsorship",
            is_individual=False,
            is_organization=True,
        )
        self._create_membership_log_event(
            username="member-one",
            action=MembershipLog.Action.approved,
            created_at=datetime.datetime(2025, 12, 1, 0, 0, 0, tzinfo=datetime.UTC),
            expires_at=datetime.datetime(2026, 12, 1, 0, 0, 0, tzinfo=datetime.UTC),
        )
        self._create_membership_log_event(
            username="member-two",
            action=MembershipLog.Action.approved,
            created_at=datetime.datetime(2026, 1, 1, 0, 0, 0, tzinfo=datetime.UTC),
            expires_at=datetime.datetime(2027, 1, 1, 0, 0, 0, tzinfo=datetime.UTC),
        )

        organization = Organization.objects.create(name="Sponsor Org", representative="reviewer")
        self._create_membership_log_event(
            action=MembershipLog.Action.approved,
            created_at=datetime.datetime(2026, 2, 1, 0, 0, 0, tzinfo=datetime.UTC),
            expires_at=datetime.datetime(2027, 2, 1, 0, 0, 0, tzinfo=datetime.UTC),
            membership_type_id="sponsor-standard",
            organization=organization,
        )

        with patch("django.utils.timezone.now", return_value=frozen_now):
            with patch_freeipa_users(self._reviewer):
                resp = self.client.get(
                    reverse("api-stats-membership-active-memberships-chart-detail"),
                    {"days": "all"},
                )

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertEqual(payload["days_param"], "all")
        self.assertEqual(
            payload["charts"]["active_memberships_over_time"],
            [
                {
                    "period": "2025-12",
                    "period_start_ms": _period_start_ms_from_iso_month("2025-12"),
                    "membership_type": {"code": "individual", "name": "Individual"},
                    "count": 1,
                },
                {
                    "period": "2025-12",
                    "period_start_ms": _period_start_ms_from_iso_month("2025-12"),
                    "membership_type": {"code": "sponsor-standard", "name": "Sponsor Standard"},
                    "count": 0,
                },
                {
                    "period": "2026-01",
                    "period_start_ms": _period_start_ms_from_iso_month("2026-01"),
                    "membership_type": {"code": "individual", "name": "Individual"},
                    "count": 2,
                },
                {
                    "period": "2026-01",
                    "period_start_ms": _period_start_ms_from_iso_month("2026-01"),
                    "membership_type": {"code": "sponsor-standard", "name": "Sponsor Standard"},
                    "count": 0,
                },
                {
                    "period": "2026-02",
                    "period_start_ms": _period_start_ms_from_iso_month("2026-02"),
                    "membership_type": {"code": "individual", "name": "Individual"},
                    "count": 2,
                },
                {
                    "period": "2026-02",
                    "period_start_ms": _period_start_ms_from_iso_month("2026-02"),
                    "membership_type": {"code": "sponsor-standard", "name": "Sponsor Standard"},
                    "count": 1,
                },
            ],
        )
        self.assertEqual(payload["period_bucket"], "month")

    def test_active_memberships_over_time_counts_no_term_the_history_never_opened_or_closed_at_once(self) -> None:
        frozen_now = datetime.datetime(2026, 2, 15, 12, 0, 0, tzinfo=datetime.UTC)
        self._create_membership_type()
        url = reverse("api-stats-membership-active-memberships-chart-detail")

        def rows() -> list[tuple[str, int]]:
            cache.clear()
            with patch("django.utils.timezone.now", return_value=frozen_now), patch_freeipa_users(self._reviewer):
                response = self.client.get(url, {"days": "all"})
            chart = response.json()["charts"]["active_memberships_over_time"]
            return [(row["period"], row["count"]) for row in chart]

        self.assertEqual(rows(), [])

        opened_at = datetime.datetime(2026, 1, 10, tzinfo=datetime.UTC)
        far = datetime.datetime(2027, 1, 1, tzinfo=datetime.UTC)
        self._create_membership_log_event(
            username="never-approved", action=MembershipLog.Action.terminated, created_at=opened_at, expires_at=far
        )
        for action in (MembershipLog.Action.approved, MembershipLog.Action.terminated):
            self._create_membership_log_event(
                username="ended-at-once", action=action, created_at=opened_at, expires_at=far
            )

        self.assertEqual(rows(), [("2026-01", 0), ("2026-02", 0)])

    def test_retention_counts_only_cohorts_a_year_old_and_keeps_a_long_term_as_retained(self) -> None:
        cache.clear()
        frozen_now = datetime.datetime(2026, 6, 15, 12, 0, 0, tzinfo=datetime.UTC)
        self._create_membership_type()
        far = datetime.datetime(2028, 1, 1, tzinfo=datetime.UTC)
        for username, action, created_at in (
            ("long-term", MembershipLog.Action.approved, datetime.datetime(2025, 1, 10, tzinfo=datetime.UTC)),
            ("too-recent", MembershipLog.Action.approved, datetime.datetime(2025, 8, 1, tzinfo=datetime.UTC)),
            ("only-ended", MembershipLog.Action.terminated, datetime.datetime(2025, 1, 10, tzinfo=datetime.UTC)),
        ):
            self._create_membership_log_event(username=username, action=action, created_at=created_at, expires_at=far)

        with patch("django.utils.timezone.now", return_value=frozen_now), patch_freeipa_users(self._reviewer):
            response = self.client.get(reverse("api-stats-membership-retention-chart-detail"))

        [row] = response.json()["charts"]["retention_cohorts_12m"]
        self.assertEqual(
            (row["cohort_month"], row["cohort_size"], row["retained"], row["lapsed_not_renewed"]),
            ("2025-01", 1, 1, 0),
        )

    def test_a_member_missing_from_the_user_list_is_looked_up_for_the_nationality_chart(self) -> None:
        cache.clear()
        self._create_membership_type()
        for username in ("unlisted", "gone"):
            Membership.objects.create(
                target_username=username,
                membership_type_id="individual",
                expires_at=timezone.now() + datetime.timedelta(days=30),
            )
        unlisted = FreeIPAUser(
            "unlisted", {"uid": ["unlisted"], settings.SELF_SERVICE_ADDRESS_COUNTRY_ATTR: ["FR"]}
        )

        with (
            patch_freeipa_users(self._reviewer, unlisted),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[]),
        ):
            response = self.client.get(reverse("api-stats-membership-composition-charts-detail"))

        self.assertEqual(
            response.json()["charts"]["nationality_active_members"], [{"country_code": "FR", "count": 1}]
        )

    def test_active_memberships_over_time_detail_endpoint_does_not_leak_pre_window_activity_into_first_bounded_period(self) -> None:
        frozen_now = datetime.datetime(2026, 2, 15, 12, 0, 0, tzinfo=datetime.UTC)
        self._create_membership_type()
        self._create_membership_log_event(
            username="former-member",
            action=MembershipLog.Action.approved,
            created_at=datetime.datetime(2026, 1, 1, 9, 0, 0, tzinfo=datetime.UTC),
            expires_at=datetime.datetime(2026, 4, 1, 0, 0, 0, tzinfo=datetime.UTC),
        )
        self._create_membership_log_event(
            username="former-member",
            action=MembershipLog.Action.terminated,
            created_at=datetime.datetime(2026, 1, 10, 18, 0, 0, tzinfo=datetime.UTC),
            expires_at=datetime.datetime(2026, 1, 10, 18, 0, 0, tzinfo=datetime.UTC),
        )

        with patch("django.utils.timezone.now", return_value=frozen_now):
            with patch_freeipa_users(self._reviewer):
                resp = self.client.get(
                    reverse("api-stats-membership-active-memberships-chart-detail"),
                    {"days": "30"},
                )

        self.assertEqual(resp.status_code, 200)
        rows = resp.json()["charts"]["active_memberships_over_time"]
        self.assertNotIn("2026-01-01", {row["period"] for row in rows})
        self.assertIn(
            {
                "period": "2026-01-16",
                "period_start_ms": _period_start_ms_from_iso_date("2026-01-16"),
                "membership_type": {"code": "individual", "name": "Individual"},
                "count": 0,
            },
            rows,
        )

    def test_active_memberships_over_time_detail_endpoint_uses_termination_history_for_bounded_daily_snapshots(self) -> None:
        frozen_now = datetime.datetime(2026, 2, 15, 12, 0, 0, tzinfo=datetime.UTC)
        self._create_membership_type()
        self._create_membership_log_event(
            username="former-member",
            action=MembershipLog.Action.approved,
            created_at=datetime.datetime(2026, 1, 1, 9, 0, 0, tzinfo=datetime.UTC),
            expires_at=datetime.datetime(2026, 4, 1, 0, 0, 0, tzinfo=datetime.UTC),
        )
        self._create_membership_log_event(
            username="former-member",
            action=MembershipLog.Action.terminated,
            created_at=datetime.datetime(2026, 2, 5, 8, 0, 0, tzinfo=datetime.UTC),
            expires_at=datetime.datetime(2026, 2, 5, 8, 0, 0, tzinfo=datetime.UTC),
        )

        with patch("django.utils.timezone.now", return_value=frozen_now):
            with patch_freeipa_users(self._reviewer):
                resp = self.client.get(
                    reverse("api-stats-membership-active-memberships-chart-detail"),
                    {"days": "30"},
                )

        self.assertEqual(resp.status_code, 200)
        counts_by_period = {
            row["period"]: row["count"]
            for row in resp.json()["charts"]["active_memberships_over_time"]
            if row["membership_type"]["code"] == "individual"
        }
        self.assertEqual(counts_by_period["2026-02-04"], 1)
        self.assertEqual(counts_by_period["2026-02-05"], 0)

    def test_active_memberships_over_time_detail_endpoint_uses_weekly_periods_for_365_day_window(self) -> None:
        frozen_now = datetime.datetime(2026, 2, 15, 12, 0, 0, tzinfo=datetime.UTC)
        self._create_membership_type()
        self._create_membership_log_event(
            username="member-one",
            action=MembershipLog.Action.approved,
            created_at=datetime.datetime(2026, 1, 6, 9, 0, 0, tzinfo=datetime.UTC),
            expires_at=datetime.datetime(2026, 4, 1, 0, 0, 0, tzinfo=datetime.UTC),
        )
        self._create_membership_log_event(
            username="member-two",
            action=MembershipLog.Action.approved,
            created_at=datetime.datetime(2026, 1, 10, 9, 0, 0, tzinfo=datetime.UTC),
            expires_at=datetime.datetime(2026, 4, 1, 0, 0, 0, tzinfo=datetime.UTC),
        )

        with patch("django.utils.timezone.now", return_value=frozen_now):
            with patch_freeipa_users(self._reviewer):
                resp = self.client.get(
                    reverse("api-stats-membership-active-memberships-chart-detail"),
                    {"days": "365"},
                )

        self.assertEqual(resp.status_code, 200)
        rows = [
            row
            for row in resp.json()["charts"]["active_memberships_over_time"]
            if row["membership_type"]["code"] == "individual" and row["count"] > 0
        ]
        self.assertEqual(rows[0], {
            "period": "2026-01-05",
            "period_start_ms": _period_start_ms_from_iso_date("2026-01-05"),
            "membership_type": {"code": "individual", "name": "Individual"},
            "count": 2,
        })
        self.assertEqual(resp.json()["period_bucket"], "week")

    def test_active_memberships_over_time_detail_endpoint_invalid_days_returns_400(self) -> None:
        with patch_freeipa_users(self._reviewer):
            resp = self.client.get(reverse("api-stats-membership-active-memberships-chart-detail"), {"days": "7"})
        self.assertEqual(resp.status_code, 400)

    def test_retention_detail_endpoint_returns_raw_cohort_rows_instead_of_chart_labels(self) -> None:
        with patch_freeipa_users(self._reviewer):
            with patch("core.freeipa.user.FreeIPAUser.all", return_value=[]):
                resp = self.client.get(reverse("api-stats-membership-retention-chart-detail"))
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertEqual(payload["charts"]["retention_cohorts_12m"], [])
        self.assertEqual(payload["period_bucket"], "month")

    def test_trends_detail_endpoint_expirations_include_period_start_ms(self) -> None:
        frozen_now = datetime.datetime(2026, 2, 15, 12, 0, 0, tzinfo=datetime.UTC)
        self._create_membership_type()
        Membership.objects.create(
            target_username="expiring-member",
            membership_type_id="individual",
            expires_at=datetime.datetime(2026, 3, 20, 0, 0, 0, tzinfo=datetime.UTC),
        )

        with patch("django.utils.timezone.now", return_value=frozen_now):
            with patch_freeipa_users(self._reviewer):
                resp = self.client.get(reverse("api-stats-membership-trends-charts-detail"), {"days": "30"})

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["charts"]["expirations_upcoming"], [
            {"period": "2026-03", "period_start_ms": _period_start_ms_from_iso_month("2026-03"), "count": 1}
        ])

    def test_retention_detail_endpoint_includes_period_start_ms_for_cohort_rows(self) -> None:
        cache.clear()
        self._create_membership_type()
        first_approved_at = datetime.datetime(2024, 9, 10, 12, 0, 0, tzinfo=datetime.UTC)
        first_expires_at = first_approved_at + datetime.timedelta(days=90)
        renewed_at = first_expires_at - datetime.timedelta(days=1)

        self._create_membership_log_event(
            username="retained-user",
            action=MembershipLog.Action.approved,
            created_at=first_approved_at,
            expires_at=first_expires_at,
        )
        self._create_membership_log_event(
            username="retained-user",
            action=MembershipLog.Action.approved,
            created_at=renewed_at,
            expires_at=renewed_at + datetime.timedelta(days=90),
        )

        with patch_freeipa_users(self._reviewer):
            with patch("core.freeipa.user.FreeIPAUser.all", return_value=[]):
                resp = self.client.get(reverse("api-stats-membership-retention-chart-detail"))

        self.assertEqual(resp.status_code, 200)
        row = resp.json()["charts"]["retention_cohorts_12m"][0]
        self.assertEqual(row["cohort_month"], "2024-09")
        self.assertEqual(row["period_start_ms"], _period_start_ms_from_iso_month("2024-09"))
