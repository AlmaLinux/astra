
import json
from unittest.mock import ANY, patch

from django.conf import settings
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from post_office.models import Email

from core.freeipa.user import FreeIPAUser
from core.models import FreeIPAPermissionGrant, MembershipRequest
from core.permissions import (
    ASTRA_ADD_MEMBERSHIP,
    ASTRA_ADD_SEND_MAIL,
    ASTRA_CHANGE_MEMBERSHIP,
    ASTRA_DELETE_MEMBERSHIP,
    ASTRA_VIEW_MEMBERSHIP,
)
from core.tests.utils_test_data import (
    ensure_core_categories,
    ensure_email_templates,
    grant_permission,
    login_as_freeipa,
)


class MembershipRequestOnHoldAndRescindTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        ensure_email_templates()

        self._freeipa_users: dict[str, FreeIPAUser] = {}
        patcher = patch("core.freeipa.user.FreeIPAUser.get", side_effect=self._get_freeipa_user)
        patcher.start()
        self.addCleanup(patcher.stop)

        for perm in (
            ASTRA_ADD_MEMBERSHIP,
            ASTRA_CHANGE_MEMBERSHIP,
            ASTRA_DELETE_MEMBERSHIP,
            ASTRA_VIEW_MEMBERSHIP,
            ASTRA_ADD_SEND_MAIL,
        ):
            grant_permission(
                settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
                perm,
                principal_type=FreeIPAPermissionGrant.PrincipalType.group,
            )

    def _get_freeipa_user(self, username: str, **_kwargs) -> FreeIPAUser | None:
        return self._freeipa_users.get(str(username))

    def _add_freeipa_user(
        self,
        *,
        username: str,
        email: str | None = None,
        groups: list[str] | None = None,
        first_name: str = "",
        last_name: str = "",
    ) -> FreeIPAUser:
        user = FreeIPAUser(
            username,
            {
                "uid": [username],
                "givenname": [first_name] if first_name else [],
                "sn": [last_name] if last_name else [],
                "mail": [email] if email else [],
                "memberof_group": list(groups or []),
            },
        )
        self._freeipa_users[username] = user
        return user

    def _detail_api_payload(self, request_pk: int) -> dict[str, object]:
        response = self.client.get(reverse("api-membership-request-detail", args=[request_pk]))
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_self_service_detail_api_exposes_on_hold_form_metadata(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="mirror",
            defaults={
                "name": "Mirror",
                "group_cn": "almalinux-mirror",
                "category_id": "mirror",
                "sort_order": 0,
                "enabled": True,
            },
        )
        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="mirror",
            status=MembershipRequest.Status.on_hold,
            responses=[
                {"Domain": "mirror.example.org"},
                {"Pull request": "https://github.com/AlmaLinux/mirrors/pull/123"},
            ],
        )

        self._add_freeipa_user(
            username="alice",
            email="alice@example.com",
            groups=[],
            first_name="Alice",
            last_name="User",
        )
        login_as_freeipa(self.client, "alice")

        response = self.client.get(reverse("api-membership-request-detail", args=[req.pk]))

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["viewer"]["mode"], "self_service")
        self.assertTrue(payload["self_service"]["can_resubmit"])
        self.assertNotIn("action_url", payload["self_service"]["form"])
        self.assertEqual(
            [field["name"] for field in payload["self_service"]["form"]["fields"]],
            ["q_domain", "q_pull_request", "q_additional_information"],
        )

    def test_self_service_resubmit_api_returns_field_errors(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="mirror",
            defaults={
                "name": "Mirror",
                "group_cn": "almalinux-mirror",
                "category_id": "mirror",
                "sort_order": 0,
                "enabled": True,
            },
        )
        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="mirror",
            status=MembershipRequest.Status.on_hold,
            responses=[
                {"Domain": "mirror.example.org"},
                {"Pull request": "https://github.com/AlmaLinux/mirrors/pull/123"},
            ],
        )

        self._add_freeipa_user(
            username="alice",
            email="alice@example.com",
            groups=[],
            first_name="Alice",
            last_name="User",
        )
        login_as_freeipa(self.client, "alice")

        response = self.client.post(
            reverse("api-membership-request-resubmit", args=[req.pk]),
            data={
                "q_domain": "not a url",
                "q_pull_request": "https://github.com/AlmaLinux/mirrors/pull/123",
                "q_additional_information": "Updated details.",
            },
        )

        self.assertEqual(response.status_code, 400)
        payload = response.json()
        self.assertFalse(payload["ok"])
        self.assertEqual(list(payload["errors"]), ["q_domain"])
        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.on_hold)

    def test_self_service_resubmit_api_returns_ok_and_moves_request_to_pending(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="mirror",
            defaults={
                "name": "Mirror",
                "group_cn": "almalinux-mirror",
                "category_id": "mirror",
                "sort_order": 0,
                "enabled": True,
            },
        )
        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="mirror",
            status=MembershipRequest.Status.on_hold,
            responses=[
                {"Domain": "mirror.example.org"},
                {"Pull request": "https://github.com/AlmaLinux/mirrors/pull/123"},
            ],
        )

        self._add_freeipa_user(
            username="alice",
            email="alice@example.com",
            groups=[],
            first_name="Alice",
            last_name="User",
        )
        login_as_freeipa(self.client, "alice")

        response = self.client.post(
            reverse("api-membership-request-resubmit", args=[req.pk]),
            data={
                "q_domain": "mirror.example.org",
                "q_pull_request": "https://github.com/AlmaLinux/mirrors/pull/456",
                "q_additional_information": "Updated details.",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True})
        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.pending)

    def test_self_service_resubmit_api_rejects_get(self) -> None:
        self._add_freeipa_user(username="alice", email="alice@example.com")
        login_as_freeipa(self.client, "alice")

        response = self.client.get(reverse("api-membership-request-resubmit", args=[1]))

        self.assertEqual(response.status_code, 405)
        self.assertFalse(response.json()["ok"])

    def test_self_service_resubmit_api_hides_other_users_requests(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.on_hold,
            responses=[{"Contributions": "Old"}],
        )
        self._add_freeipa_user(username="alice", email="alice@example.com")
        # The committee may view the request, but only its requester may answer the RFI.
        self._add_freeipa_user(username="bob", email="bob@example.com", groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP])
        login_as_freeipa(self.client, "bob")

        response = self.client.post(reverse("api-membership-request-resubmit", args=[req.pk]), data={"q_contributions": "New"})

        self.assertEqual(response.status_code, 404)
        self.assertFalse(response.json()["ok"])
        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.on_hold)
        self.assertEqual(req.responses, [{"Contributions": "Old"}])

    def test_committee_requester_can_post_on_hold_rfi_response_in_individual_capacity(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="mirror",
            defaults={
                "name": "Mirror",
                "group_cn": "almalinux-mirror",
                "category_id": "mirror",
                "sort_order": 0,
                "enabled": True,
            },
        )
        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="mirror",
            status=MembershipRequest.Status.on_hold,
            responses=[
                {"Domain": "mirror.example.org"},
                {"Pull request": "https://github.com/AlmaLinux/mirrors/pull/123"},
            ],
        )

        self._add_freeipa_user(
            username="alice",
            email="alice@example.com",
            groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
            first_name="Alice",
            last_name="Committee",
        )
        login_as_freeipa(self.client, "alice")

        response = self.client.post(
            reverse("api-membership-request-resubmit", args=[req.pk]),
            data={
                "q_domain": "mirror.example.org",
                "q_pull_request": "https://github.com/AlmaLinux/mirrors/pull/456",
                "q_additional_information": "Updated details.",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True})

    def test_membership_request_detail_page_is_get_only(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="mirror",
            defaults={
                "name": "Mirror",
                "group_cn": "almalinux-mirror",
                "category_id": "mirror",
                "sort_order": 0,
                "enabled": True,
            },
        )
        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="mirror",
            status=MembershipRequest.Status.on_hold,
            responses=[
                {"Domain": "mirror.example.org"},
                {"Pull request": "https://github.com/AlmaLinux/mirrors/pull/123"},
            ],
        )

        self._add_freeipa_user(
            username="alice",
            email="alice@example.com",
            groups=[],
            first_name="Alice",
            last_name="User",
        )
        login_as_freeipa(self.client, "alice")

        response = self.client.post(
            reverse("membership-request-detail", args=[req.pk]),
            data={
                "q_domain": "mirror.example.org",
                "q_pull_request": "https://github.com/AlmaLinux/mirrors/pull/456",
                "q_additional_information": "Updated details.",
            },
        )

        self.assertEqual(response.status_code, 405)
        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.on_hold)

    def test_committee_can_rfi_request_sets_on_hold_sends_email_and_logs(self) -> None:
        from core.models import MembershipLog, MembershipType, Note

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        self._add_freeipa_user(
            username="reviewer",
            email="reviewer@example.com",
            groups=[committee_cn],
            first_name="Reviewer",
            last_name="User",
        )
        self._add_freeipa_user(
            username="alice",
            email="alice@example.com",
            groups=[],
            first_name="Alice",
            last_name="User",
        )

        login_as_freeipa(self.client, "reviewer")

        email = Email.objects.create(
            from_email="noreply@example.com",
            to="alice@example.com",
            cc="",
            bcc="",
            subject="RFI",
            message="RFI text",
            html_message="",
        )

        with patch("core.membership_request_workflow.queue_templated_email", autospec=True, return_value=email) as send_mock:
            resp = self.client.post(
                reverse("api-membership-request-rfi", args=[req.pk]),
                data={"rfi_message": "Please clarify your contributions."},
            )

        self.assertEqual(resp.status_code, 200)
        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.on_hold)
        self.assertIsNotNone(req.on_hold_at)

        self.assertTrue(
            MembershipLog.objects.filter(
                membership_request=req,
                actor_username="reviewer",
                action=MembershipLog.Action.on_hold,
            ).exists()
        )
        self.assertTrue(
            Note.objects.filter(
                membership_request=req,
                username="reviewer",
                action__type="request_on_hold",
            ).exists()
        )
        self.assertFalse(
            Note.objects.filter(
                membership_request=req,
                username="reviewer",
                action__type="request_on_hold",
                content__isnull=False,
            )
            .exclude(content="")
            .exists()
        )
        self.assertTrue(
            Note.objects.filter(
                membership_request=req,
                username="reviewer",
                action__type="contacted",
                action__kind="rfi",
                action__email_id=email.id,
            ).exists()
        )

        send_mock.assert_called_once()
        _, kwargs = send_mock.call_args
        self.assertEqual(kwargs["recipients"], ["alice@example.com"])
        self.assertEqual(kwargs["template_name"], settings.MEMBERSHIP_REQUEST_RFI_EMAIL_TEMPLATE_NAME)
        self.assertIn("rfi_message", kwargs["context"])
        self.assertIn("application_url", kwargs["context"])
        self.assertTrue(kwargs["context"]["application_url"].endswith(reverse("membership-request-detail", args=[req.pk])))

    def test_committee_rfi_is_idempotent_for_on_hold(self) -> None:
        from core.models import MembershipLog, MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )

        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.on_hold,
            on_hold_at=timezone.now(),
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        self._add_freeipa_user(
            username="reviewer",
            email="reviewer@example.com",
            groups=[committee_cn],
            first_name="Reviewer",
            last_name="User",
        )
        self._add_freeipa_user(
            username="alice",
            email="alice@example.com",
            groups=[],
            first_name="Alice",
            last_name="User",
        )

        login_as_freeipa(self.client, "reviewer")

        existing_logs = MembershipLog.objects.filter(
            membership_request=req,
            action=MembershipLog.Action.on_hold,
        ).count()

        with patch("core.membership_request_workflow.queue_templated_email", autospec=True) as send_mock:
            resp = self.client.post(
                reverse("api-membership-request-rfi", args=[req.pk]),
                data={"rfi_message": "Already on hold."},
            )

        self.assertEqual(resp.status_code, 200)
        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.on_hold)

        self.assertEqual(
            MembershipLog.objects.filter(
                membership_request=req,
                action=MembershipLog.Action.on_hold,
            ).count(),
            existing_logs,
        )
        send_mock.assert_not_called()

    def test_committee_rfi_logs_warning_when_target_email_missing(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        self._add_freeipa_user(
            username="reviewer",
            email="reviewer@example.com",
            groups=[committee_cn],
            first_name="Reviewer",
            last_name="User",
        )
        self._add_freeipa_user(
            username="alice",
            email=None,
            groups=[],
            first_name="Alice",
            last_name="User",
        )

        login_as_freeipa(self.client, "reviewer")

        with (
            patch("core.membership_request_workflow.queue_templated_email", autospec=True) as send_mock,
            self.assertLogs("core.membership_request_workflow", level="WARNING") as captured,
        ):
            resp = self.client.post(
                reverse("api-membership-request-rfi", args=[req.pk]),
                data={"rfi_message": "Please add details."},
            )

        self.assertEqual(resp.status_code, 200)
        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.on_hold)
        send_mock.assert_not_called()
        self.assertTrue(any(f"request_id={req.pk}" in line for line in captured.output))

    def test_user_cannot_view_other_users_request(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")

        self._add_freeipa_user(username="alice", email="alice@example.com")
        self._add_freeipa_user(username="bob", email="bob@example.com")

        login_as_freeipa(self.client, "bob")
        resp = self.client.get(reverse("membership-request-detail", args=[req.pk]))
        self.assertEqual(resp.status_code, 404)

    def test_user_can_view_pending_request_but_cannot_edit(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
            responses=[{"Contributions": "Old"}],
        )

        self._add_freeipa_user(username="alice", email="alice@example.com")

        login_as_freeipa(self.client, "alice")
        resp_get = self.client.get(reverse("membership-request-detail", args=[req.pk]))
        self.assertEqual(resp_get.status_code, 200)
        self.assertContains(resp_get, 'data-membership-request-detail-root=""')
        payload = self._detail_api_payload(req.pk)
        self.assertTrue(payload["self_service"]["can_rescind"])
        self.assertIsNone(payload["self_service"]["form"])

        resp_post = self.client.post(
            reverse("api-membership-request-resubmit", args=[req.pk]),
            data={"q_contributions": "New"},
        )
        self.assertEqual(resp_post.status_code, 400)
        self.assertEqual(resp_post.json()["errors"], {"__all__": ["Only on-hold requests can be resubmitted"]})

        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.pending)
        self.assertEqual(req.responses, [{"Contributions": "Old"}])

    def test_legacy_membership_request_detail_alias_redirects_to_canonical_route(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
            responses=[{"Contributions": "Old"}],
        )

        self._add_freeipa_user(username="alice", email="alice@example.com")
        login_as_freeipa(self.client, "alice")

        response = self.client.get(reverse("membership-request-detail-legacy", args=[req.pk]), follow=False)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], reverse("membership-request-detail", args=[req.pk]))

    def test_on_hold_request_page_uses_shared_bootstrap_validation_flow(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="mirror",
            defaults={
                "name": "Mirror",
                "group_cn": "almalinux-mirror",
                "category_id": "mirror",
                "sort_order": 0,
                "enabled": True,
            },
        )
        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="mirror",
            status=MembershipRequest.Status.on_hold,
            responses=[
                {"Domain": "example.org"},
                {"Pull request": "https://github.com/AlmaLinux/mirrors/pull/123"},
            ],
        )

        self._add_freeipa_user(username="alice", email="alice@example.com")
        login_as_freeipa(self.client, "alice")

        resp = self.client.get(reverse("membership-request-detail", args=[req.pk]))

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'data-membership-request-detail-root=""')
        payload = self._detail_api_payload(req.pk)
        self.assertTrue(payload["self_service"]["can_resubmit"])
        self.assertEqual(
            [field["name"] for field in payload["self_service"]["form"]["fields"]],
            ["q_domain", "q_pull_request", "q_additional_information"],
        )

    def test_reject_preserves_original_request_responses(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )

        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
            responses=[{"Contributions": "Old"}],
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        self._add_freeipa_user(
            username="reviewer",
            email="reviewer@example.com",
            groups=[committee_cn],
            first_name="Reviewer",
            last_name="User",
        )
        self._add_freeipa_user(
            username="alice",
            email="alice@example.com",
            groups=[],
            first_name="Alice",
            last_name="User",
        )

        login_as_freeipa(self.client, "reviewer")
        with patch("core.membership_request_workflow.queue_templated_email", autospec=True):
            resp = self.client.post(
                reverse("api-membership-request-reject", args=[req.pk]),
                data={"reason": "No."},
            )

        self.assertEqual(resp.status_code, 200)

        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.rejected)
        self.assertTrue(any(item.get("Contributions") == "Old" for item in req.responses))
        self.assertTrue(any(item.get("Rejection reason") == "No." for item in req.responses))

        resp_detail = self.client.get(reverse("membership-request-detail", args=[req.pk]))
        self.assertEqual(resp_detail.status_code, 200)
        detail_payload = self._detail_api_payload(req.pk)
        self.assertEqual(detail_payload["request"]["responses"][0]["question"], "Contributions")
        self.assertEqual(detail_payload["request"]["responses"][0]["answer_text"], "Old")

    def test_committee_approve_is_idempotent_for_approved(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )

        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.approved,
            decided_at=timezone.now(),
            decided_by_username="reviewer",
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        self._add_freeipa_user(
            username="reviewer",
            email="reviewer@example.com",
            groups=[committee_cn],
            first_name="Reviewer",
            last_name="User",
        )

        login_as_freeipa(self.client, "reviewer")

        with patch("core.views_membership.committee.approve_membership_request", autospec=True) as approve_mock:
            resp = self.client.post(
                reverse("api-membership-request-approve", args=[req.pk]),
                data={"custom_email": "1"},
            )

        self.assertEqual(resp.status_code, 200)
        # Nothing to write a custom email about: the request was approved before.
        self.assertEqual(resp.json(), {"ok": True, "message": "Request for alice is already approved."})
        approve_mock.assert_not_called()

    def test_committee_can_approve_on_hold_request_and_records_override_note(self) -> None:
        from core.models import MembershipLog, MembershipType, Note

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )

        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.on_hold,
            on_hold_at=timezone.now(),
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        self._add_freeipa_user(
            username="reviewer",
            email="reviewer@example.com",
            groups=[committee_cn],
            first_name="Reviewer",
            last_name="User",
        )
        self._add_freeipa_user(
            username="alice",
            email="alice@example.com",
            groups=[],
            first_name="Alice",
            last_name="User",
        )

        login_as_freeipa(self.client, "reviewer")

        with (
            patch(
                "core.membership_request_workflow.missing_required_agreements_for_user_in_group",
                return_value=[],
            ),
            patch.object(FreeIPAUser, "add_to_group", autospec=True),
            patch("core.membership_request_workflow.queue_templated_email", autospec=True),
        ):
            resp = self.client.post(
                reverse("api-membership-request-approve-on-hold", args=[req.pk]),
                data={"justification": "Agreement evidence verified by committee."},
            )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["ok"], True)

        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.approved)
        self.assertTrue(
            MembershipLog.objects.filter(
                membership_request=req,
                action=MembershipLog.Action.approved,
                actor_username="reviewer",
            ).exists()
        )
        self.assertTrue(
            Note.objects.filter(
                membership_request=req,
                username="reviewer",
                action__type="on_hold_override_approved",
                action__by="reviewer",
                action__actors_note="Agreement evidence verified by committee.",
            ).exists()
        )

    def test_non_committee_cannot_approve_on_hold_request(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )

        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.on_hold,
            on_hold_at=timezone.now(),
        )

        self._add_freeipa_user(
            username="outsider",
            email="outsider@example.com",
            groups=[],
            first_name="Out",
            last_name="Sider",
        )

        login_as_freeipa(self.client, "outsider")
        resp = self.client.post(
            reverse("api-membership-request-approve-on-hold", args=[req.pk]),
            data={"justification": "Not allowed"},
        )

        self.assertEqual(resp.status_code, 403)
        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.on_hold)

    def test_approve_on_hold_requires_nonempty_justification(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )

        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.on_hold,
            on_hold_at=timezone.now(),
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        self._add_freeipa_user(
            username="reviewer",
            email="reviewer@example.com",
            groups=[committee_cn],
            first_name="Reviewer",
            last_name="User",
        )

        login_as_freeipa(self.client, "reviewer")

        with patch("core.views_membership.committee.approve_on_hold_membership_request", autospec=True) as approve_mock:
            resp = self.client.post(
                reverse("api-membership-request-approve-on-hold", args=[req.pk]),
                data={},
            )

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["error"], "Override justification is required.")

        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.on_hold)
        approve_mock.assert_not_called()

    def test_approve_on_hold_is_idempotent_for_already_approved_request(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )

        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.approved,
            decided_at=timezone.now(),
            decided_by_username="reviewer",
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        self._add_freeipa_user(
            username="reviewer",
            email="reviewer@example.com",
            groups=[committee_cn],
            first_name="Reviewer",
            last_name="User",
        )

        login_as_freeipa(self.client, "reviewer")

        with patch("core.views_membership.committee.approve_on_hold_membership_request", autospec=True) as approve_mock:
            resp = self.client.post(
                reverse("api-membership-request-approve-on-hold", args=[req.pk]),
                data={"justification": "Already approved guard should short-circuit."},
            )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["message"], "Request for alice is already approved.")

        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.approved)
        approve_mock.assert_not_called()

    def test_on_hold_detail_shows_approve_button_for_committee(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )

        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.on_hold,
            on_hold_at=timezone.now(),
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        self._add_freeipa_user(
            username="reviewer",
            email="reviewer@example.com",
            groups=[committee_cn],
            first_name="Reviewer",
            last_name="User",
        )
        self._add_freeipa_user(
            username="alice",
            email="alice@example.com",
            groups=[],
            first_name="Alice",
            last_name="User",
        )

        login_as_freeipa(self.client, "reviewer")

        resp = self.client.get(reverse("membership-request-detail", args=[req.pk]))

        self.assertEqual(resp.status_code, 200)
        payload = self._detail_api_payload(req.pk)
        approve_url = reverse("api-membership-request-approve-on-hold", args=[req.pk])
        self.assertContains(resp, 'data-membership-request-detail-root=""')
        self.assertEqual(
            payload["committee"]["actions"],
            {
                "can_send_mail": True,
                "show_on_hold_approve": True,
                "can_set_dues": True,
            },
        )
        self.assertContains(resp, f'data-membership-request-detail-approve-on-hold-url="{approve_url}"')
        # Where the approve/reject/RFI custom-email flow continues.
        self.assertContains(resp, f'data-membership-request-detail-send-mail-url="{reverse("send-mail")}"')

    def test_committee_cannot_use_on_hold_override_for_pending_request(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )

        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        self._add_freeipa_user(
            username="reviewer",
            email="reviewer@example.com",
            groups=[committee_cn],
            first_name="Reviewer",
            last_name="User",
        )
        self._add_freeipa_user(
            username="alice",
            email="alice@example.com",
            groups=[],
            first_name="Alice",
            last_name="User",
        )

        login_as_freeipa(self.client, "reviewer")

        resp = self.client.post(
            reverse("api-membership-request-approve-on-hold", args=[req.pk]),
            data={"justification": "Should fail for non-on-hold requests."},
        )

        self.assertEqual(resp.status_code, 400)
        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.pending)

    def test_committee_reject_is_idempotent_for_rejected(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )

        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.rejected,
            decided_at=timezone.now(),
            decided_by_username="reviewer",
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        self._add_freeipa_user(
            username="reviewer",
            email="reviewer@example.com",
            groups=[committee_cn],
            first_name="Reviewer",
            last_name="User",
        )

        login_as_freeipa(self.client, "reviewer")

        with patch("core.views_membership.committee.reject_membership_request", autospec=True) as reject_mock:
            resp = self.client.post(
                reverse("api-membership-request-reject", args=[req.pk]),
                data={"reason": "No.", "custom_email": "1"},
            )

        self.assertEqual(resp.status_code, 200)
        self.assertNotIn("send_mail", resp.json())
        reject_mock.assert_not_called()

    def test_committee_ignore_is_idempotent_for_ignored(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )

        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.ignored,
            decided_at=timezone.now(),
            decided_by_username="reviewer",
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        self._add_freeipa_user(
            username="reviewer",
            email="reviewer@example.com",
            groups=[committee_cn],
            first_name="Reviewer",
            last_name="User",
        )

        login_as_freeipa(self.client, "reviewer")

        with patch("core.views_membership.committee.ignore_membership_request", autospec=True) as ignore_mock:
            resp = self.client.post(reverse("api-membership-request-ignore", args=[req.pk]))

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["message"], "Request for alice is already ignored.")
        ignore_mock.assert_not_called()

    def test_reject_preserves_original_org_request_responses(self) -> None:
        from core.models import MembershipType, Organization

        MembershipType.objects.update_or_create(
            code="org",
            defaults={
                "name": "Organization",
                "group_cn": "almalinux-org",
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )

        org = Organization.objects.create(name="Acme", representative="bob")
        req = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="org",
            status=MembershipRequest.Status.pending,
            responses=[{"Additional Information": "Org answers"}],
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        self._add_freeipa_user(
            username="reviewer",
            email="reviewer@example.com",
            groups=[committee_cn],
            first_name="Reviewer",
            last_name="User",
        )
        self._add_freeipa_user(
            username="bob",
            email="bob@example.com",
            groups=[],
            first_name="Bob",
            last_name="Rep",
        )

        login_as_freeipa(self.client, "reviewer")
        with patch("core.membership_request_workflow.queue_templated_email", autospec=True):
            resp = self.client.post(
                reverse("api-membership-request-reject", args=[req.pk]),
                data={"reason": "No."},
            )

        self.assertEqual(resp.status_code, 200)

        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.rejected)
        self.assertTrue(any(item.get("Additional Information") == "Org answers" for item in req.responses))
        self.assertTrue(any(item.get("Rejection reason") == "No." for item in req.responses))

        resp_detail = self.client.get(reverse("membership-request-detail", args=[req.pk]))
        self.assertEqual(resp_detail.status_code, 200)
        detail_payload = self._detail_api_payload(req.pk)
        matching_row = next(
            row
            for row in detail_payload["request"]["responses"]
            if row["question"].strip().lower() == "additional information"
        )
        self.assertEqual(matching_row["answer_text"], "Org answers")

    def test_org_rfi_resubmit_replaces_additional_information(self) -> None:
        from core.models import MembershipType, Organization

        MembershipType.objects.update_or_create(
            code="org",
            defaults={
                "name": "Organization",
                "group_cn": "almalinux-org",
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )

        org = Organization.objects.create(name="Acme", representative="bob")
        req = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="org",
            status=MembershipRequest.Status.on_hold,
            on_hold_at=timezone.now(),
            responses=[{"Sponsorship details": "We sponsor."}, {"Additional Information": "Old"}],
        )

        self._add_freeipa_user(username="bob", email="bob@example.com")

        login_as_freeipa(self.client, "bob")
        resp_post = self.client.post(
            reverse("api-membership-request-resubmit", args=[req.pk]),
            data={
                "q_sponsorship_details": "We sponsor.",
                "q_additional_information": "New",
            },
        )

        self.assertEqual(resp_post.status_code, 200)
        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.pending)
        self.assertIsNone(req.on_hold_at)

        additional_info_items = [
            item
            for item in req.responses
            if isinstance(item, dict)
            and any(str(k).strip().lower() == "additional information" for k in item.keys())
        ]
        self.assertEqual(len(additional_info_items), 1)
        self.assertTrue(any(item.get("Additional information") == "New" for item in additional_info_items))

    def test_org_rfi_resubmit_rejects_legacy_additional_information_noop(self) -> None:
        from core.models import MembershipType, Organization

        MembershipType.objects.update_or_create(
            code="org",
            defaults={
                "name": "Organization",
                "group_cn": "almalinux-org",
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )

        for index, legacy_label in enumerate(("Additional Information", "Additional info"), start=1):
            with self.subTest(legacy_label=legacy_label):
                representative_username = f"bob{index}"
                self._add_freeipa_user(username=representative_username, email=f"{representative_username}@example.com")
                req = MembershipRequest.objects.create(
                    requested_username="",
                    requested_organization=Organization.objects.create(
                        name=f"Acme {index}", representative=representative_username
                    ),
                    membership_type_id="org",
                    status=MembershipRequest.Status.on_hold,
                    on_hold_at=timezone.now(),
                    responses=[{"Sponsorship details": "We sponsor."}, {legacy_label: "Same details"}],
                )

                login_as_freeipa(self.client, representative_username)
                resp_post = self.client.post(
                    reverse("api-membership-request-resubmit", args=[req.pk]),
                    data={
                        "q_sponsorship_details": "We sponsor.",
                        "q_additional_information": "Same details",
                    },
                )

                self.assertEqual(resp_post.status_code, 400)
                self.assertIn("Please update your request before resubmitting it", resp_post.json()["errors"]["__all__"][0])

                req.refresh_from_db()
                self.assertEqual(req.status, MembershipRequest.Status.on_hold)
                self.assertIsNotNone(req.on_hold_at)
                self.assertEqual(req.responses, [{"Sponsorship details": "We sponsor."}, {legacy_label: "Same details"}])

    def test_org_rfi_resubmit_rejects_duplicate_canonical_and_legacy_additional_information_noop(self) -> None:
        from core.models import MembershipType, Organization

        MembershipType.objects.update_or_create(
            code="org",
            defaults={
                "name": "Organization",
                "group_cn": "almalinux-org",
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )

        org = Organization.objects.create(name="Acme Canonical", representative="bob-canonical")
        req = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="org",
            status=MembershipRequest.Status.on_hold,
            on_hold_at=timezone.now(),
            responses=[
                {"Sponsorship details": "We sponsor."},
                {"Additional info": "Same details"},
                {"Additional information": "Same details"},
            ],
        )

        self._add_freeipa_user(username="bob-canonical", email="bob-canonical@example.com")
        login_as_freeipa(self.client, "bob-canonical")
        resp_post = self.client.post(
            reverse("api-membership-request-resubmit", args=[req.pk]),
            data={
                "q_sponsorship_details": "We sponsor.",
                "q_additional_information": "Same details",
            },
        )

        self.assertEqual(resp_post.status_code, 400)
        self.assertIn("Please update your request before resubmitting it", resp_post.json()["errors"]["__all__"][0])

        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.on_hold)
        self.assertIsNotNone(req.on_hold_at)
        self.assertEqual(
            req.responses,
            [
                {"Sponsorship details": "We sponsor."},
                {"Additional info": "Same details"},
                {"Additional information": "Same details"},
            ],
        )

    def test_mirror_rfi_form_uses_single_canonical_clarification_field(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="mirror",
            defaults={
                "name": "Mirror",
                "group_cn": "almalinux-mirror",
                "category_id": "mirror",
                "sort_order": 0,
                "enabled": True,
            },
        )

        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="mirror",
            status=MembershipRequest.Status.on_hold,
            on_hold_at=timezone.now(),
            responses=[
                {"Domain": "https://mirror.example.org"},
                {"Pull request": "https://github.com/AlmaLinux/mirrors/pull/123"},
                {"Additional info": "Old note"},
                {"Additional information": "Newer note"},
            ],
        )

        self._add_freeipa_user(username="alice", email="alice@example.com")
        login_as_freeipa(self.client, "alice")

        detail_payload = self._detail_api_payload(req.pk)
        form_fields = {
            field["name"]: field
            for field in detail_payload["self_service"]["form"]["fields"]
        }
        self.assertIn("q_additional_information", form_fields)
        self.assertNotIn("q_additional_info", form_fields)
        self.assertEqual(form_fields["q_additional_information"]["value"], "Newer note")

        resp_post = self.client.post(
            reverse("api-membership-request-resubmit", args=[req.pk]),
            data={
                "q_domain": "https://mirror.example.org",
                "q_pull_request": "https://github.com/AlmaLinux/mirrors/pull/123",
                "q_additional_information": "Newest note",
            },
        )

        self.assertEqual(resp_post.status_code, 200)
        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.pending)
        self.assertIsNone(req.on_hold_at)

        clarification_items = [
            item
            for item in req.responses
            if isinstance(item, dict)
            and any(
                str(key).strip().lower() in {"additional info", "additional information"}
                for key in item
            )
        ]
        self.assertEqual(clarification_items, [{"Additional information": "Newest note"}])

    def test_mirror_rfi_form_falls_back_to_canonical_clarification_when_alias_blank(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="mirror",
            defaults={
                "name": "Mirror",
                "group_cn": "almalinux-mirror",
                "category_id": "mirror",
                "sort_order": 0,
                "enabled": True,
            },
        )

        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="mirror",
            status=MembershipRequest.Status.on_hold,
            on_hold_at=timezone.now(),
            responses=[
                {"Domain": "https://mirror.example.org"},
                {"Pull request": "https://github.com/AlmaLinux/mirrors/pull/123"},
                {"Additional info": "Primary EU mirror"},
                {"Additional information": "   "},
            ],
        )

        self._add_freeipa_user(username="alice", email="alice@example.com")
        login_as_freeipa(self.client, "alice")

        detail_payload = self._detail_api_payload(req.pk)
        form_fields = {
            field["name"]: field
            for field in detail_payload["self_service"]["form"]["fields"]
        }
        self.assertIn("q_additional_information", form_fields)
        self.assertNotIn("q_additional_info", form_fields)
        self.assertEqual(form_fields["q_additional_information"]["value"], "Primary EU mirror")

    def test_membership_request_self_readonly_shows_legacy_additional_information_key(self) -> None:
        from core.models import MembershipType, Organization

        MembershipType.objects.update_or_create(
            code="org",
            defaults={
                "name": "Organization",
                "group_cn": "almalinux-org",
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )

        org = Organization.objects.create(name="Acme", representative="bob")
        req = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="org",
            status=MembershipRequest.Status.pending,
            responses=[{"Additional Information": "Legacy details"}],
        )

        self._add_freeipa_user(username="bob", email="bob@example.com")
        login_as_freeipa(self.client, "bob")

        detail_payload = self._detail_api_payload(req.pk)
        matching_row = next(
            row
            for row in detail_payload["request"]["responses"]
            if row["question"].strip().lower() == "additional information"
        )
        self.assertEqual(matching_row["answer_text"], "Legacy details")

    def test_membership_request_self_readonly_prefers_canonical_additional_information_without_rewriting_rows(self) -> None:
        from core.models import MembershipType, Organization

        MembershipType.objects.update_or_create(
            code="org",
            defaults={
                "name": "Organization",
                "group_cn": "almalinux-org",
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )

        org = Organization.objects.create(name="Acme Canonical", representative="bob-canonical")
        original_responses = [
            {"Additional information": "Canonical details"},
            {"Additional info": "Legacy details"},
        ]
        req = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="org",
            status=MembershipRequest.Status.pending,
            responses=original_responses,
        )

        self._add_freeipa_user(username="bob-canonical", email="bob-canonical@example.com")
        login_as_freeipa(self.client, "bob-canonical")

        detail_payload = self._detail_api_payload(req.pk)
        matching_row = next(
            row for row in detail_payload["request"]["responses"] if row["question"] == "Additional information"
        )
        self.assertEqual(matching_row["answer_text"], "Canonical details")

        req.refresh_from_db()
        self.assertEqual(req.responses, original_responses)

    def test_user_can_edit_on_hold_request_and_submit_returns_to_pending(self) -> None:
        from core.models import MembershipLog, MembershipType, Note

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.on_hold,
            on_hold_at=timezone.now(),
            responses=[{"Contributions": "Old"}],
        )

        self._add_freeipa_user(username="alice", email="alice@example.com")

        login_as_freeipa(self.client, "alice")

        resp_post = self.client.post(
            reverse("api-membership-request-resubmit", args=[req.pk]),
            data={
                "q_contributions": "Updated",
                "q_additional_information": "More details.",
            },
        )

        self.assertEqual(resp_post.status_code, 200)
        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.pending)
        self.assertIsNone(req.on_hold_at)
        self.assertTrue(
            MembershipLog.objects.filter(
                membership_request=req,
                actor_username="alice",
                action=MembershipLog.Action.resubmitted,
            ).exists()
        )
        self.assertTrue(
            Note.objects.filter(
                membership_request=req,
                username="alice",
                action__type="request_resubmitted",
            ).exists()
        )

    def test_resubmitted_note_action_stores_full_old_responses_only(self) -> None:
        from core.models import MembershipType, Note

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        long_old_text = "Legacy details " + ("x" * 4096)
        old_responses = [
            {"Contributions": "Old"},
            {"Additional info": long_old_text},
        ]
        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.on_hold,
            on_hold_at=timezone.now(),
            responses=old_responses,
        )

        self._add_freeipa_user(username="alice", email="alice@example.com")
        login_as_freeipa(self.client, "alice")

        resp_post = self.client.post(
            reverse("api-membership-request-resubmit", args=[req.pk]),
            data={
                "q_contributions": "Updated",
                "q_additional_information": "Updated details",
            },
        )

        self.assertEqual(resp_post.status_code, 200)

        note = Note.objects.get(
            membership_request=req,
            username="alice",
            action__type="request_resubmitted",
        )
        assert isinstance(note.action, dict)
        self.assertEqual(set(note.action.keys()), {"type", "old_responses"})
        self.assertEqual(note.action["type"], "request_resubmitted")
        old_snapshot = note.action["old_responses"]
        self.assertEqual(old_snapshot[0]["Contributions"], "Old")
        self.assertEqual(old_snapshot[1]["Additional information"], long_old_text)

    def test_user_cannot_resubmit_on_hold_request_without_changes(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.on_hold,
            on_hold_at=timezone.now(),
            responses=[{"Contributions": "Same"}],
        )

        self._add_freeipa_user(username="alice", email="alice@example.com")

        login_as_freeipa(self.client, "alice")
        resp_post = self.client.post(
            reverse("api-membership-request-resubmit", args=[req.pk]),
            data={
                "q_contributions": "Same",
                "q_additional_information": "",
            },
        )

        self.assertEqual(resp_post.status_code, 400)
        [form_error] = resp_post.json()["errors"]["__all__"]
        self.assertIn("Please update your request before resubmitting it", form_error)
        self.assertNotIn("['", form_error)

        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.on_hold)
        self.assertIsNotNone(req.on_hold_at)
        self.assertEqual(req.responses, [{"Contributions": "Same"}])

    def test_on_hold_self_service_page_offers_rescind_action(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )

        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.on_hold,
            on_hold_at=timezone.now(),
            responses=[{"Contributions": "Old"}],
        )

        self._add_freeipa_user(username="alice", email="alice@example.com")
        login_as_freeipa(self.client, "alice")

        resp = self.client.get(reverse("membership-request-detail", args=[req.pk]))
        self.assertEqual(resp.status_code, 200)
        payload = self._detail_api_payload(req.pk)
        self.assertContains(resp, 'data-membership-request-detail-root=""')
        self.assertTrue(payload["self_service"]["can_rescind"])
        self.assertNotIn("rescind_url", payload["self_service"])
        self.assertContains(
            resp,
            f'data-membership-request-detail-rescind-url="{reverse("api-membership-request-rescind", args=[req.pk])}"',
        )

    def test_on_hold_self_service_page_shows_committee_contact_email(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )

        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.on_hold,
            on_hold_at=timezone.now(),
            responses=[{"Contributions": "Old"}],
        )

        self._add_freeipa_user(username="alice", email="alice@example.com")
        login_as_freeipa(self.client, "alice")

        resp = self.client.get(reverse("membership-request-detail", args=[req.pk]))
        self.assertEqual(resp.status_code, 200)
        payload = self._detail_api_payload(req.pk)
        self.assertEqual(payload["self_service"]["committee_email"], settings.MEMBERSHIP_COMMITTEE_EMAIL)
        self.assertContains(
            resp,
            f'data-membership-request-detail-resubmit-url="{reverse("api-membership-request-resubmit", args=[req.pk])}"',
        )

    def test_on_hold_self_service_page_uses_modal_confirmation_for_rescind(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )

        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.on_hold,
            on_hold_at=timezone.now(),
            responses=[{"Contributions": "Old"}],
        )

        self._add_freeipa_user(username="alice", email="alice@example.com")
        login_as_freeipa(self.client, "alice")

        resp = self.client.get(reverse("membership-request-detail", args=[req.pk]))
        self.assertEqual(resp.status_code, 200)
        payload = self._detail_api_payload(req.pk)
        self.assertTrue(payload["self_service"]["can_rescind"])
        self.assertNotIn("rescind_url", payload["self_service"])
        self.assertContains(
            resp,
            f'data-membership-request-detail-rescind-url="{reverse("api-membership-request-rescind", args=[req.pk])}"',
        )

    def test_rfi_custom_email_returns_send_mail_prefill_with_recipient_and_template(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )

        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        self._add_freeipa_user(
            username="reviewer",
            email="reviewer@example.com",
            groups=[committee_cn],
            first_name="Reviewer",
            last_name="User",
        )
        self._add_freeipa_user(
            username="alice",
            email="alice@example.com",
            groups=[],
            first_name="Alice",
            last_name="User",
        )

        login_as_freeipa(self.client, "reviewer")
        with patch("core.membership_request_workflow.queue_templated_email", autospec=True) as send_mock:
            resp = self.client.post(
                reverse("api-membership-request-rfi", args=[req.pk]),
                data={"rfi_message": "Please clarify.", "custom_email": "1"},
            )

        self.assertEqual(resp.status_code, 200)
        send_mail = resp.json()["send_mail"]
        self.assertEqual(send_mail["type"], "users")
        self.assertEqual(send_mail["to"], "alice")
        self.assertEqual(send_mail["template"], settings.MEMBERSHIP_REQUEST_RFI_EMAIL_TEMPLATE_NAME)
        self.assertEqual(send_mail["action_status"], "on_hold")
        self.assertEqual(send_mail["reply_to"], settings.MEMBERSHIP_COMMITTEE_EMAIL)
        self.assertEqual(send_mail["context"]["rfi_message"], "Please clarify.")
        self.assertEqual(send_mail["context"]["membership_request_id"], str(req.pk))
        send_mock.assert_not_called()
        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.on_hold)

    def test_rfi_custom_email_returns_send_mail_prefill_even_without_rfi_message(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )

        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        self._add_freeipa_user(
            username="reviewer",
            email="reviewer@example.com",
            groups=[committee_cn],
            first_name="Reviewer",
            last_name="User",
        )
        self._add_freeipa_user(
            username="alice",
            email="alice@example.com",
            groups=[],
            first_name="Alice",
            last_name="User",
        )

        login_as_freeipa(self.client, "reviewer")
        resp = self.client.post(
            reverse("api-membership-request-rfi", args=[req.pk]),
            data={"rfi_message": "", "custom_email": "1"},
        )

        self.assertEqual(resp.status_code, 200)
        send_mail = resp.json()["send_mail"]
        self.assertEqual(send_mail["type"], "users")
        self.assertEqual(send_mail["to"], "alice")
        self.assertEqual(send_mail["template"], settings.MEMBERSHIP_REQUEST_RFI_EMAIL_TEMPLATE_NAME)

    def test_rfi_without_message_is_rejected_for_the_standard_email(self) -> None:
        """The standard RFI email needs a message; only the custom-email path may leave it empty."""

        from core.models import MembershipLog, MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )

        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        self._add_freeipa_user(
            username="reviewer",
            email="reviewer@example.com",
            groups=[committee_cn],
            first_name="Reviewer",
            last_name="User",
        )
        self._add_freeipa_user(
            username="alice",
            email="alice@example.com",
            groups=[],
            first_name="Alice",
            last_name="User",
        )

        login_as_freeipa(self.client, "reviewer")

        with patch("core.membership_request_workflow.queue_templated_email", autospec=True) as send_mock:
            responses = [
                self.client.post(reverse("api-membership-request-rfi", args=[req.pk]), data={"rfi_message": message})
                for message in ("   ", "")
            ]

        for api_resp in responses:
            self.assertEqual(api_resp.status_code, 400)
            self.assertEqual(api_resp.json()["error"], "Enter the message for the request for information.")

        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.pending)
        self.assertFalse(MembershipLog.objects.filter(membership_request=req, action=MembershipLog.Action.on_hold).exists())
        send_mock.assert_not_called()

    def test_user_can_rescind_pending_request(self) -> None:
        from core.models import MembershipLog, MembershipType, Note

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )

        self._add_freeipa_user(username="alice", email="alice@example.com")

        login_as_freeipa(self.client, "alice")
        resp = self.client.post(reverse("api-membership-request-rescind", args=[req.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"ok": True})

        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.rescinded)
        self.assertEqual(req.decided_by_username, "alice")
        self.assertIsNotNone(req.decided_at)

        self.assertTrue(
            MembershipLog.objects.filter(
                membership_request=req,
                actor_username="alice",
                action=MembershipLog.Action.rescinded,
            ).exists()
        )
        self.assertTrue(
            Note.objects.filter(
                membership_request=req,
                username="alice",
                action__type="request_rescinded",
            ).exists()
        )

    def test_rescind_api_rejects_get(self) -> None:
        self._add_freeipa_user(username="alice", email="alice@example.com")
        login_as_freeipa(self.client, "alice")

        resp = self.client.get(reverse("api-membership-request-rescind", args=[1]))
        self.assertEqual(resp.status_code, 405)

    def test_rescind_already_decided_request_shows_error_not_500(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.rescinded,
            decided_at=timezone.now(),
            decided_by_username="alice",
        )

        self._add_freeipa_user(username="alice", email="alice@example.com")
        login_as_freeipa(self.client, "alice")

        resp = self.client.post(reverse("api-membership-request-rescind", args=[req.pk]))
        self.assertEqual(resp.status_code, 400)
        payload = resp.json()
        self.assertFalse(payload["ok"])
        self.assertTrue("cannot" in payload["error"].lower() or "rescinded" in payload["error"].lower())

    def test_membership_action_api_urls_are_registered_under_singular_request_path(self) -> None:
        request_id = 42

        self.assertEqual(
            reverse("api-membership-request-approve", args=[request_id]),
            f"/api/v1/membership/request/{request_id}/approve",
        )
        self.assertEqual(
            reverse("api-membership-request-approve-on-hold", args=[request_id]),
            f"/api/v1/membership/request/{request_id}/approve-on-hold",
        )
        self.assertEqual(
            reverse("api-membership-request-reject", args=[request_id]),
            f"/api/v1/membership/request/{request_id}/reject",
        )
        self.assertEqual(
            reverse("api-membership-request-rfi", args=[request_id]),
            f"/api/v1/membership/request/{request_id}/rfi",
        )
        self.assertEqual(
            reverse("api-membership-request-ignore", args=[request_id]),
            f"/api/v1/membership/request/{request_id}/ignore",
        )
        self.assertEqual(
            reverse("api-membership-request-reopen", args=[request_id]),
            f"/api/v1/membership/request/{request_id}/reopen",
        )
        self.assertEqual(
            reverse("api-membership-requests-bulk"),
            "/api/v1/membership/requests/bulk",
        )

    def test_membership_action_api_endpoints_return_json_success(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        pending_req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )
        on_hold_req = MembershipRequest.objects.create(
            requested_username="bob",
            membership_type_id="individual",
            status=MembershipRequest.Status.on_hold,
            on_hold_at=timezone.now(),
        )
        ignored_req = MembershipRequest.objects.create(
            requested_username="carol",
            membership_type_id="individual",
            status=MembershipRequest.Status.ignored,
            decided_at=timezone.now(),
            decided_by_username="reviewer",
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        self._add_freeipa_user(
            username="reviewer",
            email="reviewer@example.com",
            groups=[committee_cn],
            first_name="Reviewer",
            last_name="User",
        )
        login_as_freeipa(self.client, "reviewer")

        with (
            patch("core.views_membership.committee.approve_membership_request", autospec=True) as approve_mock,
            patch("core.views_membership.committee.approve_on_hold_membership_request", autospec=True) as approve_on_hold_mock,
            patch("core.views_membership.committee.reject_membership_request", autospec=True, return_value=(None, None)) as reject_mock,
            patch("core.views_membership.committee.put_membership_request_on_hold", autospec=True, return_value=(None, None)) as rfi_mock,
            patch("core.views_membership.committee.ignore_membership_request", autospec=True) as ignore_mock,
            patch("core.views_membership.committee.reopen_ignored_membership_request", autospec=True) as reopen_mock,
        ):
            approve_resp = self.client.post(reverse("api-membership-request-approve", args=[pending_req.pk]))
            approve_on_hold_resp = self.client.post(
                reverse("api-membership-request-approve-on-hold", args=[on_hold_req.pk]),
                data={"justification": "Urgent policy exception."},
            )
            reject_resp = self.client.post(
                reverse("api-membership-request-reject", args=[pending_req.pk]),
                data={"reason": "Missing sponsor details."},
            )
            rfi_resp = self.client.post(
                reverse("api-membership-request-rfi", args=[pending_req.pk]),
                data={"rfi_message": "Please add your contribution links."},
            )
            ignore_resp = self.client.post(reverse("api-membership-request-ignore", args=[pending_req.pk]))
            reopen_resp = self.client.post(reverse("api-membership-request-reopen", args=[ignored_req.pk]))

        for response in (
            approve_resp,
            approve_on_hold_resp,
            reject_resp,
            rfi_resp,
            ignore_resp,
            reopen_resp,
        ):
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json().get("ok"), True)

        approve_mock.assert_called_once()
        approve_on_hold_mock.assert_called_once_with(
            request_id=on_hold_req.pk,
            actor_username="reviewer",
            justification="Urgent policy exception.",
            on_group_sync_failed=ANY,
        )
        reject_mock.assert_called_once()
        rfi_mock.assert_called_once()
        ignore_mock.assert_called_once()
        reopen_mock.assert_called_once()

    def test_membership_action_api_endpoints_read_json_bodies(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        pending_req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )
        on_hold_req = MembershipRequest.objects.create(
            requested_username="bob",
            membership_type_id="individual",
            status=MembershipRequest.Status.on_hold,
            on_hold_at=timezone.now(),
        )
        self._add_freeipa_user(
            username="reviewer",
            email="reviewer@example.com",
            groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
        )
        login_as_freeipa(self.client, "reviewer")

        def post_json(url_name: str, pk: int, body: dict[str, str]) -> object:
            return self.client.post(reverse(url_name, args=[pk]), data=body, content_type="application/json")

        with (
            patch("core.views_membership.committee.approve_on_hold_membership_request", autospec=True) as approve_on_hold_mock,
            patch("core.views_membership.committee.reject_membership_request", autospec=True, return_value=(None, None)) as reject_mock,
            patch("core.views_membership.committee.put_membership_request_on_hold", autospec=True, return_value=(None, None)) as rfi_mock,
        ):
            responses = [
                post_json("api-membership-request-approve-on-hold", on_hold_req.pk, {"justification": "Urgent."}),
                post_json("api-membership-request-reject", pending_req.pk, {"reason": "Missing details."}),
                post_json("api-membership-request-rfi", pending_req.pk, {"rfi_message": "Add links."}),
                post_json("api-membership-request-notes-add", pending_req.pk, {"message": "Looks good."}),
            ]

        for response in responses:
            self.assertEqual((response.status_code, response.json().get("ok")), (200, True), response.json())
        self.assertEqual(approve_on_hold_mock.call_args.kwargs["justification"], "Urgent.")
        self.assertEqual(reject_mock.call_args.kwargs["rejection_reason"], "Missing details.")
        self.assertEqual(rfi_mock.call_args.kwargs["rfi_message"], "Add links.")
        self.assertTrue(pending_req.notes.filter(content="Looks good.").exists())

    def test_membership_action_api_rejects_get_requests(self) -> None:
        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        self._add_freeipa_user(
            username="reviewer",
            email="reviewer@example.com",
            groups=[committee_cn],
            first_name="Reviewer",
            last_name="User",
        )
        login_as_freeipa(self.client, "reviewer")

        response = self.client.get(reverse("api-membership-requests-bulk"))

        self.assertEqual(response.status_code, 405)
        self.assertEqual(response.json(), {"ok": False, "error": "Method not allowed."})

    def test_membership_bulk_api_accepts_pending_json_payload(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        pending_req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        self._add_freeipa_user(
            username="reviewer",
            email="reviewer@example.com",
            groups=[committee_cn],
            first_name="Reviewer",
            last_name="User",
        )
        login_as_freeipa(self.client, "reviewer")

        with patch(
            "core.views_membership.committee.approve_membership_request",
            autospec=True,
        ) as approve_mock:
            response = self.client.post(
                reverse("api-membership-requests-bulk"),
                data=json.dumps(
                    {
                        "bulk_scope": "pending",
                        "bulk_action": "approve",
                        "selected": [pending_req.pk],
                    }
                ),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        approve_mock.assert_called_once()

    def test_membership_bulk_api_accepts_pending_json_accept_alias_payload(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        pending_req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        self._add_freeipa_user(
            username="reviewer",
            email="reviewer@example.com",
            groups=[committee_cn],
            first_name="Reviewer",
            last_name="User",
        )
        login_as_freeipa(self.client, "reviewer")

        with patch(
            "core.views_membership.committee.approve_membership_request",
            autospec=True,
        ) as approve_mock:
            response = self.client.post(
                reverse("api-membership-requests-bulk"),
                data=json.dumps(
                    {
                        "bulk_scope": "pending",
                        "bulk_action": "accept",
                        "selected": [pending_req.pk],
                    }
                ),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        approve_mock.assert_called_once()

    def test_membership_bulk_api_accepts_on_hold_json_payload(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        on_hold_req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.on_hold,
            on_hold_at=timezone.now(),
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        self._add_freeipa_user(
            username="reviewer",
            email="reviewer@example.com",
            groups=[committee_cn],
            first_name="Reviewer",
            last_name="User",
        )
        login_as_freeipa(self.client, "reviewer")

        with patch(
            "core.views_membership.committee.ignore_membership_request",
            autospec=True,
        ) as ignore_mock:
            response = self.client.post(
                reverse("api-membership-requests-bulk"),
                data=json.dumps(
                    {
                        "bulk_scope": "on_hold",
                        "bulk_action": "ignore",
                        "selected": [on_hold_req.pk],
                    }
                ),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        ignore_mock.assert_called_once()

    def test_membership_bulk_api_accepts_on_hold_reject_json_payload(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        on_hold_req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.on_hold,
            on_hold_at=timezone.now(),
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        self._add_freeipa_user(
            username="reviewer",
            email="reviewer@example.com",
            groups=[committee_cn],
            first_name="Reviewer",
            last_name="User",
        )
        login_as_freeipa(self.client, "reviewer")

        with patch(
            "core.views_membership.committee.reject_membership_request",
            autospec=True,
            return_value=(None, None),
        ) as reject_mock:
            response = self.client.post(
                reverse("api-membership-requests-bulk"),
                data=json.dumps(
                    {
                        "bulk_scope": "on_hold",
                        "bulk_action": "reject",
                        "selected": [on_hold_req.pk],
                    }
                ),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        reject_mock.assert_called_once()

    def test_membership_bulk_api_rejects_on_hold_json_accept_alias_payload(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        on_hold_req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.on_hold,
            on_hold_at=timezone.now(),
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        self._add_freeipa_user(
            username="reviewer",
            email="reviewer@example.com",
            groups=[committee_cn],
            first_name="Reviewer",
            last_name="User",
        )
        login_as_freeipa(self.client, "reviewer")

        with patch(
            "core.views_membership.committee.approve_membership_request",
            autospec=True,
        ) as approve_mock:
            response = self.client.post(
                reverse("api-membership-requests-bulk"),
                data=json.dumps(
                    {
                        "bulk_scope": "on_hold",
                        "bulk_action": "accept",
                        "selected": [on_hold_req.pk],
                    }
                ),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"ok": False, "error": "Choose a valid bulk action for on-hold requests."})
        approve_mock.assert_not_called()

    def test_membership_bulk_api_rejects_on_hold_json_raw_approve_payload(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        on_hold_req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.on_hold,
            on_hold_at=timezone.now(),
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        self._add_freeipa_user(
            username="reviewer",
            email="reviewer@example.com",
            groups=[committee_cn],
            first_name="Reviewer",
            last_name="User",
        )
        login_as_freeipa(self.client, "reviewer")

        with patch(
            "core.views_membership.committee.approve_membership_request",
            autospec=True,
        ) as approve_mock:
            response = self.client.post(
                reverse("api-membership-requests-bulk"),
                data=json.dumps(
                    {
                        "bulk_scope": "on_hold",
                        "bulk_action": "approve",
                        "selected": [on_hold_req.pk],
                    }
                ),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"ok": False, "error": "Choose a valid bulk action for on-hold requests."})
        approve_mock.assert_not_called()

    def test_membership_bulk_api_parses_selected_ids_from_json_array(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        first_req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )
        second_req = MembershipRequest.objects.create(
            requested_username="bob",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        self._add_freeipa_user(
            username="reviewer",
            email="reviewer@example.com",
            groups=[committee_cn],
            first_name="Reviewer",
            last_name="User",
        )
        login_as_freeipa(self.client, "reviewer")

        with patch(
            "core.views_membership.committee.reject_membership_request",
            autospec=True,
            return_value=(None, None),
        ) as reject_mock:
            response = self.client.post(
                reverse("api-membership-requests-bulk"),
                data=json.dumps(
                    {
                        "bulk_scope": "pending",
                        "bulk_action": "reject",
                        "selected": [str(first_req.pk), second_req.pk, "not-an-int"],
                    }
                ),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        self.assertEqual(reject_mock.call_count, 2)
        called_request_ids = sorted(
            call.kwargs["membership_request"].pk for call in reject_mock.call_args_list
        )
        self.assertEqual(called_request_ids, [first_req.pk, second_req.pk])

    def test_membership_bulk_api_accepts_pending_ignore_json_payload(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        pending_req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        self._add_freeipa_user(
            username="reviewer",
            email="reviewer@example.com",
            groups=[committee_cn],
            first_name="Reviewer",
            last_name="User",
        )
        login_as_freeipa(self.client, "reviewer")

        with patch(
            "core.views_membership.committee.ignore_membership_request",
            autospec=True,
        ) as ignore_mock:
            response = self.client.post(
                reverse("api-membership-requests-bulk"),
                data=json.dumps(
                    {
                        "bulk_scope": "pending",
                        "bulk_action": "ignore",
                        "selected": [pending_req.pk],
                    }
                ),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        ignore_mock.assert_called_once()

    def test_membership_bulk_api_rejects_on_hold_accept_alias_payload(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        on_hold_req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.on_hold,
            on_hold_at=timezone.now(),
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        self._add_freeipa_user(
            username="reviewer",
            email="reviewer@example.com",
            groups=[committee_cn],
            first_name="Reviewer",
            last_name="User",
        )
        login_as_freeipa(self.client, "reviewer")

        with patch(
            "core.views_membership.committee.approve_membership_request",
            autospec=True,
        ) as approve_mock:
            response = self.client.post(
                reverse("api-membership-requests-bulk"),
                data={
                    "bulk_scope": "on_hold",
                    "bulk_action": "accept",
                    "selected": [str(on_hold_req.pk)],
                },
            )

        self.assertEqual(response.status_code, 400)
        approve_mock.assert_not_called()
        self.assertEqual(response.json()["error"], "Choose a valid bulk action for on-hold requests.")

    def test_membership_bulk_api_rejects_on_hold_raw_approve_payload(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        on_hold_req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.on_hold,
            on_hold_at=timezone.now(),
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        self._add_freeipa_user(
            username="reviewer",
            email="reviewer@example.com",
            groups=[committee_cn],
            first_name="Reviewer",
            last_name="User",
        )
        login_as_freeipa(self.client, "reviewer")

        with patch(
            "core.views_membership.committee.approve_membership_request",
            autospec=True,
        ) as approve_mock:
            response = self.client.post(
                reverse("api-membership-requests-bulk"),
                data={
                    "bulk_scope": "on_hold",
                    "bulk_action": "approve",
                    "selected": [str(on_hold_req.pk)],
                },
            )

        self.assertEqual(response.status_code, 400)
        approve_mock.assert_not_called()
        self.assertEqual(response.json()["error"], "Choose a valid bulk action for on-hold requests.")

    def test_membership_bulk_api_preserves_form_encoded_payloads(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        pending_req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        self._add_freeipa_user(
            username="reviewer",
            email="reviewer@example.com",
            groups=[committee_cn],
            first_name="Reviewer",
            last_name="User",
        )
        login_as_freeipa(self.client, "reviewer")

        with patch(
            "core.views_membership.committee.approve_membership_request",
            autospec=True,
        ) as approve_mock:
            response = self.client.post(
                reverse("api-membership-requests-bulk"),
                data={
                    "bulk_scope": "pending",
                    "bulk_action": "approve",
                    "selected": [str(pending_req.pk)],
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        approve_mock.assert_called_once()

    def test_membership_bulk_api_processes_all_selected_ids_from_form_payload(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        first_req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )
        second_req = MembershipRequest.objects.create(
            requested_username="bob",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        self._add_freeipa_user(
            username="reviewer",
            email="reviewer@example.com",
            groups=[committee_cn],
            first_name="Reviewer",
            last_name="User",
        )
        login_as_freeipa(self.client, "reviewer")

        with patch(
            "core.views_membership.committee.reject_membership_request",
            autospec=True,
            return_value=(None, None),
        ) as reject_mock:
            response = self.client.post(
                reverse("api-membership-requests-bulk"),
                data={
                    "bulk_scope": "pending",
                    "bulk_action": "reject",
                    "selected": [str(first_req.pk), str(second_req.pk)],
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        self.assertEqual(reject_mock.call_count, 2)
        called_request_ids = sorted(
            call.kwargs["membership_request"].pk for call in reject_mock.call_args_list
        )
        self.assertEqual(called_request_ids, [first_req.pk, second_req.pk])

    def test_membership_bulk_api_malformed_json_uses_existing_selected_validation(self) -> None:
        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        self._add_freeipa_user(
            username="reviewer",
            email="reviewer@example.com",
            groups=[committee_cn],
            first_name="Reviewer",
            last_name="User",
        )
        login_as_freeipa(self.client, "reviewer")

        response = self.client.post(
            reverse("api-membership-requests-bulk"),
            data='{"bulk_scope": "pending",',
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(),
            {"ok": False, "error": "Select one or more requests first."},
        )

    def test_membership_rescind_requires_ownership(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )

        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )

        self._add_freeipa_user(username="alice", email="alice@example.com")
        self._add_freeipa_user(username="bob", email="bob@example.com")

        with patch("core.views_membership.user.rescind_membership_request", autospec=True) as rescind_mock:
            login_as_freeipa(self.client, "alice")
            ok_response = self.client.post(reverse("api-membership-request-rescind", args=[req.pk]))
            self.assertEqual(ok_response.status_code, 200)
            rescind_mock.assert_called_once()

            login_as_freeipa(self.client, "bob")
            not_found_response = self.client.post(reverse("api-membership-request-rescind", args=[req.pk]))
            self.assertEqual(not_found_response.status_code, 404)
            self.assertEqual(not_found_response.json(), {"ok": False, "error": "Membership request not found."})

    def _individual_request_with_reviewer(self, *, status: str = MembershipRequest.Status.pending) -> MembershipRequest:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={"name": "Individual", "group_cn": "almalinux-individual", "category_id": "individual", "enabled": True},
        )
        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=status,
            responses=[{"Contributions": "Packaging."}],
        )
        self._add_freeipa_user(username="alice", email="alice@example.com")
        self._add_freeipa_user(
            username="reviewer", email="reviewer@example.com", groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]
        )
        return req

    def test_committee_free_text_input_is_capped(self) -> None:
        too_long = "x" * 5001
        pending = self._individual_request_with_reviewer()
        self._add_freeipa_user(username="bob", email="bob@example.com")
        on_hold = MembershipRequest.objects.create(
            requested_username="bob",
            membership_type_id="individual",
            status=MembershipRequest.Status.on_hold,
            responses=[{"Contributions": "Packaging."}],
        )
        login_as_freeipa(self.client, "reviewer")

        for route, req, data in (
            ("api-membership-request-rfi", pending, {"rfi_message": too_long}),
            ("api-membership-request-reject", pending, {"reason": too_long}),
            ("api-membership-request-notes-add", pending, {"message": too_long}),
            ("api-membership-request-approve-on-hold", on_hold, {"justification": too_long}),
        ):
            with self.subTest(route=route):
                response = self.client.post(reverse(route, args=[req.pk]), data=data)
                self.assertEqual(response.status_code, 400)
        pending.refresh_from_db()
        on_hold.refresh_from_db()
        self.assertEqual(pending.status, MembershipRequest.Status.pending)
        self.assertEqual(on_hold.status, MembershipRequest.Status.on_hold)

    def test_resubmit_cannot_blank_a_required_answer(self) -> None:
        req = self._individual_request_with_reviewer(status=MembershipRequest.Status.on_hold)
        login_as_freeipa(self.client, "alice")

        response = self.client.post(
            reverse("api-membership-request-resubmit", args=[req.pk]),
            data={"q_contributions": "  ", "q_additional_information": "More."},
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()["errors"]), ["q_contributions"])
        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.on_hold)

    def test_resubmit_answers_are_capped(self) -> None:
        req = self._individual_request_with_reviewer(status=MembershipRequest.Status.on_hold)
        login_as_freeipa(self.client, "alice")

        response = self.client.post(
            reverse("api-membership-request-resubmit", args=[req.pk]), data={"q_contributions": "x" * 5001}
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()["errors"]), ["q_contributions"])
