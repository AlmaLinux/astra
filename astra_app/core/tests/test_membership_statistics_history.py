"""The statistics that come from the membership history: the period and the renewals."""

import datetime
import random
import uuid
from typing import Any
from unittest.mock import patch

from dateutil.relativedelta import relativedelta
from django.db.models import Count
from import_export.exceptions import ImportError

from core.models import Membership, MembershipLog, MembershipRequest, Organization
from core.tests.membership_statistics_case import NOW, StatisticsTestCase, utc


class MembershipHistoryTests(StatisticsTestCase):
    def sums(self, payload: dict[str, Any], key: str) -> int:
        return sum(bucket[key] for bucket in payload["buckets"])

    def test_a_change_of_level_or_type_counts_the_holder_once_at_the_new_one(self) -> None:
        sponsor = self.organization("Acme")
        self.join(sponsor, "silver", "2026-02-03")
        self.join(sponsor, "gold", "2026-04-07")

        payload = self.period(days="365")

        march, april = self.bucket(payload, "2026-03-01"), self.bucket(payload, "2026-04-01")
        self.assertEqual(
            (march["members"]["sponsorship"], march["levels"]), (1, {"platinum": 0, "gold": 0, "silver": 1, "ruby": 0})
        )
        self.assertEqual(
            (april["members"]["sponsorship"], april["levels"]), (1, {"platinum": 0, "gold": 1, "silver": 0, "ruby": 0})
        )
        self.assertEqual((self.sums(payload, "joined"), self.sums(payload, "left")), (1, 0))
        levels = {level["code"]: (level["joined"], level["left"]) for level in payload["sponsor_levels"]}
        self.assertEqual(levels, {"platinum": (0, 0), "gold": (1, 0), "silver": (0, 0), "ruby": (0, 0)})

    def test_a_sponsor_joins_at_the_level_held_at_the_end_of_the_period(self) -> None:
        sponsor = self.organization("Acme")
        self.join(sponsor, "silver", "2026-02-03")
        self.join(sponsor, "gold", "2026-04-07")

        payload = self.period(**{"from": "2026-02-01", "to": "2026-03-31"})

        joined = {level["code"]: level["joined"] for level in payload["sponsor_levels"]}
        self.assertEqual((joined["silver"], joined["gold"]), (1, 0))

    def test_a_sponsor_who_changed_level_and_left_joins_and_leaves_at_the_last_one(self) -> None:
        sponsor = self.organization("Acme")
        self.join(sponsor, "silver", "2026-02-03")
        self.join(sponsor, "gold", "2026-04-07")
        self.terminate(sponsor, "2026-05-05")

        levels = {level["code"]: (level["joined"], level["left"]) for level in self.period()["sponsor_levels"]}

        self.assertEqual((levels["silver"], levels["gold"]), ((0, 0), (1, 1)))

    def test_one_person_with_an_individual_and_a_mirror_membership_is_in_both_groups(self) -> None:
        self.join("ada", "individual", "2026-05-02")
        self.join("ada", "mirror", "2026-05-02")

        june = self.bucket(self.period(), "2026-06-01")

        self.assertEqual(june["members"], {"individual": 1, "mirror": 1, "sponsorship": 0})

    def test_a_held_membership_counts_until_its_request_is_decided(self) -> None:
        for name in ("refused", "renewed"):
            self.join(name, "individual", "2025-03-10")
        refused = self.submit("refused", "individual", "2026-02-20")
        renewed = self.submit("renewed", "individual", "2026-02-20")
        self.reject(refused, "2026-04-10")
        self.approve(renewed, "2026-05-02")

        payload = self.period()

        self.assertEqual(self.bucket(payload, "2026-03-01")["members"]["individual"], 2)
        self.assertEqual(
            (self.bucket(payload, "2026-04-01")["members"]["individual"], self.bucket(payload, "2026-04-01")["left"]),
            (1, 1),
        )
        self.assertEqual(self.bucket(payload, "2026-05-01")["members"]["individual"], 1)
        # The two starts of March 2025 are before the period: nothing since is a new member.
        self.assertEqual((self.sums(payload, "joined"), self.sums(payload, "left")), (0, 1))

    def test_a_membership_ends_by_expiry_the_cleanup_or_termination_and_follows_changed_expiries(self) -> None:
        for name in ("lapsed", "cleaned", "terminated", "shortened", "extended"):
            self.join(name, "individual", "2025-04-10")
        self.set_expiry("shortened", "2026-02-20", "2026-01-15")
        self.set_expiry("extended", "2026-09-30", "2026-01-15")
        self.terminate("terminated", "2026-03-05")
        self.clean_up("cleaned", "2026-04-11")

        payload = self.period()

        left = {bucket["start"]: bucket["left"] for bucket in payload["buckets"] if bucket["left"]}
        self.assertEqual(left, {"2026-02-01": 1, "2026-03-01": 1, "2026-04-01": 2})
        self.assertEqual(self.bucket(payload, "2026-06-01")["members"]["individual"], 1)

    def test_a_deleted_organization_keeps_its_history(self) -> None:
        sponsor = self.organization("Gone")
        self.join(sponsor, "gold", "2026-02-03")
        self.terminate(sponsor, "2026-04-03")
        sponsor.delete()
        self.assertFalse(Organization.objects.exists())

        payload = self.period()

        self.assertEqual(self.bucket(payload, "2026-03-01")["levels"]["gold"], 1)
        self.assertEqual(self.bucket(payload, "2026-04-01")["levels"]["gold"], 0)
        self.assertEqual((self.sums(payload, "joined"), self.sums(payload, "left")), (1, 1))

    def test_the_series_starts_with_the_first_membership(self) -> None:
        self.join("first", "individual", "2026-06-10")

        payload = self.period(days="all")

        self.assertEqual((payload["from"], payload["bucket"]), ("2026-06-10", "day"))
        self.assertEqual(payload["buckets"][0]["members"]["individual"], 1)
        self.assertEqual(self.period(**{"from": "2026-01-01", "to": "2026-06-12"})["from"], "2026-06-10")


class ImportedMembershipTests(StatisticsTestCase):
    def test_imports_are_members_but_neither_joined_nor_requests(self) -> None:
        self.import_members([("ines", "2024-03-01"), ("ivan", "2025-01-15")], "2026-03-12")
        self.import_sponsorship(self.organization("Acme"), "gold", "2024-05-01", "2026-05-20")

        payload = self.period()

        # Since the import, not since the start dates in the files.
        self.assertEqual(payload["from"], "2026-03-12")
        self.assertEqual(payload["buckets"][0]["members"], {"individual": 2, "mirror": 0, "sponsorship": 0})
        self.assertEqual(payload["buckets"][-1]["members"], {"individual": 2, "mirror": 0, "sponsorship": 1})
        self.assertEqual((payload["imported"]["count"], payload["imported"]["months"]), (3, ["2026-03", "2026-05"]))
        for key in ("joined", "left", "received", "decided"):
            self.assertEqual(sum(bucket[key] for bucket in payload["buckets"]), 0, key)
        self.assertEqual(sum(payload["requests"]["outcomes"].values()), 0)
        self.assertEqual(payload["requests"]["decision_time"]["count"], 0)
        renewals = self.renewals()
        self.assertIsNone(renewals["usual_decisions_per_month"])
        self.assertEqual(renewals["received_last_year"], {"requests": 0, "days": 0})

    def test_imported_sponsors_are_also_counted_apart_from_imported_people(self) -> None:
        self.import_members([("ines", "2024-03-01")], "2026-01-12")
        self.import_sponsorship(self.organization("Acme"), "gold", "2024-05-01", "2026-03-20")
        self.import_sponsorship(self.organization("Globex"), "silver", "2024-05-01", "2026-05-20")

        for bounds, everyone, sponsors in (
            (("2026-01-01", "2026-06-15"), (3, ["2026-01", "2026-03", "2026-05"]), (2, ["2026-03", "2026-05"])),
            # Imported people, but no imported sponsor.
            (("2026-01-01", "2026-02-28"), (1, ["2026-01"]), (0, [])),
            (("2026-04-01", "2026-04-30"), (0, []), (0, [])),
        ):
            with self.subTest(bounds=bounds):
                imported = self.period(**{"from": bounds[0], "to": bounds[1]})["imported"]

                self.assertEqual((imported["count"], imported["months"]), everyone)
                self.assertEqual(imported["sponsors"], dict(zip(("count", "months"), sponsors, strict=True)))

    def test_an_own_request_approved_by_an_import_counts_with_the_time_it_really_waited(self) -> None:
        self.submit("olga", "individual", "2026-05-01")
        self.import_members([("olga", "2025-02-01")], "2026-05-09")

        payload = self.period()

        self.assertEqual(
            tuple(sum(bucket[key] for bucket in payload["buckets"]) for key in ("received", "decided", "joined")),
            (1, 1, 1),
        )
        self.assertEqual(payload["imported"]["count"], 0)
        self.assertEqual(payload["requests"]["outcomes"]["approved"], 1)
        self.assertEqual(payload["requests"]["decision_time"]["median_hours"], 8 * 24)

    def test_a_request_a_later_import_gave_a_new_expiry_still_counts(self) -> None:
        request = self.join("rhea", "individual", "2026-04-01")
        with self.on("2026-04-20"), self.freeipa():
            MembershipLog.create_for_expiry_change(
                actor_username="committee",
                membership_type=request.membership_type,
                expires_at=utc("2027-06-30"),
                target_username="rhea",
                membership_request=request,
                import_batch_id=uuid.uuid4(),
            )
        # A later import of the same person also re-dates the membership's start.
        self.import_members([("rhea", "2025-02-01")], "2026-05-09")

        payload = self.period()

        self.assertEqual(payload["from"], "2026-04-01")
        self.assertEqual(
            (sum(bucket["joined"] for bucket in payload["buckets"]), payload["imported"]["count"]), (1, 0)
        )
        self.assertEqual(sum(bucket["received"] for bucket in payload["buckets"]), 1)
        self.assertEqual(payload["requests"]["outcomes"]["approved"], 1)

    def test_a_request_an_import_could_not_approve_waits_but_is_no_figure(self) -> None:
        with patch(
            "core.membership_csv_import.approve_membership_request", side_effect=RuntimeError("FreeIPA refused")
        ), self.assertLogs("core.membership_csv_import", level="ERROR"), self.assertRaises(ImportError):
            self.import_members([("fay", "2025-02-01")], "2026-05-09")
        self.assertTrue(MembershipRequest.objects.filter(requested_username="fay").exists())

        payload = self.period()

        self.assertEqual(sum(bucket["received"] for bucket in payload["buckets"]), 0)
        self.assertEqual(self.today()["waiting_for_committee"]["count"], 1)


class RequestFigureTests(StatisticsTestCase):
    def test_decision_times_leave_out_time_on_hold_and_withdrawn_requests_and_cut_nothing_off(self) -> None:
        # 12 days, of which 5 + 1 on hold.
        twice = self.submit("twice", "individual", "2026-05-01")
        self.hold(twice, "2026-05-03")
        self.answer(twice, "2026-05-08")
        self.hold(twice, "2026-05-10")
        self.answer(twice, "2026-05-11")
        self.approve(twice, "2026-05-13")
        # Rejected while still on hold: 1 day of its own, 10 on hold.
        held = self.submit("held", "individual", "2026-05-01")
        self.hold(held, "2026-05-02")
        self.reject(held, "2026-05-12")
        # 335 days: far past the old 180.
        slow = self.submit("slow", "individual", "2025-07-01")
        self.ignore(slow, "2026-06-01")
        self.withdraw(self.submit("gone", "individual", "2026-05-01"), "2026-05-30")

        requests = self.period()["requests"]

        self.assertEqual(requests["outcomes"], {"approved": 1, "rejected": 1, "ignored": 1, "withdrawn": 1})
        self.assertEqual(
            requests["decision_time"],
            {
                "count": 3,
                "median_hours": 6 * 24,
                "p90_hours": 335 * 24,
                "on_hold_count": 2,
                "on_hold_average_hours": 8 * 24,
            },
        )

    def test_received_and_decided_are_counted_per_bucket_and_decided_includes_withdrawn(self) -> None:
        # Before the period, so that it has month buckets.
        self.join("old", "individual", "2025-01-10")
        self.withdraw(self.submit("one", "individual", "2026-04-28"), "2026-05-02")
        self.approve(self.submit("two", "individual", "2026-05-02"), "2026-05-03")
        self.submit("three", "individual", "2026-05-20")

        payload = self.period()

        counts = {b["start"]: (b["received"], b["decided"]) for b in payload["buckets"] if b["received"] or b["decided"]}
        self.assertEqual(counts, {"2026-04-01": (1, 0), "2026-05-01": (2, 2)})
        self.assertEqual(sum(payload["requests"]["outcomes"].values()), 2)

    def test_the_usual_number_of_decisions_is_the_median_of_the_complete_months(self) -> None:
        def decide(month: str, count: int) -> None:
            for index in range(count):
                self.join(f"m{month}-{index}", "individual", f"2026-{month}-05")

        decide("02", 1)
        decide("03", 3)
        self.assertIsNotNone(self.renewals()["received_last_year"])
        decide("04", 2)
        self.import_members([("imported", "2025-01-01")], "2026-04-09")
        for index in range(5):
            self.grant(f"hand{index}", "individual", "2026-05-04")
        # June is not over, and nobody asked in May: the median of 1, 3, 2 and 0, rounded up.
        decide("06", 7)

        renewals = self.renewals()

        self.assertEqual(renewals["usual_decisions_per_month"], 2)
        # Since the first real request, February 5, up to today.
        self.assertEqual(renewals["received_last_year"], {"requests": 13, "days": 131})

    def test_two_complete_months_are_too_few_for_a_usual_number(self) -> None:
        self.join("early", "individual", "2026-04-05")

        self.assertIsNone(self.renewals()["usual_decisions_per_month"])


class RenewalTests(StatisticsTestCase):
    def months(self, payload: dict[str, Any]) -> dict[str, tuple[int, int, int, int]]:
        return {
            row["month"]: (row["renewed"], row["ended"], row["asked"], row["not_yet"])
            for row in payload["months"]
            if row["renewed"] or row["ended"] or row["asked"] or row["not_yet"]
        }

    def test_each_month_splits_the_terms_that_run_out_in_it(self) -> None:
        self.join("ended", "individual", "2025-04-10")
        self.join("early", "individual", "2025-04-12")
        self.join("late", "individual", "2025-04-15")
        self.join("back", "individual", "2025-05-05")
        self.join("waits", "individual", "2025-05-10")
        self.join("ahead", "individual", "2025-07-01")
        self.join("asks", "individual", "2025-07-02")
        self.join("stopped", "individual", "2025-06-20")
        self.approve(self.submit("early", "individual", "2026-02-01"), "2026-02-20")
        late = self.submit("late", "individual", "2026-04-01")
        self.clean_up("back", "2026-05-06")
        self.join("back", "individual", "2026-06-03")
        self.submit("waits", "individual", "2026-05-01")
        self.approve(late, "2026-05-20")
        self.submit("asks", "individual", "2026-06-01")
        self.terminate("stopped", "2026-03-01")
        # Another level more than 90 days before the end: August no longer has this end.
        moved = self.organization("Moved")
        self.join(moved, "gold", "2025-08-01")
        self.join(moved, "silver", "2026-04-05")
        # Another level within the last 90 days is a renewal.
        renewed = self.organization("Renewed")
        self.join(renewed, "gold", "2025-07-10")
        self.join(renewed, "silver", "2026-05-01")

        payload = self.renewals()

        self.assertEqual([row["month"] for row in payload["months"]][::11], ["2026-04", "2027-03"])
        self.assertEqual(
            self.months(payload),
            {
                "2026-04": (2, 1, 0, 0),
                "2026-05": (0, 1, 1, 0),
                "2026-07": (1, 0, 1, 1),
            },
        )
        self.assertEqual(
            payload["ran_out"], {"renewed": 2, "ended": 2, "asked": 1, "asked_months": ["2026-05"]}
        )
        self.assertEqual(payload["expiring_soon_days"], 90)

    def test_the_first_month_is_three_before_the_current_one_at_the_earliest(self) -> None:
        self.join("old", "individual", "2024-01-10")

        payload = self.renewals()

        self.assertEqual(payload["months"][0]["month"], "2026-03")


class LastPointTests(StatisticsTestCase):
    def assert_last_point_is_today(self) -> None:
        active = dict(
            Membership.objects.active()
            .values_list("membership_type__category_id")
            .annotate(count=Count("pk"))
            .order_by()
        )
        expected = {name: active.get(name, 0) for name in ("individual", "mirror", "sponsorship")}
        levels = dict(
            Membership.objects.active()
            .filter(membership_type__category_id="sponsorship")
            .values_list("membership_type_id")
            .annotate(count=Count("pk"))
            .order_by()
        )
        last = self.period(days="90")["buckets"][-1]
        self.assertEqual(last["members"], expected)
        self.assertEqual({code: count for code, count in last["levels"].items() if count}, levels)
        self.assertEqual(self.today()["members"]["total"], sum(expected.values()))

    def live_random_lives(self) -> None:
        """Two years of random memberships through the real workflow, imports and admin grants
        included; many things happen at midnight on the first of a month."""
        chooser = random.Random(257)
        organizations = [self.organization(f"Org{index}") for index in range(6)]
        holders: list[tuple[str | Organization, list[str]]] = [
            *((f"person{index}", ["individual"]) for index in range(10)),
            *((f"mirror{index}", ["mirror"]) for index in range(4)),
            *((organization, ["gold", "silver", "platinum"]) for organization in organizations),
        ]
        for holder, codes in holders:
            day = utc("2024-06-01")
            waiting: MembershipRequest | None = None
            while True:
                day = (day + datetime.timedelta(days=chooser.randint(20, 200))).replace(hour=12)
                if chooser.random() < 0.4:
                    day = (day.replace(day=1) + relativedelta(months=1)).replace(hour=0)
                if day >= NOW:
                    break
                today = day.strftime("%Y-%m-%dT%H:%M")
                held = Membership.objects.filter(
                    **(
                        {"target_organization": holder}
                        if isinstance(holder, Organization)
                        else {"target_username": holder}
                    )
                ).first()
                if waiting is not None:
                    chooser.choice((self.approve, self.reject, self.ignore))(waiting, today)
                    waiting = None
                    continue
                actions = ["ask", "join"]
                if held is None:
                    actions += ["grant"]
                    if codes == ["individual"]:
                        actions += ["import"]
                if held is not None:
                    if held.expires_at <= day:
                        # A request sent after the end holds the row: the case where the row wins.
                        actions.remove("ask")
                    actions += ["expiry"]
                    if held.expires_at > day:
                        actions += ["terminate"]
                    else:
                        actions += ["clean_up"]
                match chooser.choice(actions):
                    case "ask":
                        waiting = self.submit(holder, chooser.choice(codes), today)
                    case "join":
                        self.join(holder, chooser.choice(codes), today)
                    case "grant":
                        self.grant(holder, chooser.choice(codes), today)
                    case "import":
                        assert isinstance(holder, str)
                        self.import_members([(holder, day.date().isoformat())], today)
                    case "expiry":
                        later = day + datetime.timedelta(days=chooser.randint(1, 400))
                        self.set_expiry(holder, later.strftime("%Y-%m-%dT%H:%M"), today)
                    case "terminate":
                        self.terminate(holder, today)
                    case "clean_up":
                        self.clean_up(holder, today)
        self.assertGreater(Membership.objects.active().count(), 3)

    def test_the_last_point_is_what_is_in_force_for_mixed_histories(self) -> None:
        """The replay alone must agree with `active()`."""
        self.live_random_lives()

        with self.assertNoLogs("core.membership_history", level="WARNING"):
            self.assert_last_point_is_today()

    def assert_changes_add_up(self, *, days: str, without_row: int = 0) -> None:
        """From each bucket to the next, all members change by joined - left + imported.

        The last bucket also drops the *without_row* memberships, which are still open in the history
        with no row: they stop counting now, and they did not leave.
        """
        payload = self.period(days=days)
        buckets = payload["buckets"]
        starts = [datetime.date.fromisoformat(bucket["start"]) for bucket in buckets]
        ends = [start - datetime.timedelta(days=1) for start in starts[1:]] + [NOW.date()]
        for index in range(1, len(buckets)):
            previous, bucket = buckets[index - 1], buckets[index]
            imported = self.period(**{"from": bucket["start"], "to": ends[index].isoformat()})["imported"]["count"]
            expected = bucket["joined"] - bucket["left"] + imported
            if index == len(buckets) - 1:
                expected -= without_row
            with self.subTest(days=days, bucket=bucket["start"]):
                self.assertEqual(sum(bucket["members"].values()) - sum(previous["members"].values()), expected)

    def test_each_buckets_change_is_joined_minus_left_plus_imported(self) -> None:
        self.live_random_lives()

        self.assert_changes_add_up(days="all")
        self.assert_changes_add_up(days="90")

        Membership.objects.active().filter(created_at__lt=utc("2026-03-01")).earliest("created_at").delete()
        with self.assertLogs("core.membership_history", level="WARNING"):
            self.assert_changes_add_up(days="all", without_row=1)

    def test_a_membership_granted_by_hand_is_joined_but_in_no_request_figure(self) -> None:
        self.grant("gina", "individual", "2026-04-06")
        self.grant(self.organization("Acme"), "gold", "2026-05-04")

        with self.assertNoLogs("core.membership_history", level="WARNING"):
            self.assert_last_point_is_today()
        self.assert_changes_add_up(days="all")

        payload = self.period()
        self.assertEqual(sum(bucket["joined"] for bucket in payload["buckets"]), 2)
        self.assertEqual(payload["imported"]["count"], 0)
        for key in ("received", "decided"):
            self.assertEqual(sum(bucket[key] for bucket in payload["buckets"]), 0, key)
        self.assertEqual(sum(payload["requests"]["outcomes"].values()), 0)
        decision_time = payload["requests"]["decision_time"]
        self.assertEqual((decision_time["count"], decision_time["on_hold_count"]), (0, 0))
        self.assertEqual(self.renewals()["received_last_year"], {"requests": 0, "days": 0})

    def test_a_row_the_log_does_not_know_starts_no_earlier_than_the_last_term_ended(self) -> None:
        self.join("back", "individual", "2026-02-03")
        self.terminate("back", "2026-04-05")
        Membership.objects.create(
            target_username="back",
            membership_type_id="individual",
            expires_at=utc("2027-01-01"),
            created_at=utc("2026-02-03"),
        )

        with self.assertLogs("core.membership_history", level="WARNING"):
            payload = self.period()

        self.assertEqual({bucket["members"]["individual"] for bucket in payload["buckets"]}, {1})

    def test_the_row_wins_where_the_history_disagrees(self) -> None:
        self.join("norow", "individual", "2026-02-01")
        self.join("kept", "individual", "2026-02-01")
        # A row deleted without a log, and a row no log knows.
        Membership.objects.filter(target_username="norow").delete()
        Membership.objects.create(
            target_username=self.account("nolog"),
            membership_type_id="individual",
            expires_at=utc("2027-01-01"),
            created_at=utc("2026-03-01"),
        )

        with self.assertLogs("core.membership_history", level="WARNING") as logs:
            self.assert_last_point_is_today()
        self.assertNotIn("norow", "".join(logs.output))

        payload = self.period()
        # Neither counted now nor as having left.
        self.assertEqual(sum(bucket["left"] for bucket in payload["buckets"]), 0)
        self.assertEqual(self.bucket(payload, "2026-02-01")["members"]["individual"], 2)
        self.assertEqual(self.bucket(payload, "2026-03-01")["joined"], 1)
        self.assertEqual(self.bucket(payload, "2026-06-01")["members"]["individual"], 2)

    def test_a_request_filed_after_the_end_holds_the_row_without_a_new_join(self) -> None:
        self.join("after", "individual", "2025-05-01")
        self.submit("after", "individual", "2026-05-10")

        with self.assertLogs("core.membership_history", level="WARNING"):
            self.assert_last_point_is_today()

        payload = self.period()
        self.assertEqual(sum(bucket["joined"] + bucket["left"] for bucket in payload["buckets"]), 0)
        may = self.renewals()["months"][0]
        self.assertEqual((may["month"], may["asked"], may["ended"]), ("2026-05", 1, 0))


class PeriodTests(StatisticsTestCase):
    def starts(self, **params: str) -> tuple[str, str, str, list[str]]:
        payload = self.period(**params)
        return payload["from"], payload["to"], payload["bucket"], [bucket["start"] for bucket in payload["buckets"]]

    def test_the_presets_and_the_bucket_sizes_with_cut_edges(self) -> None:
        self.join("first", "individual", "2024-11-20")

        start, end, bucket, starts = self.starts()
        self.assertEqual((start, end, bucket, len(starts)), ("2025-07-01", "2026-06-15", "month", 12))
        start, end, bucket, starts = self.starts(days="90")
        # March 18 is a Wednesday; weeks start on Mondays.
        self.assertEqual((start, end, bucket), ("2026-03-18", "2026-06-15", "week"))
        self.assertEqual((starts[:3], starts[-1]), (["2026-03-18", "2026-03-23", "2026-03-30"], "2026-06-15"))
        start, _end, bucket, starts = self.starts(days="all")
        self.assertEqual((start, bucket, starts[:2]), ("2024-11-20", "month", ["2024-11-20", "2024-12-01"]))

        custom = {"from": "2026-05-16", "to": "2026-06-15"}
        self.assertEqual((self.starts(**custom)[2], len(self.starts(**custom)[3])), ("day", 31))
        self.assertEqual(self.starts(**{"from": "2026-05-15", "to": "2026-06-15"})[2], "week")
        self.assertEqual(self.starts(**{"from": "2026-02-16", "to": "2026-06-15"})[2], "week")
        self.assertEqual(self.starts(**{"from": "2026-02-15", "to": "2026-06-15"})[2], "month")
        self.assertEqual(self.starts(**{"from": "2026-06-15", "to": "2026-06-15"})[3], ["2026-06-15"])

    def test_a_past_period_ends_at_the_end_of_its_last_day(self) -> None:
        self.join("inside", "individual", "2026-03-31")
        self.join("outside", "individual", "2026-04-01")

        payload = self.period(**{"from": "2026-03-31", "to": "2026-03-31"})

        self.assertEqual(payload["buckets"][0]["members"]["individual"], 1)
        self.assertEqual(payload["buckets"][0]["joined"], 1)

    def test_midnight_belongs_to_the_bucket_that_begins_then(self) -> None:
        self.join("stays", "individual", "2026-01-10")
        self.join("goes", "individual", "2026-02-03")
        self.terminate("goes", "2026-05-01T00:00")
        self.join("first", "individual", "2026-05-01T00:00")
        self.join("second", "individual", "2026-05-01T00:00")

        payload = self.period()

        april, may = self.bucket(payload, "2026-04-01"), self.bucket(payload, "2026-05-01")
        self.assertEqual((april["members"]["individual"], april["joined"], april["left"]), (2, 0, 0))
        self.assertEqual((may["members"]["individual"], may["joined"], may["left"]), (3, 2, 1))
        past = self.period(**{"from": "2026-04-30", "to": "2026-04-30"})
        self.assertEqual(past["buckets"][0]["members"]["individual"], 2)

    def test_wrong_parameters_are_refused(self) -> None:
        for params in (
            {"days": "30"},
            {"days": "180"},
            {"days": ""},
            {"days": "365", "from": "2026-01-01", "to": "2026-02-01"},
            {"from": "2026-01-01"},
            {"to": "2026-01-01"},
            {"from": "2026-13-01", "to": "2026-12-01"},
            {"from": "20260101", "to": "2026-02-01"},
            {"from": "2026-W01-1", "to": "2026-02-01"},
            {"from": "2026-02-02", "to": "2026-02-01"},
            {"from": "2026-06-01", "to": "2026-06-16"},
        ):
            with self.subTest(params=params), self.freeipa():
                response = self.client.get("/api/v1/stats/membership/period", params)
                self.assertEqual(response.status_code, 400)
                self.assertFalse(response.json()["ok"])

    def test_today_is_the_day_the_period_accepts_also_just_after_midnight(self) -> None:
        def at(moment: str) -> tuple[str, int]:
            """The day the picker is given, and the answer to a period ending on June 16."""
            with patch("django.utils.timezone.now", return_value=datetime.datetime.fromisoformat(moment)):
                today = self.get("api-stats-membership-renewals")["today"]
                with self.freeipa():
                    response = self.client.get(
                        "/api/v1/stats/membership/period", {"from": "2026-06-01", "to": "2026-06-16"}
                    )
            return today, response.status_code

        # The second request comes while the first one's figures are still cached.
        self.assertEqual(at("2026-06-15T23:59:00+00:00"), ("2026-06-15", 400))
        self.assertEqual(at("2026-06-16T00:01:00+00:00"), ("2026-06-16", 200))

    def test_two_periods_get_their_own_answers(self) -> None:
        self.join("first", "individual", "2025-01-01")

        with self.freeipa():
            first = self.client.get("/api/v1/stats/membership/period", {"days": "90"}).json()
            second = self.client.get("/api/v1/stats/membership/period", {"days": "365"}).json()

        self.assertNotEqual(first["from"], second["from"])
