import datetime
import io
from typing import Any
from unittest.mock import patch

from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.urls import reverse

from core.freeipa.e2e_registry import reset_e2e_fake_freeipa_state
from core.models import FreeIPAPermissionGrant, Membership, MembershipRequest
from core.permissions import ASTRA_VIEW_MEMBERSHIP
from core.tests.utils_test_data import grant_permission, login_as_freeipa

# The first and last days of months, a short month, and January.
DAYS = ("2027-01-01", "2027-01-31", "2027-03-29", "2027-03-01", "2026-12-31", "2026-07-30")


@override_settings(ASTRA_E2E_MODE=True, ASTRA_E2E_FAKE_FREEIPA_ENABLED=True)
class StatisticsResetCommandTests(TestCase):
    def fetch(self, name: str) -> dict[str, Any]:
        response = self.client.get(reverse(f"api-stats-membership-{name}"))
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_every_part_of_the_page_has_something_to_show_on_any_day(self) -> None:
        grant_permission(
            "regular01", ASTRA_VIEW_MEMBERSHIP, principal_type=FreeIPAPermissionGrant.PrincipalType.user
        )
        for day in DAYS:
            now = datetime.datetime.fromisoformat(f"{day}T00:30:00+00:00")
            with self.subTest(day=day), patch("django.utils.timezone.now", return_value=now):
                reset_e2e_fake_freeipa_state()
                cache.delete_many(["membership_stats:accounts:v1", f"membership_stats:snapshot:v1:{day}"])
                call_command("statistics_reset", stdout=io.StringIO())
                self.client = self.client_class()
                login_as_freeipa(self.client, "regular01")

                today = self.fetch("today")
                self.assertGreater(today["members"]["total"], today["members"]["total_30_days_ago"])
                self.assertEqual(
                    today["waiting_for_committee"], {"count": 4, "over_14_days": 2, "oldest_days": 41}
                )
                self.assertEqual(today["waiting_for_applicant"], {"count": 2, "days": [5, 19]})
                self.assertGreater(today["ending_soon"]["count"], today["ending_soon"]["renewal_requested"])
                self.assertGreater(today["ending_soon"]["renewal_requested"], 0)
                sponsorships = today["sponsorships"]
                self.assertEqual(
                    [level["code"] for level in sponsorships["levels"]], ["platinum", "gold", "ruby", "silver"]
                )
                self.assertEqual(sponsorships["reduced_count"], 1)

                renewals = self.fetch("renewals")
                for state in ("renewed", "ended", "asked", "not_yet"):
                    self.assertGreater(sum(month[state] for month in renewals["months"]), 0, state)
                for state in ("renewed", "ended", "asked"):
                    self.assertGreater(renewals["ran_out"][state], 0, state)
                self.assertIsNotNone(renewals["usual_decisions_per_month"])

                period = self.fetch("period")
                self.assertEqual(len(period["buckets"]), 12)
                for key in ("joined", "left", "received", "decided"):
                    self.assertGreaterEqual(sum(1 for bucket in period["buckets"] if bucket[key]), 3, key)
                self.assertGreaterEqual(sum(1 for bucket in period["buckets"] if bucket["received"]), 9)
                self.assertEqual(len(period["imported"]["months"]), 2)
                self.assertTrue(all(period["requests"]["outcomes"].values()))
                self.assertGreater(period["requests"]["decision_time"]["on_hold_count"], 0)
                self.assertTrue(any(level["joined"] for level in period["sponsor_levels"]))
                self.assertTrue(any(level["left"] for level in period["sponsor_levels"]))

                accounts = self.fetch("accounts")
                steps = accounts["steps"]
                self.assertGreater(steps["accounts"], steps["signed_coc"])
                self.assertGreater(steps["accounts"], steps["gave_country"])
                self.assertGreater(accounts["could_apply"], 0)
                for name, countries in accounts["countries"].items():
                    self.assertGreater(len(countries["countries"]), 8, name)
                    self.assertGreater(countries["without_country"], 0, name)

    def test_running_again_or_clearing_leaves_no_second_copy(self) -> None:
        def rows() -> tuple[int, int]:
            return Membership.objects.count(), MembershipRequest.objects.count()

        before = rows()
        call_command("statistics_reset", stdout=io.StringIO())
        seeded = rows()
        call_command("statistics_reset", stdout=io.StringIO())
        self.assertEqual(rows(), seeded)

        call_command("statistics_reset", clear=True, stdout=io.StringIO())
        self.assertEqual(rows(), before)

    @override_settings(ASTRA_E2E_MODE=False, ASTRA_E2E_FAKE_FREEIPA_ENABLED=False)
    def test_command_rejects_runs_outside_fake_freeipa_e2e_mode(self) -> None:
        with self.assertRaisesMessage(CommandError, "ASTRA_E2E_FAKE_FREEIPA_ENABLED"):
            call_command("statistics_reset")
