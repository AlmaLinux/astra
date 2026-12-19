import datetime
from unittest.mock import patch

from django.conf import settings
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.freeipa.user import FreeIPAUser
from core.models import Membership, MembershipLog, MembershipRequest, Note, Organization
from core.permissions import (
    ASTRA_ADD_MEMBERSHIP,
    ASTRA_CHANGE_MEMBERSHIP,
    ASTRA_DELETE_MEMBERSHIP,
    ASTRA_VIEW_MEMBERSHIP,
)
from core.tests.test_membership_dues import MembershipDuesTestMixin
from core.tests.utils_test_data import grant_permission, login_as_freeipa, patch_freeipa_users

# Inside the allowed range (two terms from today), beyond the 30-day memberships these tests create.
NEW_EXPIRY = timezone.now().astimezone(datetime.UTC).date() + datetime.timedelta(days=400)


class MembershipDuesViewTests(MembershipDuesTestMixin, TestCase):
    def setUp(self) -> None:
        super().setUp()
        cache.clear()
        for username, permissions in (
            ("committee", (ASTRA_ADD_MEMBERSHIP, ASTRA_CHANGE_MEMBERSHIP, ASTRA_DELETE_MEMBERSHIP, ASTRA_VIEW_MEMBERSHIP)),
            ("reviewer", (ASTRA_ADD_MEMBERSHIP, ASTRA_VIEW_MEMBERSHIP)),
        ):
            for permission in permissions:
                grant_permission(username, permission)
        self.enterContext(
            patch_freeipa_users(
                *(
                    FreeIPAUser(username, {"uid": [username], "mail": [f"{username}@example.com"], "memberof_group": []})
                    for username in ("committee", "reviewer", "rep1", "rep2")
                )
            )
        )

    def _membership(self) -> Membership:
        return Membership.objects.get(target_organization=self.organization)

    def _save(self, **data):
        """Submit the manage membership dialog, by default keeping the current expiration date."""
        data.setdefault("expires_on", f"{self._membership().expires_at.astimezone(datetime.UTC):%Y-%m-%d}")
        return self.client.post(
            reverse("api-membership-update", args=[self._membership().pk]),
            data=data,
        )

    def _logs(self, action: MembershipLog.Action) -> int:
        return MembershipLog.objects.filter(action=action, actor_username="committee").count()

    def test_committee_sets_dues_from_the_manage_membership_dialog(self) -> None:
        membership = self._active_gold()
        login_as_freeipa(self.client, "committee")

        response = self._save(dues_usd="0", dues_reason="Hosts our CI runners")

        self.assertEqual(response.json(), {"ok": True, "changed": True})
        self.assertEqual(self._membership().dues_usd, 0)
        self.assertEqual(self._membership().expires_at, membership.expires_at)
        self.assertEqual(self._logs(MembershipLog.Action.dues_changed), 1)
        self.assertEqual(self._logs(MembershipLog.Action.expiry_changed), 0)

    def test_an_empty_amount_restores_the_standard_price(self) -> None:
        self._active_gold(dues_usd=5000)
        login_as_freeipa(self.client, "committee")

        response = self._save(dues_usd="", dues_reason="In-kind agreement ended")

        self.assertEqual(response.json(), {"ok": True, "changed": True})
        self.assertIsNone(self._membership().dues_usd)
        [note] = self._dues_notes()
        self.assertEqual((note.action["old_dues_usd"], note.action["new_dues_usd"]), (5000, 20000))

    def test_dues_changes_need_a_reason_and_a_valid_amount(self) -> None:
        self._active_gold()
        login_as_freeipa(self.client, "committee")

        for data in (
            {"dues_usd": "0", "dues_reason": ""},
            # The expiration change's reason doesn't explain a dues change.
            {"dues_usd": "0", "expiration_reason": "Paid late"},
            {"dues_usd": "25000", "dues_reason": "x"},
            {"dues_usd": "abc", "dues_reason": "x"},
        ):
            with self.subTest(data=data):
                response = self._save(**data)
                self.assertEqual(response.status_code, 400)
                self.assertFalse(response.json()["ok"])
                self.assertTrue(response.json()["error"])
                self.assertIsNone(self._membership().dues_usd)

    def test_only_members_who_can_edit_expiry_can_change_dues(self) -> None:
        self._active_gold()

        for username in ("reviewer", "rep1"):
            with self.subTest(username=username):
                login_as_freeipa(self.client, username)
                response = self._save(dues_usd="0", dues_reason="Trying my luck")
                self.assertEqual(response.status_code, 403)
                self.assertIsNone(self._membership().dues_usd)

    def test_dues_of_a_sponsorship_granted_outside_the_request_workflow_can_be_changed(self) -> None:
        Membership.objects.create(
            target_organization=self.organization,
            membership_type=self.gold,
            expires_at=timezone.now() + datetime.timedelta(days=30),
        )
        login_as_freeipa(self.client, "committee")

        response = self._save(dues_usd="0", dues_reason="Hosts our CI runners")

        self.assertEqual(response.json(), {"ok": True, "changed": True})
        self.assertEqual(self._membership().dues_usd, 0)
        self.assertEqual(self._logs(MembershipLog.Action.dues_changed), 1)
        self.assertEqual(self._dues_notes(), [])

    def test_expiry_cannot_be_set_beyond_two_terms_from_today(self) -> None:
        membership = self._active_gold()
        login_as_freeipa(self.client, "committee")
        today = timezone.now().astimezone(datetime.UTC).date()
        terms = 2 * settings.MEMBERSHIP_VALIDITY_DAYS

        for expires_on in ("9999-12-31", f"{today + datetime.timedelta(days=terms + 1):%Y-%m-%d}"):
            with self.subTest(expires_on=expires_on):
                response = self._save(expires_on=expires_on)
                self.assertEqual(response.status_code, 400)
                self.assertIn("expires_on", response.json()["errors"])
        self.assertEqual(self._membership().expires_at, membership.expires_at)

        response = self._save(expires_on=f"{today + datetime.timedelta(days=terms):%Y-%m-%d}")
        self.assertEqual(response.json(), {"ok": True, "changed": True})

    def test_expiry_and_dues_each_cap_their_free_text_reason(self) -> None:
        self._active_gold()
        login_as_freeipa(self.client, "committee")

        for data in ({"expiration_reason": "x" * 5001}, {"dues_usd": "0", "dues_reason": "x" * 5001}):
            with self.subTest(fields=list(data)):
                response = self._save(**data)
                self.assertEqual(response.status_code, 400)
                self.assertIsNone(self._membership().dues_usd)

    def test_managing_a_membership_needs_both_change_and_delete_permission(self) -> None:
        # Mirrors the UI's can_manage rule, so a half grant can't do through a POST what the dialog hides.
        self._active_gold()
        for username, permission in (("changer", ASTRA_CHANGE_MEMBERSHIP), ("deleter", ASTRA_DELETE_MEMBERSHIP)):
            grant_permission(username, permission)
            with self.subTest(username=username), patch_freeipa_users(
                FreeIPAUser(username, {"uid": [username], "mail": [f"{username}@example.com"], "memberof_group": []})
            ):
                login_as_freeipa(self.client, username)
                response = self._save(expires_on="2027-01-31", dues_usd="0", dues_reason="Trying my luck")
                self.assertEqual(response.status_code, 403)
                self.assertIsNone(self._membership().dues_usd)
                self.assertEqual(MembershipLog.objects.filter(actor_username=username).count(), 0)

    def test_expiry_and_dues_are_saved_together_each_with_its_own_reason(self) -> None:
        self._active_gold()
        login_as_freeipa(self.client, "committee")

        response = self._save(
            expires_on=NEW_EXPIRY.isoformat(),
            expiration_reason="Paid late",
            dues_usd="5000",
            dues_reason="New in-kind agreement",
        )

        self.assertEqual(response.json(), {"ok": True, "changed": True})
        membership = self._membership()
        self.assertEqual(membership.dues_usd, 5000)
        self.assertEqual(
            membership.expires_at, datetime.datetime.combine(NEW_EXPIRY, datetime.time(23, 59, 59), tzinfo=datetime.UTC)
        )
        self.assertEqual(self._logs(MembershipLog.Action.dues_changed), 1)
        self.assertEqual(self._logs(MembershipLog.Action.expiry_changed), 1)
        self.assertEqual(
            {note.action["type"]: note.content for note in Note.objects.filter(action__type__in=["dues_changed", "expiry_changed"])},
            {"dues_changed": "New in-kind agreement", "expiry_changed": "Paid late"},
        )

    def test_a_dues_change_reason_is_not_recorded_on_the_expiry_change(self) -> None:
        self._active_gold()
        login_as_freeipa(self.client, "committee")

        self._save(expires_on=NEW_EXPIRY.isoformat(), dues_usd="5000", dues_reason="New in-kind agreement")

        [note] = Note.objects.filter(action__type="expiry_changed")
        self.assertIsNone(note.content)

    def test_an_expiry_change_keeps_the_sponsor_dues(self) -> None:
        self._active_gold(dues_usd=5000)
        login_as_freeipa(self.client, "committee")

        # The dialog posts the unchanged amount, and no reason is needed without a dues change.
        self._save(expires_on=NEW_EXPIRY.isoformat(), dues_usd="5000")

        membership = self._membership()
        self.assertEqual(membership.dues_usd, 5000)
        self.assertEqual(membership.expires_at.date(), NEW_EXPIRY)
        self.assertEqual(self._logs(MembershipLog.Action.dues_changed), 0)

    def test_a_rejected_dues_change_also_discards_the_expiry_change(self) -> None:
        membership = self._active_gold()
        login_as_freeipa(self.client, "committee")

        response = self._save(expires_on=NEW_EXPIRY.isoformat(), dues_usd="0", dues_reason="")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self._membership().expires_at, membership.expires_at)
        self.assertIsNone(self._membership().dues_usd)
        self.assertEqual(self._logs(MembershipLog.Action.expiry_changed), 0)

    def test_saving_without_changes_records_nothing(self) -> None:
        self._active_gold(dues_usd=5000)
        login_as_freeipa(self.client, "committee")
        logs_before = MembershipLog.objects.count()

        response = self._save(dues_usd="5000")

        self.assertEqual(response.json(), {"ok": True, "changed": False})
        self.assertEqual(MembershipLog.objects.count(), logs_before)

    def test_approve_api_accepts_committee_dues_with_a_reason(self) -> None:
        login_as_freeipa(self.client, "committee")
        missing_reason = self._request(self.gold)

        response = self.client.post(reverse("api-membership-request-approve", args=[missing_reason.pk]), data={"dues_usd": "0"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("reason", response.json()["error"])

        response = self.client.post(
            reverse("api-membership-request-approve", args=[missing_reason.pk]),
            data={"dues_usd": "5000", "dues_reason": "Partial in-kind: build hardware"},
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(Membership.objects.get(target_organization=self.organization).dues_usd, 5000)

    def test_approve_api_takes_a_full_waiver_from_a_json_body(self) -> None:
        login_as_freeipa(self.client, "committee")
        membership_request = self._request(self.gold)

        response = self.client.post(
            reverse("api-membership-request-approve", args=[membership_request.pk]),
            data={"dues_usd": 0, "dues_reason": "Mirror bandwidth in kind"},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(Membership.objects.get(target_organization=self.organization).dues_usd, 0)

    def test_reviewers_who_cannot_edit_expiry_cannot_set_dues_at_approval(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        membership_request = self._request(self.gold)

        response = self.client.post(
            reverse("api-membership-request-approve", args=[membership_request.pk]),
            data={"dues_usd": "0", "dues_reason": "Trying my luck"},
        )

        self.assertEqual(response.status_code, 400)
        membership_request.refresh_from_db()
        self.assertEqual(membership_request.status, MembershipRequest.Status.pending)

    def test_bulk_approval_leaves_discounted_renewals_for_individual_review(self) -> None:
        self._active_gold(dues_usd=0)
        discounted_renewal = self._request(self.gold)
        other_org = Organization.objects.create(name="Other Org", representative="rep2")
        regular = MembershipRequest.objects.create(requested_organization=other_org, membership_type=self.ruby)
        login_as_freeipa(self.client, "committee")

        response = self.client.post(
            reverse("api-membership-requests-bulk"),
            data={"bulk_action": "accept", "bulk_scope": "pending", "selected": [discounted_renewal.pk, regular.pk]},
            content_type="application/json",
        )

        payload = response.json()
        self.assertEqual(payload["approved"], 1)
        self.assertEqual(payload["skipped_discounted"], [discounted_renewal.pk])
        discounted_renewal.refresh_from_db()
        self.assertEqual(discounted_renewal.status, MembershipRequest.Status.pending)

    def test_bulk_on_hold_approval_leaves_discounted_renewals_for_individual_review(self) -> None:
        self._active_gold(dues_usd=0)
        discounted_renewal = self._request(self.gold)
        discounted_renewal.status = MembershipRequest.Status.on_hold
        discounted_renewal.save(update_fields=["status"])
        other_org = Organization.objects.create(name="Other Org", representative="rep2")
        regular = MembershipRequest.objects.create(
            requested_organization=other_org, membership_type=self.ruby, status=MembershipRequest.Status.on_hold
        )
        login_as_freeipa(self.client, "committee")

        response = self.client.post(
            reverse("api-membership-requests-bulk"),
            data={
                "bulk_action": "approve",
                "bulk_scope": "on_hold",
                "justification": "Verified",
                "selected": [discounted_renewal.pk, regular.pk],
            },
            content_type="application/json",
        )

        payload = response.json()
        self.assertEqual(payload["approved"], 1)
        self.assertEqual(payload["skipped_discounted"], [discounted_renewal.pk])
        discounted_renewal.refresh_from_db()
        self.assertEqual(discounted_renewal.status, MembershipRequest.Status.on_hold)

    def test_organization_page_shows_effective_dues_to_committee_and_representative(self) -> None:
        self._active_gold(dues_usd=5000)

        for username in ("committee", "rep1"):
            with self.subTest(username=username):
                login_as_freeipa(self.client, username)
                response = self.client.get(reverse("api-organization-detail-page", args=[self.organization.pk]))
                [entry] = response.json()["organization"]["memberships"]
                self.assertEqual(entry["dues_usd"], 5000)
                self.assertEqual(entry["membership_type"]["annual_dues_usd"], 20000)

    def test_request_queue_and_detail_carry_the_dues_to_review(self) -> None:
        self._active_gold(dues_usd=5000)
        renewal = self._request(self.gold)
        login_as_freeipa(self.client, "committee")

        with patch("core.freeipa.user.FreeIPAUser.get_many", return_value={}):
            queue = self.client.get(
                reverse("api-membership-requests-pending"),
                data={
                    "draw": "1",
                    "start": "0",
                    "length": "25",
                    "order[0][column]": "0",
                    "order[0][dir]": "asc",
                    "order[0][name]": "requested_at",
                    "columns[0][data]": "request_id",
                    "columns[0][name]": "requested_at",
                    "columns[0][searchable]": "true",
                    "columns[0][orderable]": "true",
                    "queue_filter": "all",
                },
            ).json()
        [row] = [row for row in queue["data"] if row["request_id"] == renewal.pk]
        self.assertEqual(row["dues"], {"default_usd": 20000, "current_usd": 5000})

        detail = self.client.get(reverse("api-membership-request-detail", args=[renewal.pk])).json()
        self.assertEqual(detail["committee"]["dues"], {"default_usd": 20000, "current_usd": 5000})
        self.assertTrue(detail["committee"]["actions"]["can_set_dues"])

        login_as_freeipa(self.client, "reviewer")
        detail = self.client.get(reverse("api-membership-request-detail", args=[renewal.pk])).json()
        self.assertFalse(detail["committee"]["actions"]["can_set_dues"])

    def test_representatives_see_their_discount_but_cannot_change_it(self) -> None:
        self._active_gold(dues_usd=5000)
        renewal = self._request(self.gold)
        login_as_freeipa(self.client, "rep1")

        [entry] = self.client.get(reverse("api-organization-detail-page", args=[self.organization.pk])).json()["organization"]["memberships"]
        self.assertEqual(entry["dues_usd"], 5000)
        self.assertFalse(entry["can_manage"])

        self._save(dues_usd="0", dues_reason="We deserve it")
        approve = self.client.post(
            reverse("api-membership-request-approve", args=[renewal.pk]),
            data={"dues_usd": "0", "dues_reason": "We deserve it"},
        )

        self.assertEqual(approve.status_code, 403)
        renewal.refresh_from_db()
        self.assertEqual(renewal.status, MembershipRequest.Status.pending)
        self.assertEqual(Membership.objects.get(target_organization=self.organization).dues_usd, 5000)
        self.assertFalse(MembershipLog.objects.filter(action=MembershipLog.Action.dues_changed).exists())
        self.assertEqual(self._dues_notes(), [])

    def test_representatives_cannot_ask_for_a_discount_in_their_request(self) -> None:
        login_as_freeipa(self.client, "rep1")
        with (
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
            patch("core.views_membership.user.block_action_without_country_code", return_value=None),
        ):
            self.client.post(
                reverse("api-organization-membership-request-submit", args=[self.organization.pk]),
                data={
                    "membership_type": "gold",
                    "q_sponsorship_details": "Please waive our dues.",
                    "dues_usd": "0",
                    "dues_reason": "We deserve it",
                },
            )
        membership_request = MembershipRequest.objects.get(requested_organization=self.organization)

        login_as_freeipa(self.client, "committee")
        response = self.client.post(reverse("api-membership-request-approve", args=[membership_request.pk]))

        self.assertEqual(response.status_code, 200, response.content)
        self.assertIsNone(Membership.objects.get(target_organization=self.organization).dues_usd)
        self.assertEqual(self._dues_notes(), [])
