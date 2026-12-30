import datetime
import importlib
import json
from types import SimpleNamespace
from unittest.mock import patch

import requests
from django.conf import settings
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from post_office.models import Email

from core import mail_runs
from core.freeipa.user import FreeIPAUser
from core.models import AccountInvitation, AccountInvitationSend, FreeIPAPermissionGrant, MailRunKind, Organization
from core.permissions import ASTRA_ADD_MEMBERSHIP
from core.tests.utils_test_data import (
    camel_case_key_paths,
    deliver_mail_runs_inline,
    ensure_core_categories,
    grant_permission,
    login_as_freeipa,
    make_freeipa_user,
    patch_freeipa_users,
)
from core.views_utils import MSG_SERVICE_UNAVAILABLE


class AccountInvitationsApiTests(TestCase):
    """RED tests defining the invitation API contract for Vue/REST migration."""

    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        grant_permission(
            settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
            ASTRA_ADD_MEMBERSHIP,
            principal_type=FreeIPAPermissionGrant.PrincipalType.group,
        )

    def _committee_user(self) -> FreeIPAUser:
        return make_freeipa_user(
            "committee",
            email="committee@example.com",
            groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
        )

    def _page_query(self, *, length: int) -> dict[str, str]:
        """Build a valid page query for invitation list endpoints."""
        return {"page": "1", "page_size": str(length)}

    def _assert_authenticated_permission_denied(
        self,
        *,
        method: str,
        url: str,
        data: dict[str, object] | None = None,
        content_type: str | None = None,
    ) -> None:
        login_as_freeipa(self.client, "unprivileged")
        unprivileged_user = make_freeipa_user(
            "unprivileged",
            email="unprivileged@example.com",
            groups=[],
        )

        client_method = getattr(self.client, method)
        request_kwargs: dict[str, object] = {"HTTP_ACCEPT": "application/json"}
        if data is not None:
            request_kwargs["data"] = data
        if content_type is not None:
            request_kwargs["content_type"] = content_type

        with patch_freeipa_users(unprivileged_user):
            response = client_method(url, **request_kwargs)

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["error"], "Permission denied.")

    # === Pending Invitations List Endpoint ===

    def test_pending_invitations_detail_endpoint_requires_permission(self) -> None:
        self._assert_authenticated_permission_denied(
            method="get",
            url=reverse("api-account-invitations-pending-detail"),
            data=self._page_query(length=50),
        )

    def test_pending_invitations_row_includes_required_fields(self) -> None:
        """Pending invitation rows must include email, full_name, note, status fields for parity."""
        login_as_freeipa(self.client, "committee")
        organization = Organization.objects.create(
            name="Test Org",
            business_contact_email="contact@example.com",
        )
        invitation = AccountInvitation.objects.create(
            email="pending@example.com",
            full_name="Full Name",
            note="Test note",
            invited_by_username="committee",
            organization=organization,
            invited_at=timezone.now(),
        )

        with patch_freeipa_users(self._committee_user()):
            response = self.client.get(
                reverse("api-account-invitations-pending-detail"),
                data=self._page_query(length=50),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        row = response.json()["data"][0]
        self.assertEqual(row["invitation_id"], invitation.pk)
        self.assertEqual(row["email"], "pending@example.com")
        self.assertEqual(row["full_name"], "Full Name")
        self.assertEqual(row["note"], "Test note")
        self.assertEqual(row["status"], "pending")
        self.assertEqual(row["invited_by_username"], "committee")
        self.assertIsNotNone(row["invited_at"])
        if invitation.organization_id:
            self.assertEqual(row["organization_id"], organization.pk)
            self.assertEqual(row["organization_name"], "Test Org")

    def test_pending_invitations_detail_endpoint_derives_send_stats_from_queued_sends(self) -> None:
        login_as_freeipa(self.client, "committee")
        invited_at = timezone.now()
        last_sent_at = invited_at + datetime.timedelta(hours=2)
        invitation = AccountInvitation.objects.create(
            email="pending@example.com",
            full_name="Full Name",
            note="Test note",
            invited_by_username="committee",
            invited_at=invited_at,
        )
        invitation.refresh_from_db()
        for sent_at, result in (
            (invited_at + datetime.timedelta(hours=1), AccountInvitationSend.Result.queued),
            (last_sent_at, AccountInvitationSend.Result.queued),
            (last_sent_at + datetime.timedelta(hours=1), AccountInvitationSend.Result.failed),
        ):
            AccountInvitationSend.objects.create(
                invitation=invitation,
                sent_by_username="committee",
                sent_at=sent_at,
                template_name="account-invite",
                result=result,
            )

        with patch_freeipa_users(self._committee_user()):
            response = self.client.get(
                reverse("api-account-invitations-pending-detail"),
                data=self._page_query(length=50),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        row = response.json()["data"][0]
        self.assertEqual(row["invitation_id"], invitation.pk)
        self.assertEqual(row["invited_at"], invitation.invited_at.isoformat())
        self.assertEqual(row["send_count"], 2)
        self.assertEqual(row["last_sent_at"], last_sent_at.isoformat())

    def test_pending_invitations_detail_endpoint_lists_only_pending(self) -> None:
        login_as_freeipa(self.client, "committee")
        AccountInvitation.objects.create(
            email="pending-match@example.com",
            invited_by_username="committee",
        )
        AccountInvitation.objects.create(
            email="pending-other@example.com",
            invited_by_username="committee",
        )
        AccountInvitation.objects.create(
            email="accepted@example.com",
            invited_by_username="committee",
            accepted_at=timezone.now(),
            accepted_username="accepteduser",
        )
        AccountInvitation.objects.create(
            email="dismissed@example.com",
            invited_by_username="committee",
            dismissed_at=timezone.now(),
            dismissed_by_username="committee",
        )

        query = self._page_query(length=1)
        query["page"] = "2"

        with patch_freeipa_users(self._committee_user()):
            response = self.client.get(
                reverse("api-account-invitations-pending-detail"),
                data=query,
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(camel_case_key_paths(payload), [])
        self.assertEqual(
            payload["pagination"], {"count": 2, "page": 2, "num_pages": 2, "page_size": 1}
        )
        self.assertEqual(len(payload["data"]), 1)

    def test_invitation_lists_search_name_email_and_note_and_page_the_matches(self) -> None:
        login_as_freeipa(self.client, "committee")
        for email, full_name, note in (
            ("a@example.com", "Grace Hopper", ""),
            ("hopper@example.com", "", ""),
            ("b@example.com", "", "Met Hopper at a conference"),
            ("other@example.com", "Ada", "Unrelated"),
        ):
            AccountInvitation.objects.create(
                email=email, full_name=full_name, note=note, invited_by_username="committee"
            )
        AccountInvitation.objects.create(
            email="hopper.accepted@example.com", invited_by_username="committee", accepted_at=timezone.now()
        )

        with patch_freeipa_users(self._committee_user()):
            pending = self.client.get(
                reverse("api-account-invitations-pending-detail"),
                data={"page": "2", "page_size": "2", "q": " HOPPER "},
            )
            accepted = self.client.get(
                reverse("api-account-invitations-accepted-detail"),
                data={"page": "1", "page_size": "2", "q": "hopper"},
            )

        self.assertEqual(pending.json()["pagination"], {"count": 3, "page": 2, "num_pages": 2, "page_size": 2})
        self.assertEqual([row["email"] for row in accepted.json()["data"]], ["hopper.accepted@example.com"])

    def test_invitation_list_endpoints_reject_invalid_page_queries(self) -> None:
        login_as_freeipa(self.client, "committee")
        unknown_param = self._page_query(length=25)
        unknown_param["bogus"] = "1"
        datatables_style = {"draw": "1", "start": "0", "length": "25"}

        for url in (reverse("api-account-invitations-pending-detail"), reverse("api-account-invitations-accepted-detail")):
            for query in (self._page_query(length=500), unknown_param, datatables_style):
                with (
                    self.subTest(url=url, query=query),
                    patch_freeipa_users(self._committee_user()),
                ):
                    response = self.client.get(url, data=query, HTTP_ACCEPT="application/json")

                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), {"ok": False, "error": "Invalid query parameters."})

    # === Accepted Invitations List Endpoint ===

    def test_accepted_invitations_row_includes_accepted_username(self) -> None:
        """Accepted invitation rows must include accepted_at and freeipa_matched_usernames."""
        login_as_freeipa(self.client, "committee")
        accepted_at = timezone.now()
        invitation = AccountInvitation.objects.create(
            email="accepted@example.com",
            full_name="Accepted User",
            invited_by_username="committee",
            accepted_at=accepted_at,
            accepted_username="accepteduser",
            freeipa_matched_usernames=["accepteduser", "alternative"],
        )

        with patch_freeipa_users(self._committee_user()):
            response = self.client.get(
                reverse("api-account-invitations-accepted-detail"),
                data=self._page_query(length=50),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        row = response.json()["data"][0]
        self.assertEqual(row["invitation_id"], invitation.pk)
        self.assertEqual(row["status"], "accepted")
        self.assertEqual(row["accepted_username"], "accepteduser")
        self.assertEqual(row["freeipa_matched_usernames"], ["accepteduser", "alternative"])
        self.assertIsNotNone(row["accepted_at"])

    def test_accepted_invitations_detail_endpoint_requires_permission(self) -> None:
        self._assert_authenticated_permission_denied(
            method="get",
            url=reverse("api-account-invitations-accepted-detail"),
            data=self._page_query(length=50),
        )

    def test_accepted_invitations_detail_endpoint_lists_only_accepted(self) -> None:
        login_as_freeipa(self.client, "committee")
        AccountInvitation.objects.create(
            email="accepted-match@example.com",
            invited_by_username="committee",
            accepted_at=timezone.now(),
            accepted_username="accepted-match",
        )
        AccountInvitation.objects.create(
            email="accepted-other@example.com",
            invited_by_username="committee",
            accepted_at=timezone.now(),
            accepted_username="accepted-other",
        )
        AccountInvitation.objects.create(
            email="pending@example.com",
            invited_by_username="committee",
        )
        AccountInvitation.objects.create(
            email="dismissed@example.com",
            invited_by_username="committee",
            dismissed_at=timezone.now(),
            dismissed_by_username="committee",
        )

        with patch_freeipa_users(self._committee_user()):
            response = self.client.get(
                reverse("api-account-invitations-accepted-detail"),
                data=self._page_query(length=50),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["pagination"]["count"], 2)
        self.assertEqual(
            {row["email"] for row in payload["data"]},
            {"accepted-match@example.com", "accepted-other@example.com"},
        )

    def test_account_invitations_page_uses_canonical_detail_endpoints(self) -> None:
        login_as_freeipa(self.client, "committee")

        with (
            self.settings(FORCE_SCRIPT_NAME="/astra"),
            patch_freeipa_users(self._committee_user()),
        ):
            response = self.client.get(reverse("account-invitations"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            f'data-account-invitations-pending-api-url="{reverse("api-account-invitations-pending-detail")}"',
        )
        self.assertContains(
            response,
            f'data-account-invitations-accepted-api-url="{reverse("api-account-invitations-accepted-detail")}"',
        )
        self.assertContains(
            response,
            'data-account-invitations-resend-api-url="/api/v1/membership/invitations/__invitation_id__/resend"',
        )
        self.assertContains(
            response,
            'data-account-invitations-dismiss-api-url="/api/v1/membership/invitations/__invitation_id__/dismiss"',
        )

    # === Refresh Action Endpoint ===

    def test_refresh_endpoint_requires_permission(self) -> None:
        """Users without ASTRA_ADD_MEMBERSHIP must be rejected."""
        self._assert_authenticated_permission_denied(
            method="post",
            url="/api/v1/membership/invitations/refresh",
        )

    def test_refresh_endpoint_returns_ok_json(self) -> None:
        """Refresh returns the counts the page reports, as data."""
        login_as_freeipa(self.client, "committee")
        AccountInvitation.objects.create(
            email="pending@example.com",
            invited_by_username="committee",
        )

        with (
            patch_freeipa_users(self._committee_user()),
            patch("core.account_invitations.find_account_invitation_matches", return_value=[]),
        ):
            response = self.client.post(
                "/api/v1/membership/invitations/refresh",
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True, "pending_checked": 1, "accepted_checked": 0, "updated": 0})

    # === Resend Action Endpoint ===

    def test_resend_endpoint_returns_ok_json_on_success(self) -> None:
        """Resend reports what happened as data; the page words it."""
        login_as_freeipa(self.client, "committee")
        invitation = AccountInvitation.objects.create(
            email="pending@example.com",
            full_name="Pending User",
            invited_by_username="committee",
            email_template_name="account-invite",
        )
        from post_office.models import EmailTemplate
        EmailTemplate.objects.update_or_create(
            name="account-invite",
            defaults={
                "subject": "Account invite",
                "content": "Hello {{ email }}",
                "html_content": "<p>Hello {{ email }}</p>",
            },
        )
        queued_email = SimpleNamespace(id=123)

        with (
            patch_freeipa_users(self._committee_user()),
            patch("core.views_invitations_api.find_account_invitation_matches", return_value=[]),
            patch("core.account_invitations.queue_templated_email", return_value=queued_email),
        ):
            response = self.client.post(
                f"/api/v1/membership/invitations/{invitation.pk}/resend",
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True, "result": "queued"})

    def test_resend_endpoint_answers_503_with_the_standard_message_when_freeipa_is_down(self) -> None:
        login_as_freeipa(self.client, "committee")
        invitation = AccountInvitation.objects.create(email="pending@example.com", invited_by_username="committee")

        with (
            patch_freeipa_users(self._committee_user()),
            patch(
                "core.views_invitations_api.find_account_invitation_matches",
                side_effect=requests.exceptions.ConnectionError("FreeIPA is down"),
            ),
        ):
            response = self.client.post(
                f"/api/v1/membership/invitations/{invitation.pk}/resend",
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"], MSG_SERVICE_UNAVAILABLE)

    def test_resend_endpoint_rejects_get_with_json_405(self) -> None:
        login_as_freeipa(self.client, "committee")

        with patch_freeipa_users(self._committee_user()):
            response = self.client.get("/api/v1/membership/invitations/1/resend", HTTP_ACCEPT="application/json")

        self.assertEqual(response.status_code, 405)
        self.assertFalse(response.json()["ok"])

    def test_resend_endpoint_rate_limit_rejection_preserves_429_json_contract(self) -> None:
        login_as_freeipa(self.client, "committee")
        invitation = AccountInvitation.objects.create(
            email="pending@example.com",
            full_name="Pending User",
            invited_by_username="committee",
            email_template_name="account-invite",
        )

        with (
            patch_freeipa_users(self._committee_user()),
            patch("core.views_invitations_api.find_account_invitation_matches", return_value=[]),
            patch("core.views_invitations_api.allow_request", return_value=False),
        ):
            response = self.client.post(
                f"/api/v1/membership/invitations/{invitation.pk}/resend",
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 429)
        self.assertEqual(
            response.json(),
            {"ok": False, "error": "Too many resend attempts. Try again shortly."},
        )

    def test_resend_endpoint_non_queued_send_failure_preserves_500_json_contract(self) -> None:
        login_as_freeipa(self.client, "committee")
        invitation = AccountInvitation.objects.create(
            email="pending@example.com",
            full_name="Pending User",
            invited_by_username="committee",
            email_template_name="account-invite",
        )

        with (
            patch_freeipa_users(self._committee_user()),
            patch("core.views_invitations_api.find_account_invitation_matches", return_value=[]),
            patch("core.views_invitations_api.allow_request", return_value=True),
            patch("core.views_invitations_api._send_account_invitation_email", return_value="failed"),
        ):
            response = self.client.post(
                f"/api/v1/membership/invitations/{invitation.pk}/resend",
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 500)
        self.assertEqual(
            response.json(),
            {"ok": False, "error": "Failed to resend invitation"},
        )

    def test_resend_endpoint_does_not_auto_accept_org_linked_invitation_from_email_match(self) -> None:
        """Org-linked invitation resend must preserve the canonical non-auto-accept rule."""
        login_as_freeipa(self.client, "committee")
        organization = Organization.objects.create(
            name="Pending Claim Org",
            business_contact_email="contact@example.com",
        )
        invitation = AccountInvitation.objects.create(
            email="pending-claim@example.com",
            full_name="Pending Claim User",
            invited_by_username="committee",
            email_template_name=settings.ORG_CLAIM_INVITATION_EMAIL_TEMPLATE_NAME,
            organization=organization,
        )
        queued_email = SimpleNamespace(id=456)

        with (
            patch_freeipa_users(self._committee_user()),
            patch("core.views_invitations_api.find_account_invitation_matches", return_value=["pendingclaim"]),
            patch("core.views_invitations_api.queue_templated_email", return_value=queued_email, create=True) as api_queue_mock,
            patch("core.account_invitations.queue_templated_email", return_value=queued_email) as shared_queue_mock,
        ):
            response = self.client.post(
                f"/api/v1/membership/invitations/{invitation.pk}/resend",
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True, "result": "queued"})
        invitation.refresh_from_db()
        self.assertIsNone(invitation.accepted_at)
        self.assertEqual(invitation.freeipa_matched_usernames, ["pendingclaim"])
        self.assertEqual(invitation.sends.filter(result=AccountInvitationSend.Result.queued).count(), 1)
        self.assertEqual(api_queue_mock.call_count + shared_queue_mock.call_count, 1)

    def test_resend_endpoint_email_match_emits_signal_only_for_first_transition(self) -> None:
        """API resend must use the canonical acceptance transition path exactly once."""
        login_as_freeipa(self.client, "committee")
        invitation = AccountInvitation.objects.create(
            email="pending@example.com",
            full_name="Pending User",
            invited_by_username="committee",
            email_template_name="account-invite",
        )
        signal_module = importlib.import_module("core.signals")
        queued_email = SimpleNamespace(id=654)

        with (
            patch_freeipa_users(self._committee_user()),
            patch("core.views_invitations_api.find_account_invitation_matches", return_value=["pendinguser"]),
            patch("core.views_invitations_api.queue_templated_email", return_value=queued_email, create=True) as api_queue_mock,
            patch("core.account_invitations.queue_templated_email", return_value=queued_email) as shared_queue_mock,
            patch.object(signal_module.account_invitation_accepted, "send", autospec=True) as send_mock,
            self.captureOnCommitCallbacks(execute=True),
        ):
            first_response = self.client.post(
                f"/api/v1/membership/invitations/{invitation.pk}/resend",
                HTTP_ACCEPT="application/json",
            )
            second_response = self.client.post(
                f"/api/v1/membership/invitations/{invitation.pk}/resend",
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(first_response.status_code, 200)
        self.assertEqual(second_response.status_code, 200)
        # An invitation whose email now has an account is not resent; the page must say so.
        self.assertEqual(first_response.json(), {"ok": True, "result": "accepted"})
        self.assertEqual(second_response.json(), {"ok": True, "result": "accepted"})
        invitation.refresh_from_db()
        self.assertIsNotNone(invitation.accepted_at)
        self.assertEqual(invitation.freeipa_matched_usernames, ["pendinguser"])
        api_queue_mock.assert_not_called()
        shared_queue_mock.assert_not_called()
        send_mock.assert_called_once()
        kwargs = send_mock.call_args.kwargs
        self.assertEqual(kwargs.get("actor"), "committee")
        self.assertEqual(kwargs.get("account_invitation").pk, invitation.pk)

    def test_resend_endpoint_returns_error_for_missing_invitation(self) -> None:
        """Resend must return {ok: false, error: ...} for missing invitation."""
        login_as_freeipa(self.client, "committee")

        with patch_freeipa_users(self._committee_user()):
            response = self.client.post(
                "/api/v1/membership/invitations/999999/resend",
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 404)
        payload = response.json()
        self.assertFalse(payload.get("ok"))
        self.assertIn("error", payload)

    def test_resend_endpoint_requires_permission(self) -> None:
        invitation = AccountInvitation.objects.create(
            email="pending@example.com",
            invited_by_username="committee",
        )

        self._assert_authenticated_permission_denied(
            method="post",
            url=reverse("api-account-invitations-resend", args=[invitation.pk]),
        )

    # === Dismiss Action Endpoint ===

    def test_dismiss_endpoint_returns_ok_json(self) -> None:
        login_as_freeipa(self.client, "committee")
        invitation = AccountInvitation.objects.create(
            email="pending@example.com",
            invited_by_username="committee",
        )

        with patch_freeipa_users(self._committee_user()):
            response = self.client.post(
                f"/api/v1/membership/invitations/{invitation.pk}/dismiss",
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True})
        invitation.refresh_from_db()
        self.assertIsNotNone(invitation.dismissed_at)

    def test_dismiss_endpoint_requires_permission(self) -> None:
        invitation = AccountInvitation.objects.create(
            email="pending@example.com",
            invited_by_username="committee",
        )

        self._assert_authenticated_permission_denied(
            method="post",
            url=reverse("api-account-invitations-dismiss", args=[invitation.pk]),
        )

    # === Bulk Action Endpoint ===

    def test_bulk_endpoint_rejects_an_empty_selection(self) -> None:
        """The server checks the selection itself; the disabled Apply button is only a convenience."""
        login_as_freeipa(self.client, "committee")

        with patch_freeipa_users(self._committee_user()):
            response = self.client.post(
                "/api/v1/membership/invitations/bulk",
                data={"bulk_action": "dismiss", "bulk_scope": "pending"},
                content_type="application/json",
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"ok": False, "error": "Select at least one invitation."})

    def _bulk(self, **payload: object):
        return self.client.post(
            reverse("api-account-invitations-bulk"),
            data=json.dumps({"bulk_action": "dismiss", "bulk_scope": "pending"} | payload),
            content_type="application/json",
            HTTP_ACCEPT="application/json",
        )

    def test_bulk_endpoint_refuses_malformed_requests_and_dismisses_nothing(self) -> None:
        login_as_freeipa(self.client, "committee")
        invitation = AccountInvitation.objects.create(email="kept@example.com", invited_by_username="committee")

        with patch_freeipa_users(self._committee_user()):
            for payload in (
                {"selected": str(invitation.pk)},
                {"selected": [invitation.pk], "bulk_action": "delete"},
                {"selected": [invitation.pk], "bulk_scope": "all"},
                {"selected": [invitation.pk, "x"]},
            ):
                with self.subTest(payload=payload):
                    self.assertEqual(self._bulk(**payload).status_code, 400)

        invitation.refresh_from_db()
        self.assertIsNone(invitation.dismissed_at)

    @override_settings(ACCOUNT_INVITATION_RESEND_LIMIT=1)
    def test_bulk_resend_is_rate_limited(self) -> None:
        login_as_freeipa(self.client, "committee")
        invitation = AccountInvitation.objects.create(email="pending@example.com", invited_by_username="committee")

        with (
            patch_freeipa_users(self._committee_user()),
            patch("core.views_invitations_api.mail_runs.start", autospec=True, side_effect=mail_runs.MailRunActive) as start,
        ):
            statuses = [self._bulk(bulk_action="resend", selected=[invitation.pk]).status_code for _ in range(2)]

        self.assertEqual(statuses, [409, 429])
        start.assert_called_once()

    def test_unexpected_failures_answer_json_without_the_error_text(self) -> None:
        login_as_freeipa(self.client, "committee")
        invitation = AccountInvitation.objects.create(email="pending@example.com", invited_by_username="committee")
        failure = RuntimeError("database secret detail")

        for target, url in (
            ("refresh_account_invitations", reverse("api-account-invitations-refresh")),
            ("find_account_invitation_matches", reverse("api-account-invitations-resend", args=[invitation.pk])),
            ("dismiss_account_invitations", reverse("api-account-invitations-dismiss", args=[invitation.pk])),
            ("dismiss_account_invitations", None),
        ):
            with (
                self.subTest(target=target, url=url),
                patch_freeipa_users(self._committee_user()),
                patch(f"core.views_invitations_api.{target}", autospec=True, side_effect=failure),
            ):
                if url is None:
                    response = self._bulk(selected=[invitation.pk])
                else:
                    response = self.client.post(url, HTTP_ACCEPT="application/json")

                self.assertEqual(response.status_code, 500)
                self.assertFalse(response.json()["ok"])
                self.assertNotIn(b"secret detail", response.content)

    def test_bulk_endpoint_accepts_json_payload(self) -> None:
        """Bulk endpoint must accept JSON body payload used by Vue fetch."""
        login_as_freeipa(self.client, "committee")
        invitation = AccountInvitation.objects.create(
            email="pending-json@example.com",
            invited_by_username="committee",
        )

        with patch_freeipa_users(self._committee_user()):
            response = self.client.post(
                "/api/v1/membership/invitations/bulk",
                data=json.dumps(
                    {
                        "bulk_action": "dismiss",
                        "bulk_scope": "pending",
                        "selected": [invitation.pk],
                    }
                ),
                content_type="application/json",
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True, "dismissed": 1})

    def test_bulk_endpoint_accepts_pending_resend_json_payload(self) -> None:
        login_as_freeipa(self.client, "committee")
        invitation = AccountInvitation.objects.create(
            email="pending-resend@example.com",
            full_name="Pending User",
            invited_by_username="committee",
            email_template_name="account-invite",
        )
        # A real row: the run links it to the recipient.
        queued_email = Email.objects.create(to=["pending-resend@example.com"], from_email="a@example.com")

        with (
            patch_freeipa_users(self._committee_user()),
            deliver_mail_runs_inline(),
            patch(
                "core.views_invitations_api.find_account_invitation_matches",
                side_effect=AssertionError("bulk resend should not run acceptance precheck"),
            ),
            patch("core.views_invitations_api.queue_templated_email", return_value=queued_email, create=True) as api_queue_mock,
            patch("core.account_invitations.queue_templated_email", return_value=queued_email) as shared_queue_mock,
        ):
            response = self.client.post(
                "/api/v1/membership/invitations/bulk",
                data=json.dumps(
                    {
                        "bulk_action": "resend",
                        "bulk_scope": "pending",
                        "selected": [invitation.pk],
                    }
                ),
                content_type="application/json",
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertNotIn("message", payload)
        # Delivery runs in the background; the response carries the run as recorded.
        self.assertEqual(payload["mail_progress"]["total"], 1)
        self.assertEqual(mail_runs.read(scope="committee", kind=MailRunKind.invitation_resend).emailed, 1)
        invitation.refresh_from_db()
        self.assertIsNone(invitation.accepted_at)
        self.assertEqual(invitation.sends.filter(result=AccountInvitationSend.Result.queued).count(), 1)
        self.assertEqual(api_queue_mock.call_count + shared_queue_mock.call_count, 1)

    def test_bulk_endpoint_accepts_accepted_dismiss_json_payload(self) -> None:
        login_as_freeipa(self.client, "committee")
        invitation = AccountInvitation.objects.create(
            email="accepted-dismiss@example.com",
            invited_by_username="committee",
            accepted_at=timezone.now(),
            accepted_username="accepteduser",
        )

        with patch_freeipa_users(self._committee_user()):
            response = self.client.post(
                "/api/v1/membership/invitations/bulk",
                data=json.dumps(
                    {
                        "bulk_action": "dismiss",
                        "bulk_scope": "accepted",
                        "selected": [invitation.pk],
                    }
                ),
                content_type="application/json",
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True, "dismissed": 1})
        invitation.refresh_from_db()
        self.assertIsNotNone(invitation.dismissed_at)
        self.assertEqual(invitation.dismissed_by_username, "committee")

    def test_bulk_endpoint_rejects_json_resend_for_accepted_scope(self) -> None:
        login_as_freeipa(self.client, "committee")

        with patch_freeipa_users(self._committee_user()):
            response = self.client.post(
                "/api/v1/membership/invitations/bulk",
                data=json.dumps(
                    {
                        "bulk_action": "resend",
                        "bulk_scope": "accepted",
                        "selected": [123],
                    }
                ),
                content_type="application/json",
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(),
            {"ok": False, "error": "Resend only works on pending invitations"},
        )

    def test_bulk_endpoint_requires_permission(self) -> None:
        """Bulk action must reject unauthorized users."""
        self._assert_authenticated_permission_denied(
            method="post",
            url="/api/v1/membership/invitations/bulk",
            data={
                "bulk_action": "dismiss",
                "selected": [1],
            },
            content_type="application/json",
        )
