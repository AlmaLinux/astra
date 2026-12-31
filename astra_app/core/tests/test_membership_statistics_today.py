"""The statistics about today: the tiles, the sponsorships, the accounts, and who may read them."""

from unittest.mock import patch

from django.conf import settings
from django.core.cache import cache
from django.urls import reverse

from core.freeipa.agreement import FreeIPAFASAgreement
from core.freeipa.exceptions import FreeIPAUnavailableError
from core.freeipa.user import FreeIPAUser
from core.membership import get_membership_review_badge_counts
from core.models import Membership
from core.tests.membership_statistics_case import StatisticsTestCase, user
from core.tests.utils_test_data import camel_case_key_paths, login_as_freeipa, patch_freeipa_users

ROUTES = tuple(f"api-stats-membership-{name}" for name in ("today", "renewals", "period", "accounts"))


class TodayTests(StatisticsTestCase):
    def test_members_today_and_thirty_days_ago(self) -> None:
        self.join("old", "individual", "2026-01-10")
        self.join("new", "individual", "2026-06-01")
        self.join("new", "mirror", "2026-06-01")

        self.assertEqual(self.today()["members"], {"total": 3, "total_30_days_ago": 1})

    def test_waiting_requests_are_those_the_queue_and_the_menu_count(self) -> None:
        # June 15: 3, 20 and 41 days of waiting.
        self.submit("three", "individual", "2026-06-12")
        self.submit("twenty", "individual", "2026-05-26")
        answered = self.submit("answered", "individual", "2026-03-01")
        self.hold(answered, "2026-03-10")
        self.answer(answered, "2026-05-05")
        self.hold(self.submit("five", "individual", "2026-06-01"), "2026-06-10")
        self.hold(self.submit("nineteen", "individual", "2026-05-01"), "2026-05-27")
        self.submit("deleted", "individual", "2026-01-01")
        self.directory = [account for account in self.directory if account.username != "deleted"]

        payload = self.today()

        self.assertEqual(payload["waiting_for_committee"], {"count": 3, "over_14_days": 2, "oldest_days": 41})
        self.assertEqual(payload["waiting_for_applicant"], {"count": 2, "days": [5, 19]})
        self.assertEqual(get_membership_review_badge_counts(), {"pending_count": 3, "on_hold_count": 2})
        for route, count in (("api-membership-requests-pending", 3), ("api-membership-requests-on-hold", 2)):
            self.assertEqual(self.get(route, page="1", page_size="25")["pagination"]["count"], count, route)

    def test_a_decision_shows_at_once_in_the_waiting_counts(self) -> None:
        request = self.submit("soon", "individual", "2026-06-12")
        self.assertEqual(self.get("api-stats-membership-today")["waiting_for_committee"]["count"], 1)

        self.approve(request, "2026-06-15")

        self.assertEqual(self.get("api-stats-membership-today")["waiting_for_committee"]["count"], 0)

    def test_nothing_waiting_has_no_oldest(self) -> None:
        payload = self.today()

        self.assertEqual(payload["waiting_for_committee"], {"count": 0, "over_14_days": 0, "oldest_days": None})
        self.assertEqual(payload["waiting_for_applicant"], {"count": 0, "days": []})
        self.assertEqual(payload["sponsorships"], {"levels": [], "reduced_count": 0, "reduced_by_usd": 0})

    def test_an_unreadable_directory_leaves_the_menus_count(self) -> None:
        self.submit("someone", "individual", "2026-06-12")

        with (
            patch_freeipa_users(*self.directory),
            patch("core.freeipa.user.FreeIPAUser.get_many", side_effect=FreeIPAUnavailableError("down")),
            self.assertLogs("core.views_membership.statistics", level="ERROR"),
        ):
            payload = self.client.get(reverse("api-stats-membership-today")).json()

        self.assertEqual(payload["waiting_for_committee"]["count"], 1)

    def test_ending_soon_and_sponsorships_with_reduced_dues(self) -> None:
        full, reduced, later, platinum = (self.organization(name) for name in ("Full", "Reduced", "Later", "Plat"))
        self.join(full, "gold", "2025-07-01")
        self.join(reduced, "gold", "2025-08-01")
        Membership.objects.filter(target_organization=reduced).update(dues_usd=5_000)
        self.join(later, "silver", "2026-03-01")
        self.join(platinum, "platinum", "2026-03-01")
        self.join("soon", "individual", "2025-07-01")
        self.join("held", "individual", "2025-05-01")
        self.submit("held", "individual", "2026-04-01")

        payload = self.today()

        self.assertEqual(payload["ending_soon"], {"days": 90, "count": 4, "renewal_requested": 1})
        sponsorships = payload["sponsorships"]
        self.assertEqual((sponsorships["reduced_count"], sponsorships["reduced_by_usd"]), (1, 15_000))
        self.assertEqual(
            sponsorships["levels"],
            [
                {
                    "code": "platinum",
                    "name": "Platinum Sponsor",
                    "count": 1,
                    "dues_usd": 100_000,
                    "ending_soon_count": 0,
                    "ending_soon_dues_usd": 0,
                },
                {
                    "code": "gold",
                    "name": "Gold Sponsor",
                    "count": 2,
                    "dues_usd": 25_000,
                    "ending_soon_count": 2,
                    "ending_soon_dues_usd": 25_000,
                },
                {
                    "code": "silver",
                    "name": "Silver Sponsor",
                    "count": 1,
                    "dues_usd": 2_500,
                    "ending_soon_count": 0,
                    "ending_soon_dues_usd": 0,
                },
            ],
        )


class AccountsTests(StatisticsTestCase):
    def setup_accounts(self) -> None:
        self.account("member", country="CH")
        self.account("could", country="US")
        self.account("applied", country="US")
        self.account("nocountry")
        self.account("unsigned", country="DE")
        self.account("inactive", country="DE", nsaccountlock=["TRUE"])
        self.account("invalid", country="XX")
        self.account("mirrored", country="JP")
        self.directory.append(user("private", country="CH", respect_privacy=False, fasIsPrivate=["TRUE"]))
        self.join("member", "individual", "2026-05-01")
        self.join("nocountry", "individual", "2026-05-01")
        self.join("inactive", "individual", "2026-05-01")
        self.join("mirrored", "mirror", "2026-05-01")
        # In the directory, but missing from the user list.
        self.unlisted = user("unlisted", country="FR")
        self.directory.append(self.unlisted)
        self.join("unlisted", "individual", "2026-05-01")
        self.submit("applied", "individual", "2026-06-01")

    def accounts(self, *, signed: tuple[str, ...]) -> dict[str, object]:
        cache.clear()
        agreement = FreeIPAFASAgreement(
            settings.COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN, {"memberuser_user": list(signed)}
        )
        listed = [account for account in self.directory if account.username != "unlisted"]
        with (
            self.freeipa(),
            # As FreeIPA's list does: a private profile's country only for a caller that asks for it.
            patch(
                "core.freeipa.user.FreeIPAUser.all",
                side_effect=lambda *, respect_privacy=True: [
                    FreeIPAUser(account.username, dict(account._user_data), respect_privacy=respect_privacy)
                    for account in listed
                ],
            ),
            patch("core.freeipa.agreement.FreeIPAFASAgreement.all", return_value=[agreement]),
        ):
            response = self.client.get(reverse("api-stats-membership-accounts"))
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_steps_could_apply_and_countries_of_active_accounts(self) -> None:
        self.setup_accounts()

        payload = self.accounts(
            signed=("member", "could", "applied", "nocountry", "inactive", "invalid", "private", "unlisted")
        )

        # Active: reviewer, member, could, applied, nocountry, unsigned, invalid, mirrored, private, unlisted.
        self.assertEqual(
            payload["steps"],
            {"accounts": 10, "signed_coc": 7, "gave_country": 7, "both": 5, "individual_members": 3},
        )
        # "could" and "private": "applied" has an open request, the others are members.
        self.assertEqual(payload["could_apply"], 2)
        self.assertEqual(
            payload["countries"]["members"],
            {
                "total": 4,
                "without_country": 1,
                "countries": [{"code": "CH", "count": 1}, {"code": "FR", "count": 1}, {"code": "JP", "count": 1}],
            },
        )
        self.assertEqual(
            payload["countries"]["accounts"],
            {
                "total": 10,
                "without_country": 3,
                "countries": [
                    {"code": "CH", "count": 2},
                    {"code": "US", "count": 2},
                    {"code": "DE", "count": 1},
                    {"code": "FR", "count": 1},
                    {"code": "JP", "count": 1},
                ],
            },
        )

    def test_an_outage_answers_503_and_never_zeros(self) -> None:
        agreement = FreeIPAFASAgreement(settings.COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN, {})
        for users, agreements in (([], [agreement]), (self.directory, [])):
            with (
                self.subTest(users=len(users), agreements=len(agreements)),
                self.freeipa(),
                patch("core.freeipa.user.FreeIPAUser.all", return_value=users),
                patch("core.freeipa.agreement.FreeIPAFASAgreement.all", return_value=agreements),
                self.assertLogs("core.middleware", level="WARNING"),
            ):
                cache.clear()
                response = self.client.get(reverse("api-stats-membership-accounts"), HTTP_ACCEPT="application/json")
                self.assertEqual(response.status_code, 503)
                self.assertFalse(response.json()["ok"])


class AccessTests(StatisticsTestCase):
    def test_only_membership_permissions_open_the_apis(self) -> None:
        with patch_freeipa_users(user("outsider")):
            self.client.logout()
            login_as_freeipa(self.client, "outsider")
            for route in ROUTES:
                with self.subTest(route=route):
                    response = self.client.get(reverse(route))
                    self.assertEqual(response.status_code, 403)

    def test_payloads_are_snake_case_and_do_not_follow_the_viewers_zone(self) -> None:
        self.join("night", "individual", "2026-05-31")
        agreement = FreeIPAFASAgreement(settings.COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN, {})

        def fetch(zone: str) -> list[object]:
            cache.clear()
            self.directory[0] = user(
                "reviewer", groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP], fasTimezone=[zone]
            )
            with self.freeipa(), patch("core.freeipa.agreement.FreeIPAFASAgreement.all", return_value=[agreement]):
                return [self.client.get(reverse(route)).json() for route in ROUTES]

        utc_payloads = fetch("UTC")

        self.assertEqual(fetch("Pacific/Kiritimati"), utc_payloads)
        self.assertEqual(camel_case_key_paths(utc_payloads), [])
