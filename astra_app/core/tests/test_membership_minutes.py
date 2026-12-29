import datetime

from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.freeipa.user import FreeIPAUser
from core.membership_minutes import build_minutes_data
from core.membership_request_workflow import put_membership_request_on_hold
from core.models import (
    MembershipLog,
    MembershipRequest,
    MembershipType,
    MembershipTypeCategory,
)
from core.permissions import ASTRA_VIEW_MEMBERSHIP
from core.tests.utils_test_data import FAR_FUTURE, grant_permission, login_as_freeipa, patch_freeipa_users
from core.views_membership.minutes import (
    MEMBERSHIP_MINUTES_MAX_RANGE_DAYS,
    _parse_membership_minutes_range,
)

UTC = datetime.UTC


def _dt(year: int, month: int, day: int, hour: int = 12) -> datetime.datetime:
    return datetime.datetime(year, month, day, hour, tzinfo=UTC)


class MembershipMinutesTestBase(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        specs = [
            ("individual", True, False, 0, [("individual", "Individual")]),
            ("mirror", False, True, 1, [("mirror", "Mirror")]),
            (
                "sponsorship",
                False,
                True,
                2,
                [("gold", "Gold Sponsor"), ("platinum", "Platinum Sponsor")],
            ),
        ]
        cls.types: dict[str, MembershipType] = {}
        for category_id, is_individual, is_organization, sort_order, types in specs:
            MembershipTypeCategory.objects.update_or_create(
                pk=category_id,
                defaults={
                    "is_individual": is_individual,
                    "is_organization": is_organization,
                    "sort_order": sort_order,
                },
            )
            for code, name in types:
                membership_type, _ = MembershipType.objects.update_or_create(
                    code=code,
                    defaults={
                        "name": name,
                        "group_cn": f"almalinux-{code}",
                        "category_id": category_id,
                        "sort_order": 0,
                        "enabled": True,
                    },
                )
                cls.types[code] = membership_type

    def _make_request(
        self,
        *,
        username: str,
        type_code: str,
        requested_at: datetime.datetime,
        decided_at: datetime.datetime | None = None,
        status: str = MembershipRequest.Status.pending,
    ) -> MembershipRequest:
        membership_request = MembershipRequest.objects.create(
            requested_username=username,
            membership_type=self.types[type_code],
            status=status,
            decided_at=decided_at,
        )
        MembershipRequest.objects.filter(pk=membership_request.pk).update(requested_at=requested_at)
        membership_request.refresh_from_db()
        return membership_request

    def _log(
        self,
        *,
        membership_request: MembershipRequest,
        action: str,
        created_at: datetime.datetime,
        rejection_reason: str = "",
    ) -> MembershipLog:
        log = MembershipLog.objects.create(
            actor_username="reviewer",
            target_username=membership_request.requested_username,
            membership_type=membership_request.membership_type,
            membership_request=membership_request,
            action=action,
            # Term actions require an expiry; the minutes never show it.
            expires_at=FAR_FUTURE,
            rejection_reason=rejection_reason,
        )
        MembershipLog.objects.filter(pk=log.pk).update(created_at=created_at)
        return log


class BuildMinutesDataTests(MembershipMinutesTestBase):
    def test_reproduces_example_shape(self) -> None:
        start = datetime.date(2026, 10, 25)
        end = datetime.date(2026, 11, 18)

        # Two individuals declined during the window.
        r_declined_a = self._make_request(
            username="alice", type_code="individual", requested_at=_dt(2026, 10, 26),
            decided_at=_dt(2026, 10, 30), status=MembershipRequest.Status.rejected,
        )
        self._log(membership_request=r_declined_a, action=MembershipLog.Action.requested, created_at=_dt(2026, 10, 26))
        self._log(
            membership_request=r_declined_a, action=MembershipLog.Action.rejected,
            created_at=_dt(2026, 10, 30), rejection_reason="Reason 282",
        )

        r_declined_b = self._make_request(
            username="bob", type_code="individual", requested_at=_dt(2026, 11, 1),
            decided_at=_dt(2026, 11, 5), status=MembershipRequest.Status.rejected,
        )
        self._log(membership_request=r_declined_b, action=MembershipLog.Action.requested, created_at=_dt(2026, 11, 1))
        self._log(
            membership_request=r_declined_b, action=MembershipLog.Action.rejected,
            created_at=_dt(2026, 11, 5), rejection_reason="Reason 342",
        )

        # One individual accepted.
        r_accepted_ind = self._make_request(
            username="carol", type_code="individual", requested_at=_dt(2026, 10, 27),
            decided_at=_dt(2026, 10, 28), status=MembershipRequest.Status.approved,
        )
        self._log(membership_request=r_accepted_ind, action=MembershipLog.Action.requested, created_at=_dt(2026, 10, 27))
        self._log(membership_request=r_accepted_ind, action=MembershipLog.Action.approved, created_at=_dt(2026, 10, 28))

        # One mirror put on hold (RFI) within the window.
        r_mirror_rfi = self._make_request(
            username="dave", type_code="mirror", requested_at=_dt(2026, 10, 29),
            status=MembershipRequest.Status.on_hold,
        )
        self._log(membership_request=r_mirror_rfi, action=MembershipLog.Action.requested, created_at=_dt(2026, 10, 29))
        self._log(
            membership_request=r_mirror_rfi, action=MembershipLog.Action.on_hold,
            created_at=_dt(2026, 10, 31), rejection_reason="RFI mirror",
        )

        # One sponsor requested BEFORE the window (earlier pending), RFI in window.
        r_sponsor_rfi = self._make_request(
            username="eve", type_code="gold", requested_at=_dt(2026, 10, 1),
            status=MembershipRequest.Status.on_hold,
        )
        self._log(membership_request=r_sponsor_rfi, action=MembershipLog.Action.requested, created_at=_dt(2026, 10, 1))
        self._log(
            membership_request=r_sponsor_rfi, action=MembershipLog.Action.on_hold,
            created_at=_dt(2026, 10, 26), rejection_reason="RFI sponsor",
        )

        # One sponsor accepted within the window.
        r_sponsor_accepted = self._make_request(
            username="frank", type_code="platinum", requested_at=_dt(2026, 11, 2),
            decided_at=_dt(2026, 11, 6), status=MembershipRequest.Status.approved,
        )
        self._log(membership_request=r_sponsor_accepted, action=MembershipLog.Action.requested, created_at=_dt(2026, 11, 2))
        self._log(membership_request=r_sponsor_accepted, action=MembershipLog.Action.approved, created_at=_dt(2026, 11, 6))

        data = build_minutes_data(start, end)

        self.assertEqual(data["summary"], {
            "received_or_updated": 5,
            "earlier_pending": 1,
            "rfi": 2,
            "declined": 2,
            "accepted": 2,
            "pending": 0,
        })

        categories = {category["code"]: category for category in data["categories"]}
        self.assertEqual([c["code"] for c in data["categories"]], ["individual", "mirror", "sponsorship"])

        individual = categories["individual"]
        self.assertEqual(individual["rfi"], [])
        self.assertEqual([r["id"] for r in individual["declined"]], [r_declined_a.pk, r_declined_b.pk])
        self.assertEqual(individual["declined"][0]["reason"], "Reason 282")
        self.assertEqual([r["id"] for r in individual["accepted"]], [r_accepted_ind.pk])

        mirror = categories["mirror"]
        self.assertEqual([r["id"] for r in mirror["rfi"]], [r_mirror_rfi.pk])
        self.assertEqual(mirror["rfi"][0]["reason"], "RFI mirror")

        sponsorship = categories["sponsorship"]
        self.assertEqual([r["id"] for r in sponsorship["rfi"]], [r_sponsor_rfi.pk])
        self.assertEqual(sponsorship["rfi"][0]["membership_type_name"], "Gold Sponsor")
        self.assertEqual([r["id"] for r in sponsorship["accepted"]], [r_sponsor_accepted.pk])
        self.assertEqual(sponsorship["accepted"][0]["membership_type_name"], "Platinum Sponsor")
        # Data only: the page links each request from the shell's absolute URL template.
        self.assertNotIn("url", sponsorship["accepted"][0])

    def test_earlier_pending_still_pending_counts_but_not_listed(self) -> None:
        start = datetime.date(2026, 6, 1)
        end = datetime.date(2026, 6, 30)

        req = self._make_request(
            username="grace", type_code="individual", requested_at=_dt(2026, 5, 1),
            status=MembershipRequest.Status.pending,
        )
        self._log(membership_request=req, action=MembershipLog.Action.requested, created_at=_dt(2026, 5, 1))

        data = build_minutes_data(start, end)
        self.assertEqual(data["summary"]["earlier_pending"], 1)
        self.assertEqual(data["summary"]["received_or_updated"], 0)
        self.assertEqual(data["summary"]["pending"], 1)
        for category in data["categories"]:
            self.assertEqual(category["rfi"], [])
            self.assertEqual(category["declined"], [])
            self.assertEqual(category["accepted"], [])

    def test_categories_an_administrator_added_are_listed_last_when_they_have_something_to_list(self) -> None:
        for sort_order, code in enumerate(("press", "academic", "unused"), start=-3):
            category = MembershipTypeCategory.objects.create(pk=code, is_individual=True, sort_order=sort_order)
            self.types[code] = MembershipType.objects.create(code=code, name=code.title(), category=category)
        listed_ids = {}
        for code, action in (
            ("academic", MembershipLog.Action.rejected),
            ("press", MembershipLog.Action.approved),
            # Still pending, so counted but listed nowhere, as in every category.
            ("unused", MembershipLog.Action.resubmitted),
        ):
            request = self._make_request(username=f"user-{code}", type_code=code, requested_at=_dt(2026, 6, 2))
            self._log(membership_request=request, action=MembershipLog.Action.requested, created_at=_dt(2026, 6, 2))
            self._log(membership_request=request, action=action, created_at=_dt(2026, 6, 3))
            listed_ids[code] = request.pk

        data = build_minutes_data(datetime.date(2026, 6, 1), datetime.date(2026, 6, 30))

        self.assertEqual(
            [category["code"] for category in data["categories"]],
            ["individual", "mirror", "sponsorship", "press", "academic"],
        )
        press, academic = data["categories"][3:]
        self.assertEqual([record["id"] for record in press["accepted"]], [listed_ids["press"]])
        self.assertEqual([record["id"] for record in academic["declined"]], [listed_ids["academic"]])
        self.assertEqual(data["summary"]["pending"], 1)

    def test_ignored_request_excluded_from_scope(self) -> None:
        start = datetime.date(2026, 6, 1)
        end = datetime.date(2026, 6, 30)

        req = self._make_request(
            username="ivan", type_code="individual", requested_at=_dt(2026, 6, 2),
            decided_at=_dt(2026, 6, 3), status=MembershipRequest.Status.ignored,
        )
        self._log(membership_request=req, action=MembershipLog.Action.requested, created_at=_dt(2026, 6, 2))
        self._log(membership_request=req, action=MembershipLog.Action.ignored, created_at=_dt(2026, 6, 3))

        data = build_minutes_data(start, end)
        self.assertEqual(data["summary"]["received_or_updated"], 0)
        self.assertEqual(data["summary"]["accepted"], 0)

    def test_window_boundaries_are_inclusive(self) -> None:
        start = datetime.date(2026, 6, 10)
        end = datetime.date(2026, 6, 20)

        on_start = self._make_request(
            username="judy", type_code="individual", requested_at=_dt(2026, 6, 10, 0),
            decided_at=_dt(2026, 6, 10, 0), status=MembershipRequest.Status.approved,
        )
        self._log(membership_request=on_start, action=MembershipLog.Action.requested, created_at=_dt(2026, 6, 10, 0))
        self._log(membership_request=on_start, action=MembershipLog.Action.approved, created_at=_dt(2026, 6, 10, 0))

        on_end = self._make_request(
            username="ken", type_code="individual", requested_at=_dt(2026, 6, 20, 23),
            decided_at=_dt(2026, 6, 20, 23), status=MembershipRequest.Status.approved,
        )
        self._log(membership_request=on_end, action=MembershipLog.Action.requested, created_at=_dt(2026, 6, 20, 23))
        self._log(membership_request=on_end, action=MembershipLog.Action.approved, created_at=_dt(2026, 6, 20, 23))

        before = self._make_request(
            username="leo", type_code="individual", requested_at=_dt(2026, 6, 9, 23),
            decided_at=_dt(2026, 6, 9, 23), status=MembershipRequest.Status.approved,
        )
        self._log(membership_request=before, action=MembershipLog.Action.requested, created_at=_dt(2026, 6, 9, 23))
        self._log(membership_request=before, action=MembershipLog.Action.approved, created_at=_dt(2026, 6, 9, 23))

        data = build_minutes_data(start, end)
        self.assertEqual(data["summary"]["received_or_updated"], 2)
        self.assertEqual(data["summary"]["accepted"], 2)


    def test_a_request_decided_before_the_window_is_not_brought_back_by_a_later_term_change(self) -> None:
        decided = self._make_request(
            username="nina", type_code="individual", requested_at=_dt(2026, 5, 1),
            decided_at=_dt(2026, 5, 2), status=MembershipRequest.Status.approved,
        )
        self._log(membership_request=decided, action=MembershipLog.Action.requested, created_at=_dt(2026, 5, 1))
        self._log(membership_request=decided, action=MembershipLog.Action.approved, created_at=_dt(2026, 5, 2))
        self._log(membership_request=decided, action=MembershipLog.Action.expiry_changed, created_at=_dt(2026, 6, 5))

        data = build_minutes_data(datetime.date(2026, 6, 1), datetime.date(2026, 6, 30))

        self.assertEqual(set(data["summary"].values()), {0})


class MembershipMinutesApiTests(MembershipMinutesTestBase):
    def test_the_api_answers_a_valid_range_and_says_what_is_wrong_with_another(self) -> None:
        grant_permission("reviewer", ASTRA_VIEW_MEMBERSHIP)
        login_as_freeipa(self.client, "reviewer")
        today = timezone.localdate()
        url = reverse("api-membership-minutes")
        cases = (
            (("", "2026-01-01"), "Both start and end dates are required."),
            (("January", "2026-01-31"), "Dates must be in YYYY-MM-DD format."),
            (("2026-02-01", "2026-01-31"), "Start date must not be after end date."),
        )

        with patch_freeipa_users(FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": []})):
            for (start, end), error in cases:
                with self.subTest(error=error):
                    response = self.client.get(url, {"start": start, "end": end})

                    self.assertEqual((response.status_code, response.json()["error"]), (400, error))

            response = self.client.get(url, {"start": today.isoformat(), "end": today.isoformat()})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["start"], today.isoformat())
        self.assertEqual(set(response.json()["summary"].values()), {0})


class PutOnHoldPersistsRfiReasonTests(MembershipMinutesTestBase):
    def test_on_hold_log_stores_rfi_message(self) -> None:
        req = self._make_request(
            username="mallory", type_code="individual", requested_at=_dt(2026, 3, 1),
            status=MembershipRequest.Status.pending,
        )

        mallory = FreeIPAUser("mallory", {"uid": ["mallory"], "mail": ["mallory@example.com"]})
        with patch_freeipa_users(mallory):
            log, error = put_membership_request_on_hold(
                membership_request=req,
                actor_username="reviewer",
                rfi_message="Please send your GPG key.",
                send_rfi_email=False,
                application_url="https://example.test/app/",
            )

        self.assertIsNone(error)
        self.assertEqual(log.action, MembershipLog.Action.on_hold)
        self.assertEqual(log.rejection_reason, "Please send your GPG key.")


class ParseMembershipMinutesRangeTests(TestCase):
    def _parse(self, start: str, end: str) -> tuple[datetime.date, datetime.date]:
        request = RequestFactory().get("/membership/minutes/data/", {"start": start, "end": end})
        return _parse_membership_minutes_range(request)

    def test_valid_range(self) -> None:
        today = timezone.localdate()
        start = (today - datetime.timedelta(days=10)).isoformat()
        parsed_start, parsed_end = self._parse(start, today.isoformat())
        self.assertEqual(parsed_end, today)

    def test_rejects_future_end_date(self) -> None:
        today = timezone.localdate()
        tomorrow = (today + datetime.timedelta(days=1)).isoformat()
        with self.assertRaises(ValueError) as ctx:
            self._parse(today.isoformat(), tomorrow)
        self.assertIn("future", str(ctx.exception).lower())

    def test_range_too_large_message_includes_cap(self) -> None:
        today = timezone.localdate()
        start = (today - datetime.timedelta(days=MEMBERSHIP_MINUTES_MAX_RANGE_DAYS + 1)).isoformat()
        with self.assertRaises(ValueError) as ctx:
            self._parse(start, today.isoformat())
        self.assertIn(str(MEMBERSHIP_MINUTES_MAX_RANGE_DAYS), str(ctx.exception))

    def test_requires_both_dates(self) -> None:
        with self.assertRaises(ValueError):
            self._parse("", "2026-01-01")


class MembershipMinutesPageTests(TestCase):
    @override_settings(PUBLIC_BASE_URL="https://accounts.example/")
    def test_shell_points_at_the_api_and_links_requests_absolutely(self) -> None:
        # The minutes are pasted into documents, so request links must be absolute public URLs.
        grant_permission("reviewer", ASTRA_VIEW_MEMBERSHIP)
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": []})

        with patch_freeipa_users(reviewer):
            response = self.client.get(reverse("membership-minutes"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'data-membership-minutes-api-url="{reverse("api-membership-minutes")}"')
        self.assertContains(
            response,
            'data-membership-minutes-request-url-template="https://accounts.example/membership/request/__request_id__/"',
        )
