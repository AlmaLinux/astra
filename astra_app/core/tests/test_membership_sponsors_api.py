import datetime
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.freeipa.user import FreeIPAUser
from core.models import FreeIPAPermissionGrant, Membership, MembershipType, Organization
from core.permissions import ASTRA_VIEW_MEMBERSHIP
from core.tests.utils_test_data import (
    FAR_FUTURE,
    ensure_core_categories,
    grant_permission,
    login_as_freeipa,
    patch_freeipa_users,
)


class MembershipSponsorsApiTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        MembershipType.objects.update_or_create(
            code="sponsor-standard",
            defaults={
                "name": "Sponsor Standard",
                "group_cn": "sponsor-standard",
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )
        MembershipType.objects.update_or_create(
            code="individual-standard",
            defaults={
                "name": "Individual Standard",
                "group_cn": "individual-standard",
                "category_id": "individual",
                "sort_order": 1,
                "enabled": True,
            },
        )

    def _grant_membership_permission(self) -> None:
        grant_permission(
            settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
            ASTRA_VIEW_MEMBERSHIP,
            principal_type=FreeIPAPermissionGrant.PrincipalType.group,
        )

    def _reviewer_user(self, *, groups: list[str] | None = None) -> FreeIPAUser:
        return FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "displayname": ["Reviewer User"],
                "memberof_group": list(groups or []),
            },
        )

    def _committee_reviewer(self) -> FreeIPAUser:
        return self._reviewer_user(groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP])

    def _page_query(self, *, page: int = 1, length: int = 25) -> dict[str, str]:
        return {"page": str(page), "page_size": str(length)}

    def test_membership_sponsors_api_requires_permission(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = self._reviewer_user(groups=[])

        with patch_freeipa_users(reviewer):
            response = self.client.get(
                reverse("api-membership-sponsors"),
                data=self._page_query(),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), {"ok": False, "error": "Permission denied."})

    def test_membership_sponsors_api_returns_paginated_payload_and_sponsor_rows(self) -> None:
        self._grant_membership_permission()
        login_as_freeipa(self.client, "reviewer")

        sponsor_org = Organization.objects.create(name="Sponsor Org", representative="repuser")
        fallback_org = Organization.objects.create(name="Fallback Org", representative="repfallback")

        Membership.objects.create(
            target_organization=sponsor_org,
            membership_type_id="sponsor-standard",
            expires_at=timezone.now() + datetime.timedelta(days=5, minutes=1),
        )
        Membership.objects.create(
            target_organization=fallback_org,
            membership_type_id="sponsor-standard",
            expires_at=FAR_FUTURE,
        )
        Membership.objects.create(
            target_username="alice",
            membership_type_id="individual-standard",
            expires_at=timezone.now() + datetime.timedelta(days=30),
        )

        reviewer = self._reviewer_user(groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP])
        sponsor_rep = FreeIPAUser(
            "repuser",
            {
                "uid": ["repuser"],
                "displayname": ["Representative User"],
                "memberof_group": [],
            },
        )

        # FreeIPA doesn't return repfallback, so the row keeps a blank full name.
        with patch_freeipa_users(reviewer):
            with patch("core.freeipa.user.FreeIPAUser.get_many", return_value={"repuser": sponsor_rep}):
                response = self.client.get(
                    reverse("api-membership-sponsors"),
                    data=self._page_query(),
                    HTTP_ACCEPT="application/json",
                )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["pagination"], {"count": 2, "page": 1, "num_pages": 1, "page_size": 25})
        self.assertEqual(len(payload["data"]), 2)

        first = payload["data"][0]
        second = payload["data"][1]

        self.assertEqual(first["organization"]["name"], "Sponsor Org")
        self.assertEqual(first["representative"]["username"], "repuser")
        # Data only: the Vue formats the representative label and the expiry text.
        self.assertEqual(first["representative"], {"username": "repuser", "full_name": "Representative User"})
        self.assertEqual(first["sponsorship_level"], "Sponsor Standard")
        self.assertTrue(first["is_expiring_soon"])
        self.assertNotIn("expires_display", first)
        self.assertNotIn("expires_at_order", first)
        self.assertNotIn("url", first["organization"])

        self.assertEqual(second["organization"]["name"], "Fallback Org")
        self.assertEqual(second["representative"], {"username": "repfallback", "full_name": ""})
        self.assertFalse(second["is_expiring_soon"])
        self.assertEqual(second["expires_at"], "2099-01-01T00:00:00+00:00")

    def test_the_representatives_are_looked_up_together_not_one_by_one(self) -> None:
        self._grant_membership_permission()
        login_as_freeipa(self.client, "reviewer")
        for name, representative in (("First Sponsor", "repone"), ("Second Sponsor", "reptwo")):
            organization = Organization.objects.create(name=name, representative=representative)
            Membership.objects.create(
                target_organization=organization, membership_type_id="sponsor-standard", expires_at=FAR_FUTURE
            )
        representatives = {
            username: FreeIPAUser(username, {"uid": [username], "displayname": [f"{username} name"]})
            for username in ("repone", "reptwo")
        }
        reviewer = self._committee_reviewer()

        def get_user(username: str) -> FreeIPAUser:
            self.assertEqual(username, "reviewer", "a representative was looked up on their own")
            return reviewer

        with (
            patch("core.freeipa.user.FreeIPAUser.get_many", return_value=representatives) as lookup,
            patch("core.freeipa.user.FreeIPAUser.get", side_effect=get_user),
        ):
            response = self.client.get(
                reverse("api-membership-sponsors"), data=self._page_query(), HTTP_ACCEPT="application/json"
            )

        self.assertEqual(response.status_code, 200)
        lookup.assert_called_once()
        self.assertEqual(
            {row["representative"]["full_name"] for row in response.json()["data"]}, {"repone name", "reptwo name"}
        )

    @override_settings(MEMBERSHIP_EXPIRING_SOON_DAYS=90)
    def test_sponsor_days_left_and_expiring_soon_use_whole_utc_days(self) -> None:
        self._grant_membership_permission()
        login_as_freeipa(self.client, "reviewer")
        frozen_now = datetime.datetime(2026, 2, 1, 10, 0, 0, tzinfo=datetime.UTC)
        today = frozen_now.date()
        # Imported memberships expire at midnight UTC, not 23:59:59.
        for name, days_ahead in (("Five", 5), ("Edge", 90), ("Beyond", 91)):
            org = Organization.objects.create(name=name, representative=f"rep{name.lower()}")
            Membership.objects.create(
                target_organization=org,
                membership_type_id="sponsor-standard",
                expires_at=datetime.datetime.combine(
                    today + datetime.timedelta(days=days_ahead), datetime.time.min, tzinfo=datetime.UTC
                ),
            )

        with patch("django.utils.timezone.now", autospec=True, return_value=frozen_now):
            with patch("core.freeipa.user.FreeIPAUser.get_many", return_value={}):
                with patch_freeipa_users(self._committee_reviewer()):
                    response = self.client.get(
                        reverse("api-membership-sponsors"),
                        data=self._page_query(),
                        HTTP_ACCEPT="application/json",
                    )

        self.assertEqual(response.status_code, 200)
        rows = {row["organization"]["name"]: row for row in response.json()["data"]}
        self.assertEqual(rows["Five"]["days_left"], 5)
        self.assertTrue(rows["Five"]["is_expiring_soon"])
        self.assertTrue(rows["Edge"]["is_expiring_soon"])
        self.assertEqual(rows["Beyond"]["days_left"], 91)
        self.assertFalse(rows["Beyond"]["is_expiring_soon"])

    def test_sponsor_held_past_its_end_by_an_open_renewal_has_zero_days_left(self) -> None:
        from core.models import MembershipRequest

        self._grant_membership_permission()
        login_as_freeipa(self.client, "reviewer")
        org = Organization.objects.create(name="Held", representative="repheld")
        Membership.objects.create(
            target_organization=org,
            membership_type_id="sponsor-standard",
            expires_at=timezone.now() - datetime.timedelta(days=3),
        )
        MembershipRequest.objects.create(
            requested_organization=org,
            membership_type_id="sponsor-standard",
            status=MembershipRequest.Status.pending,
        )

        with patch("core.freeipa.user.FreeIPAUser.get_many", return_value={}):
            with patch_freeipa_users(self._committee_reviewer()):
                response = self.client.get(
                    reverse("api-membership-sponsors"),
                    data=self._page_query(),
                    HTTP_ACCEPT="application/json",
                )

        row = response.json()["data"][0]
        self.assertEqual(row["days_left"], 0)
        self.assertTrue(row["is_expiring_soon"])

    def test_membership_sponsors_api_returns_dues_and_latest_adjustment_reason(self) -> None:
        from core.membership_dues import change_membership_dues
        from core.membership_request_workflow import create_approved_membership_request

        self._grant_membership_permission()
        login_as_freeipa(self.client, "reviewer")
        MembershipType.objects.filter(code="sponsor-standard").update(annual_dues_usd=20000)

        discounted_org = Organization.objects.create(name="Discounted Org", representative="")
        full_price_org = Organization.objects.create(name="Full Price Org", representative="")
        for organization, days in ((discounted_org, 10), (full_price_org, 20)):
            create_approved_membership_request(
                actor_username="committee",
                membership_type=MembershipType.objects.get(code="sponsor-standard"),
                decided_at=timezone.now(),
                target_organization=organization,
            )
            Membership.objects.create(
                target_organization=organization,
                membership_type_id="sponsor-standard",
                expires_at=timezone.now() + datetime.timedelta(days=days),
            )

        for dues_usd, reason in ((10000, "Hosting in-kind"), (5000, "Hosting and CI in-kind")):
            change_membership_dues(
                membership=Membership.objects.get(target_organization=discounted_org),
                dues_usd=dues_usd,
                reason=reason,
                actor_username="committee",
            )

        reviewer = self._reviewer_user(groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP])
        with patch_freeipa_users(reviewer):
            response = self.client.get(
                reverse("api-membership-sponsors"),
                data=self._page_query(),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        rows = {row["organization"]["name"]: row for row in response.json()["data"]}
        self.assertEqual(rows["Discounted Org"]["dues_usd"], 5000)
        self.assertEqual(rows["Discounted Org"]["dues_reason"], "Hosting and CI in-kind")
        self.assertEqual(rows["Full Price Org"]["dues_usd"], 20000)
        self.assertIsNone(rows["Full Price Org"]["dues_reason"])

    def test_membership_sponsors_search_finds_the_expiry_date_as_the_page_and_the_export_write_it(self) -> None:
        self._grant_membership_permission()
        login_as_freeipa(self.client, "reviewer")
        for name, expires_on in (("January", datetime.date(2099, 1, 6)), ("February", datetime.date(2099, 2, 16))):
            Membership.objects.create(
                target_organization=Organization.objects.create(name=name, representative=""),
                membership_type_id="sponsor-standard",
                expires_at=datetime.datetime.combine(expires_on, datetime.time(23, 59, 59), tzinfo=datetime.UTC),
            )

        with patch_freeipa_users(self._committee_reviewer()):
            for query in ("Jan 6, 2099", "2099-01-06"):
                with self.subTest(query=query):
                    response = self.client.get(
                        reverse("api-membership-sponsors"),
                        data={**self._page_query(), "q": query},
                        HTTP_ACCEPT="application/json",
                    )

                    names = [row["organization"]["name"] for row in response.json()["data"]]
                    self.assertEqual(names, ["January"])

    def test_membership_sponsors_api_rejects_invalid_query_parameters(self) -> None:
        self._grant_membership_permission()
        login_as_freeipa(self.client, "reviewer")
        reviewer = self._reviewer_user(groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP])

        with patch_freeipa_users(reviewer):
            response = self.client.get(
                reverse("api-membership-sponsors"),
                data={**self._page_query(), "unexpected": "1"},
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"ok": False, "error": "Invalid query parameters."})

    @override_settings(
        DJANGO_VITE={
            "default": {
                "dev_mode": True,
                "dev_server_protocol": "http",
                "dev_server_host": "localhost",
                "dev_server_port": 5173,
                "static_url_prefix": "",
            }
        },
    )
    def test_membership_sponsors_page_renders_vue_shell_contract(self) -> None:
        self._grant_membership_permission()
        login_as_freeipa(self.client, "reviewer")
        reviewer = self._reviewer_user(groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP])

        with patch_freeipa_users(reviewer):
            response = self.client.get(f"{reverse('membership-sponsors')}?q=sponsor")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "data-membership-sponsors-root")
        self.assertContains(response, 'data-membership-sponsors-api-url="/api/v1/membership/sponsors"')
        self.assertContains(response, 'data-membership-sponsors-page-size="25"')
        self.assertContains(response, 'data-membership-sponsors-initial-q="sponsor"')
        self.assertContains(response, 'src="http://localhost:5173/src/entrypoints/membershipSponsors.ts"')
