import datetime
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.freeipa.user import FreeIPAUser
from core.membership_request_workflow import approve_membership_request
from core.models import (
    Membership,
    MembershipLog,
    MembershipRequest,
    MembershipType,
    MembershipTypeCategory,
    Note,
    Organization,
)
from core.permissions import (
    ASTRA_CHANGE_MEMBERSHIP,
    ASTRA_DELETE_MEMBERSHIP,
    ASTRA_VIEW_USER_DIRECTORY,
)
from core.tests.utils_test_data import grant_permission, login_as_freeipa, patch_freeipa_users


class MembershipCommitteeExpiryContractTests(TestCase):
    def _create_membership_type(self, code: str, category_id: str, group_cn: str) -> MembershipType:
        MembershipTypeCategory.objects.update_or_create(
            pk=category_id,
            defaults={
                "is_individual": category_id != "sponsorship",
                "is_organization": category_id == "sponsorship",
                "sort_order": 0,
            },
        )

        membership_type, _ = MembershipType.objects.update_or_create(
            code=code,
            defaults={
                "name": code.title(),
                "group_cn": group_cn,
                "category_id": category_id,
                "sort_order": 0,
                "enabled": True,
            },
        )
        return membership_type

    def test_org_committee_apis_are_post_only_and_answer_with_json(self) -> None:
        gold = self._create_membership_type(code="gold", category_id="sponsorship", group_cn="sponsor-group")
        org = Organization.objects.create(name="Acme", representative="bob")
        sponsorship = Membership.objects.create(
            target_organization=org,
            membership_type=gold,
            expires_at=timezone.now() + datetime.timedelta(days=30),
        )

        grant_permission("reviewer", ASTRA_CHANGE_MEMBERSHIP)
        grant_permission("reviewer", ASTRA_DELETE_MEMBERSHIP)
        login_as_freeipa(self.client, "reviewer")

        reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "mail": ["reviewer@example.com"], "memberof_group": []},
        )
        representative = FreeIPAUser(
            "bob",
            {"uid": ["bob"], "mail": ["bob@example.com"], "memberof_group": ["sponsor-group"]},
        )

        update_url = reverse("api-membership-update", args=[sponsorship.pk])
        terminate_url = reverse("api-membership-terminate", args=[sponsorship.pk])

        with patch_freeipa_users(reviewer, representative):
            get_expiry = self.client.get(update_url)
            get_terminate = self.client.get(terminate_url)
        self.assertEqual(get_expiry.status_code, 405)
        self.assertEqual(get_terminate.status_code, 405)

        with patch_freeipa_users(reviewer, representative):
            update_response = self.client.post(
                update_url,
                data={"expires_on": (timezone.now() + datetime.timedelta(days=45)).date().isoformat()},
            )
        self.assertEqual(update_response.json(), {"ok": True, "changed": True})

        with (
            patch_freeipa_users(reviewer, representative),
            patch.object(FreeIPAUser, "remove_from_group", autospec=True) as remove_from_group,
        ):
            # The expiry change replaced the row; the reloaded page carries its new id.
            terminate_response = self.client.post(
                reverse("api-membership-terminate", args=[Membership.objects.get(target_organization=org).pk]),
                data={"confirm": org.name},
            )
        self.assertEqual(terminate_response.json(), {"ok": True})
        remove_from_group.assert_called_once_with(representative, group_name="sponsor-group")

    def test_user_expiry_before_today_utc_is_rejected_and_membership_remains_active(self) -> None:
        membership_type = self._create_membership_type(
            code="individual",
            category_id="individual",
            group_cn="almalinux-individual",
        )
        target = Membership.objects.create(
            target_username="alice",
            membership_type=membership_type,
            expires_at=timezone.now() + datetime.timedelta(days=30),
        )

        grant_permission("reviewer", ASTRA_CHANGE_MEMBERSHIP)
        grant_permission("reviewer", ASTRA_DELETE_MEMBERSHIP)
        login_as_freeipa(self.client, "reviewer")

        reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "mail": ["reviewer@example.com"], "memberof_group": []},
        )
        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.com"],
                "memberof_group": ["almalinux-individual"],
            },
        )

        original_expiry = Membership.objects.get(
            target_username="alice", membership_type_id="individual"
        ).expires_at
        self.assertIsNotNone(original_expiry)

        yesterday_utc = timezone.now().astimezone(datetime.UTC).date() - datetime.timedelta(days=1)

        with (
            patch_freeipa_users(reviewer, alice),
            patch.object(FreeIPAUser, "remove_from_group", autospec=True) as remove_from_group,
        ):
            response = self.client.post(
                reverse("api-membership-update", args=[target.pk]),
                data={"expires_on": yesterday_utc.isoformat()},
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()["errors"]), ["expires_on"])
        membership = Membership.objects.filter(target_username="alice", membership_type_id="individual").first()
        self.assertIsNotNone(membership)
        self.assertIsNotNone(membership.expires_at)
        self.assertEqual(membership.expires_at, original_expiry)
        self.assertTrue(Membership.objects.active().filter(target_username="alice", membership_type_id="individual").exists())

        actions = list(
            MembershipLog.objects.filter(target_username="alice", membership_type_id="individual")
            .order_by("id")
            .values_list("action", flat=True)
        )
        self.assertEqual(
            actions,
            [],
        )
        remove_from_group.assert_not_called()

    def test_org_expiry_before_today_utc_is_rejected_and_membership_remains_active(self) -> None:
        gold = self._create_membership_type(code="gold", category_id="sponsorship", group_cn="sponsor-group")
        org = Organization.objects.create(name="Acme", representative="bob")
        target = Membership.objects.create(
            target_organization=org,
            membership_type=gold,
            expires_at=timezone.now() + datetime.timedelta(days=30),
        )

        grant_permission("reviewer", ASTRA_CHANGE_MEMBERSHIP)
        grant_permission("reviewer", ASTRA_DELETE_MEMBERSHIP)
        login_as_freeipa(self.client, "reviewer")

        reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "mail": ["reviewer@example.com"], "memberof_group": []},
        )
        bob = FreeIPAUser(
            "bob",
            {"uid": ["bob"], "mail": ["bob@example.com"], "memberof_group": ["sponsor-group"]},
        )

        original_expiry = Membership.objects.get(
            target_organization=org, membership_type_id="gold"
        ).expires_at
        self.assertIsNotNone(original_expiry)

        yesterday_utc = timezone.now().astimezone(datetime.UTC).date() - datetime.timedelta(days=1)

        with (
            patch_freeipa_users(reviewer, bob),
            patch.object(FreeIPAUser, "remove_from_group", autospec=True) as remove_from_group,
        ):
            response = self.client.post(
                reverse("api-membership-update", args=[target.pk]),
                data={"expires_on": yesterday_utc.isoformat()},
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()["errors"]), ["expires_on"])
        membership = Membership.objects.filter(target_organization=org, membership_type_id="gold").first()
        self.assertIsNotNone(membership)
        self.assertIsNotNone(membership.expires_at)
        self.assertEqual(membership.expires_at, original_expiry)
        self.assertTrue(Membership.objects.active().filter(target_organization=org, membership_type_id="gold").exists())

        actions = list(
            MembershipLog.objects.filter(target_organization=org, membership_type_id="gold")
            .order_by("id")
            .values_list("action", flat=True)
        )
        self.assertEqual(
            actions,
            [],
        )
        remove_from_group.assert_not_called()

    def test_user_expiry_today_utc_is_accepted_and_does_not_force_termination(self) -> None:
        membership_type = self._create_membership_type(
            code="individual",
            category_id="individual",
            group_cn="almalinux-individual",
        )
        target = Membership.objects.create(
            target_username="alice",
            membership_type=membership_type,
            expires_at=timezone.now() + datetime.timedelta(days=30),
        )

        grant_permission("reviewer", ASTRA_CHANGE_MEMBERSHIP)
        grant_permission("reviewer", ASTRA_DELETE_MEMBERSHIP)
        login_as_freeipa(self.client, "reviewer")

        reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "mail": ["reviewer@example.com"], "memberof_group": []},
        )
        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.com"],
                "memberof_group": ["almalinux-individual"],
            },
        )

        today_utc = timezone.now().astimezone(datetime.UTC).date()

        with (
            patch_freeipa_users(reviewer, alice),
            patch.object(FreeIPAUser, "remove_from_group", autospec=True) as remove_from_group,
        ):
            response = self.client.post(
                reverse("api-membership-update", args=[target.pk]),
                data={"expires_on": today_utc.isoformat()},
            )

        self.assertEqual(response.json(), {"ok": True, "changed": True})

        membership = Membership.objects.filter(target_username="alice", membership_type_id="individual").first()
        self.assertIsNotNone(membership)
        if membership is None:
            self.fail("Expected membership row for alice/individual")
        self.assertEqual(
            membership.expires_at,
            datetime.datetime.combine(today_utc, datetime.time(23, 59, 59), tzinfo=datetime.UTC),
        )

        actions = list(
            MembershipLog.objects.filter(target_username="alice", membership_type_id="individual")
            .order_by("id")
            .values_list("action", flat=True)
        )
        self.assertEqual(actions, [MembershipLog.Action.expiry_changed])
        remove_from_group.assert_not_called()

    def test_expiry_reason_textarea_line_breaks_are_stored_as_lf(self) -> None:
        membership_type = self._create_membership_type(
            code="individual",
            category_id="individual",
            group_cn="almalinux-individual",
        )
        target = Membership.objects.create(
            target_username="alice",
            membership_type=membership_type,
            expires_at=timezone.now() + datetime.timedelta(days=30),
        )
        # The reason is kept as a note on the request that granted the current term.
        MembershipRequest.objects.create(
            requested_username="alice", membership_type=membership_type, status=MembershipRequest.Status.approved
        )
        grant_permission("reviewer", ASTRA_CHANGE_MEMBERSHIP)
        grant_permission("reviewer", ASTRA_DELETE_MEMBERSHIP)
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "mail": ["reviewer@example.com"], "memberof_group": []})
        alice = FreeIPAUser("alice", {"uid": ["alice"], "mail": ["alice@example.com"], "memberof_group": []})

        with patch_freeipa_users(reviewer, alice):
            response = self.client.post(
                reverse("api-membership-update", args=[target.pk]),
                data={
                    "expires_on": (timezone.now() + datetime.timedelta(days=10)).astimezone(datetime.UTC).date().isoformat(),
                    # Browsers submit textarea line breaks as CRLF.
                    "expiration_reason": "first line\r\nsecond line",
                },
            )

        self.assertEqual(response.json(), {"ok": True, "changed": True})
        note = Note.objects.get(action__type="expiry_changed")
        self.assertEqual(note.content, "first line\nsecond line")

    def test_org_expiry_today_utc_is_accepted_and_does_not_force_termination(self) -> None:
        gold = self._create_membership_type(code="gold", category_id="sponsorship", group_cn="sponsor-group")
        org = Organization.objects.create(name="Acme", representative="bob")
        target = Membership.objects.create(
            target_organization=org,
            membership_type=gold,
            expires_at=timezone.now() + datetime.timedelta(days=30),
        )

        grant_permission("reviewer", ASTRA_CHANGE_MEMBERSHIP)
        grant_permission("reviewer", ASTRA_DELETE_MEMBERSHIP)
        login_as_freeipa(self.client, "reviewer")

        reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "mail": ["reviewer@example.com"], "memberof_group": []},
        )
        bob = FreeIPAUser(
            "bob",
            {"uid": ["bob"], "mail": ["bob@example.com"], "memberof_group": ["sponsor-group"]},
        )

        today_utc = timezone.now().astimezone(datetime.UTC).date()

        with (
            patch_freeipa_users(reviewer, bob),
            patch.object(FreeIPAUser, "remove_from_group", autospec=True) as remove_from_group,
        ):
            response = self.client.post(
                reverse("api-membership-update", args=[target.pk]),
                data={"expires_on": today_utc.isoformat()},
            )

        self.assertEqual(response.json(), {"ok": True, "changed": True})

        membership = Membership.objects.filter(target_organization=org, membership_type_id="gold").first()
        self.assertIsNotNone(membership)
        if membership is None:
            self.fail("Expected membership row for org/gold")
        self.assertEqual(
            membership.expires_at,
            datetime.datetime.combine(today_utc, datetime.time(23, 59, 59), tzinfo=datetime.UTC),
        )

        actions = list(
            MembershipLog.objects.filter(target_organization=org, membership_type_id="gold")
            .order_by("id")
            .values_list("action", flat=True)
        )
        self.assertEqual(actions, [MembershipLog.Action.expiry_changed])
        remove_from_group.assert_not_called()

    def test_user_rejected_past_expiry_then_terminate_is_idempotent_for_logs_and_freeipa_calls(self) -> None:
        membership_type = self._create_membership_type(
            code="individual",
            category_id="individual",
            group_cn="almalinux-individual",
        )
        target = Membership.objects.create(
            target_username="alice",
            membership_type=membership_type,
            expires_at=timezone.now() + datetime.timedelta(days=30),
        )

        grant_permission("reviewer", ASTRA_CHANGE_MEMBERSHIP)
        grant_permission("reviewer", ASTRA_DELETE_MEMBERSHIP)
        login_as_freeipa(self.client, "reviewer")

        reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "mail": ["reviewer@example.com"], "memberof_group": []},
        )
        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.com"],
                "memberof_group": ["almalinux-individual"],
            },
        )

        yesterday_utc = timezone.now().astimezone(datetime.UTC).date() - datetime.timedelta(days=1)

        with (
            patch_freeipa_users(reviewer, alice),
            patch.object(FreeIPAUser, "remove_from_group", autospec=True) as remove_from_group,
        ):
            first_expiry = self.client.post(
                reverse("api-membership-update", args=[target.pk]),
                data={"expires_on": yesterday_utc.isoformat()},
            )
            second_expiry = self.client.post(
                reverse("api-membership-update", args=[target.pk]),
                data={"expires_on": yesterday_utc.isoformat()},
            )
            retry_terminate = self.client.post(
                reverse("api-membership-terminate", args=[target.pk]),
                data={"confirm": "alice"},
            )

        self.assertEqual(first_expiry.status_code, 400)
        self.assertEqual(second_expiry.status_code, 400)
        self.assertEqual(retry_terminate.status_code, 200)

        actions = list(
            MembershipLog.objects.filter(target_username="alice", membership_type_id="individual")
            .order_by("id")
            .values_list("action", flat=True)
        )
        self.assertEqual(
            actions,
            [MembershipLog.Action.terminated],
        )
        remove_from_group.assert_called_once_with(alice, group_name="almalinux-individual")

    def test_org_rejected_past_expiry_then_terminate_is_idempotent_for_logs_and_freeipa_calls(self) -> None:
        gold = self._create_membership_type(code="gold", category_id="sponsorship", group_cn="sponsor-group")
        org = Organization.objects.create(name="Acme", representative="bob")
        target = Membership.objects.create(
            target_organization=org,
            membership_type=gold,
            expires_at=timezone.now() + datetime.timedelta(days=30),
        )

        grant_permission("reviewer", ASTRA_CHANGE_MEMBERSHIP)
        grant_permission("reviewer", ASTRA_DELETE_MEMBERSHIP)
        login_as_freeipa(self.client, "reviewer")

        reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "mail": ["reviewer@example.com"], "memberof_group": []},
        )
        bob = FreeIPAUser(
            "bob",
            {"uid": ["bob"], "mail": ["bob@example.com"], "memberof_group": ["sponsor-group"]},
        )

        yesterday_utc = timezone.now().astimezone(datetime.UTC).date() - datetime.timedelta(days=1)

        with (
            patch_freeipa_users(reviewer, bob),
            patch.object(FreeIPAUser, "remove_from_group", autospec=True) as remove_from_group,
        ):
            first_expiry = self.client.post(
                reverse("api-membership-update", args=[target.pk]),
                data={"expires_on": yesterday_utc.isoformat()},
            )
            second_expiry = self.client.post(
                reverse("api-membership-update", args=[target.pk]),
                data={"expires_on": yesterday_utc.isoformat()},
            )
            retry_terminate = self.client.post(
                reverse("api-membership-terminate", args=[target.pk]),
                data={"confirm": org.name},
            )

        self.assertEqual(first_expiry.status_code, 400)
        self.assertEqual(second_expiry.status_code, 400)
        self.assertEqual(retry_terminate.status_code, 200)

        actions = list(
            MembershipLog.objects.filter(target_organization=org, membership_type_id="gold")
            .order_by("id")
            .values_list("action", flat=True)
        )
        self.assertEqual(
            actions,
            [MembershipLog.Action.terminated],
        )
        remove_from_group.assert_called_once_with(bob, group_name="sponsor-group")

    def test_committee_approval_requires_agreement_gate_to_be_satisfied(self) -> None:
        membership_type = self._create_membership_type(
            code="individual",
            category_id="individual",
            group_cn="almalinux-individual",
        )
        membership_request = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type=membership_type,
        )

        alice = FreeIPAUser(
            "alice",
            {"uid": ["alice"], "mail": ["alice@example.com"], "memberof_group": []},
        )

        with (
            patch(
                "core.membership_request_workflow.missing_required_agreements_for_user_in_group",
                side_effect=[["cla"], []],
            ),
            patch("core.membership_request_workflow.FreeIPAUser.get", return_value=alice),
            patch.object(FreeIPAUser, "add_to_group", autospec=True),
        ):
            with self.assertRaisesRegex(ValidationError, "required agreements"):
                approve_membership_request(
                    membership_request=membership_request,
                    actor_username="reviewer",
                    send_approved_email=False,
                )

            approve_membership_request(
                membership_request=membership_request,
                actor_username="reviewer",
                send_approved_email=False,
            )

        membership_request.refresh_from_db()
        self.assertEqual(membership_request.status, MembershipRequest.Status.approved)

    def test_users_directory_requires_explicit_view_user_directory_permission_grant(self) -> None:
        login_as_freeipa(self.client, "reviewer")

        reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "mail": ["reviewer@example.com"], "memberof_group": []},
        )

        with (
            patch_freeipa_users(reviewer),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[reviewer]),
        ):
            denied = self.client.get(reverse("users"))
        self.assertEqual(denied.status_code, 404)

        grant_permission("reviewer", ASTRA_VIEW_USER_DIRECTORY)

        # A request builds its user afresh; the first one memoised its (empty) permissions.
        reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "mail": ["reviewer@example.com"], "memberof_group": []},
        )
        with (
            patch_freeipa_users(reviewer),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[reviewer]),
        ):
            allowed = self.client.get(reverse("users"))
        self.assertEqual(allowed.status_code, 200)
        self.assertContains(allowed, "reviewer")
