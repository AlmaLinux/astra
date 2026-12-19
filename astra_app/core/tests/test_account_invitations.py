import datetime
import importlib
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import quote

import requests
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.http import HttpResponse
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from post_office.models import EmailTemplate

from core.account_invitation_reconcile import persist_non_org_invitation_acceptance
from core.account_invitations import (
    _build_invitation_email_context,
    find_account_invitation_matches,
    parse_invitation_csv,
    refresh_accepted_invitations,
    refresh_account_invitations,
)
from core.freeipa.user import FreeIPAEmailIndex, FreeIPAUser
from core.models import AccountInvitation, AccountInvitationSend, FreeIPAPermissionGrant, Organization
from core.permissions import ASTRA_ADD_MEMBERSHIP
from core.tests.utils_test_data import grant_permission, login_as_freeipa


class AccountInvitationFreeIPAServiceTests(TestCase):
    def test_email_index_reads_the_unredacted_listing_and_lowercases_usernames(self) -> None:
        private_user = FreeIPAUser(
            "PrivateUser",
            {
                "uid": ["PrivateUser"],
                "mail": ["Private@Example.com"],
                "memberof_group": [],
            },
        )

        def _all(*, respect_privacy: bool = True) -> list[FreeIPAUser]:
            self.assertFalse(respect_privacy)
            return [private_user]

        with (
            patch("core.freeipa.user.FreeIPAUser.all", side_effect=_all),
            patch("core.freeipa.user.FreeIPAUser.find_usernames_by_email", return_value=[]) as email_search,
        ):
            usernames = FreeIPAEmailIndex().usernames_for(" private@example.COM ")

        self.assertEqual(usernames, ["privateuser"])
        email_search.assert_not_called()

    def test_find_account_invitation_matches_returns_sorted_unique(self) -> None:
        response = {
            "count": 2,
            "result": [
                {"uid": ["Bob"]},
                {"uid": "alice"},
                {"uid": ["bob"]},
            ],
        }

        with (
            patch("core.freeipa.user.with_freeipa_service_client_retry", return_value=response),
            patch("core.freeipa.user.FreeIPAUser.get_many", return_value={"alice": Mock(), "bob": Mock()}),
        ):
            usernames = find_account_invitation_matches("team@example.com")

        self.assertEqual(usernames, ["alice", "bob"])

    def test_accepted_invitation_stays_accepted_when_the_freeipa_lookup_fails(self) -> None:
        invitation = AccountInvitation.objects.create(
            email="claimed@example.com",
            invited_by_username="committee",
            accepted_at=timezone.now(),
            freeipa_matched_usernames=["claimeduser"],
        )
        client = Mock()
        client.user_show.side_effect = requests.exceptions.Timeout("read timed out")
        client.user_find.side_effect = requests.exceptions.Timeout("read timed out")

        with patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True, return_value=client):
            _, _, failed = refresh_accepted_invitations(accepted=[invitation], now=timezone.now())

        self.assertEqual(failed, 1)
        invitation.refresh_from_db()
        self.assertIsNotNone(invitation.accepted_at)
        self.assertEqual(invitation.freeipa_matched_usernames, ["claimeduser"])

    def test_refresh_reports_a_failed_lookup_and_leaves_the_invitation_unchecked(self) -> None:
        invitation = AccountInvitation.objects.create(email="pending@example.com", invited_by_username="committee")
        client = Mock()
        client.user_find.side_effect = requests.exceptions.Timeout("read timed out")

        with patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True, return_value=client):
            summary = refresh_account_invitations(actor_username="system", now=timezone.now())

        self.assertEqual(summary.failed, 1)
        invitation.refresh_from_db()
        self.assertIsNone(invitation.freeipa_last_checked_at)

    def test_accepted_refresh_checks_all_usernames_in_one_freeipa_batch(self) -> None:
        invitations = [
            AccountInvitation.objects.create(
                email=f"claimed{i}@example.com",
                invited_by_username="committee",
                accepted_at=timezone.now(),
                freeipa_matched_usernames=[f"claimed{i}", "shared"],
            )
            for i in range(5)
        ]
        # claimed3 was deleted from FreeIPA; everyone else still exists.
        existing = {f"claimed{i}": Mock() for i in (0, 1, 2, 4)} | {"shared": Mock()}

        with (
            patch("core.freeipa.user.FreeIPAUser.get_many", return_value=existing) as get_many,
            patch("core.freeipa.user.FreeIPAUser.get", side_effect=AssertionError("per-user lookup")),
        ):
            updated, checked, failed = refresh_accepted_invitations(accepted=invitations, now=timezone.now())

        get_many.assert_called_once()
        self.assertEqual((updated, checked, failed), (1, 5, 0))
        invitations[3].refresh_from_db()
        self.assertEqual(invitations[3].freeipa_matched_usernames, ["shared"])
        invitations[0].refresh_from_db()
        self.assertEqual(invitations[0].freeipa_matched_usernames, ["claimed0", "shared"])

    def test_parse_invitation_csv_supports_cr_separated_rows_with_multiline_notes(self) -> None:
        rows = parse_invitation_csv(
            'email,full_name,note\ruser@example.com,Alice,"First line\rSecond line"\r',
            max_rows=10,
        )

        self.assertEqual(
            rows,
            [
                {
                    "email": "user@example.com",
                    "full_name": "Alice",
                    "note": "First line\rSecond line",
                }
            ],
        )


class AccountInvitationViewsTests(TestCase):
    def setUp(self) -> None:
        super().setUp()

        EmailTemplate.objects.update_or_create(
            name="account-invite",
            defaults={
                "subject": "Account invite",
                "content": "Hello {{ email }}",
                "html_content": "<p>Hello {{ email }}</p>",
            },
        )
        EmailTemplate.objects.update_or_create(
            name="account-invite-org-claim",
            defaults={
                "subject": "Org claim invite",
                "content": "Hello {{ email }} {{ organization_name }} {{ claim_url }}",
                "html_content": "<p>Hello {{ email }} {{ organization_name }} {{ claim_url }}</p>",
            },
        )

        grant_permission(
            settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
            ASTRA_ADD_MEMBERSHIP,
            principal_type=FreeIPAPermissionGrant.PrincipalType.group,
        )

    def _committee_user(self) -> FreeIPAUser:
        return FreeIPAUser(
            "committee",
            {
                "uid": ["committee"],
                "mail": ["committee@example.com"],
                "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
            },
        )

    def _upload(self, content: bytes) -> HttpResponse:
        return self.client.post(
            reverse("api-account-invitations-upload"),
            data={"csv_file": SimpleUploadedFile("invites.csv", content, content_type="text/csv")},
            HTTP_ACCEPT="application/json",
        )

    def _send(self, template_name: str = "account-invite") -> HttpResponse:
        return self.client.post(
            reverse("api-account-invitations-send"),
            data={"email_template": template_name},
            HTTP_ACCEPT="application/json",
        )

    def test_mark_invitation_accepted_from_email_match_emits_signal_only_for_first_transition(self) -> None:
        invitation = AccountInvitation.objects.create(
            email="pending@example.com",
            full_name="Pending User",
            note="",
            invited_by_username="committee",
        )
        signal_module = importlib.import_module("core.signals")
        first_now = timezone.now()
        second_now = first_now + datetime.timedelta(minutes=5)

        with (
            patch.object(signal_module.account_invitation_accepted, "send", autospec=True) as send_mock,
            self.captureOnCommitCallbacks(execute=True),
        ):
            first_changed = persist_non_org_invitation_acceptance(
                invitation=invitation,
                matched_usernames=["pendinguser"],
                actor_username="committee",
                now=first_now,
            )
            second_changed = persist_non_org_invitation_acceptance(
                invitation=invitation,
                matched_usernames=["pendinguser"],
                actor_username="committee",
                now=second_now,
            )

        self.assertTrue(first_changed)
        self.assertFalse(second_changed)
        invitation.refresh_from_db()
        self.assertEqual(invitation.accepted_at, first_now)
        self.assertEqual(invitation.freeipa_matched_usernames, ["pendinguser"])
        send_mock.assert_called_once()
        kwargs = send_mock.call_args.kwargs
        self.assertEqual(kwargs.get("sender"), AccountInvitation)
        self.assertEqual(kwargs.get("actor"), "committee")
        self.assertEqual(kwargs.get("account_invitation").pk, invitation.pk)

    def test_mark_invitation_accepted_from_email_match_stale_instance_does_not_double_emit_signal(self) -> None:
        invitation = AccountInvitation.objects.create(
            email="pending@example.com",
            full_name="Pending User",
            note="",
            invited_by_username="committee",
        )
        first_copy = AccountInvitation.objects.get(pk=invitation.pk)
        stale_copy = AccountInvitation.objects.get(pk=invitation.pk)
        signal_module = importlib.import_module("core.signals")
        first_now = timezone.now()
        second_now = first_now + datetime.timedelta(minutes=5)

        with (
            patch.object(signal_module.account_invitation_accepted, "send", autospec=True) as send_mock,
            self.captureOnCommitCallbacks(execute=True),
        ):
            first_changed = persist_non_org_invitation_acceptance(
                invitation=first_copy,
                matched_usernames=["pendinguser"],
                actor_username="committee",
                now=first_now,
            )
            second_changed = persist_non_org_invitation_acceptance(
                invitation=stale_copy,
                matched_usernames=["pendinguser"],
                actor_username="committee",
                now=second_now,
            )

        self.assertTrue(first_changed)
        self.assertFalse(second_changed)
        invitation.refresh_from_db()
        self.assertEqual(invitation.accepted_at, first_now)
        self.assertEqual(invitation.freeipa_last_checked_at, second_now)
        self.assertEqual(invitation.freeipa_matched_usernames, ["pendinguser"])
        send_mock.assert_called_once()

    def test_account_invitations_upload_page_is_a_get_only_vue_shell(self) -> None:
        login_as_freeipa(self.client, "committee")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=self._committee_user()):
            page = self.client.get(reverse("account-invitations-upload"))
            post = self.client.post(reverse("account-invitations-upload"))

        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "data-account-invitations-upload-root")
        self.assertContains(page, f'data-upload-api-url="{reverse("api-account-invitations-upload")}"')
        self.assertContains(page, f'data-send-api-url="{reverse("api-account-invitations-send")}"')
        self.assertEqual(post.status_code, 405)

    def test_account_invitations_upload_and_send_apis_require_permission(self) -> None:
        login_as_freeipa(self.client, "viewer")
        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "mail": ["viewer@example.com"], "memberof_group": []})

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
            upload_resp = self._upload(b"email\nalice@example.com\n")
            send_resp = self._send()

        self.assertEqual(upload_resp.status_code, 403)
        self.assertEqual(send_resp.status_code, 403)
        self.assertFalse(AccountInvitation.objects.exists())

    def test_account_invitations_invalid_email_in_preview(self) -> None:
        login_as_freeipa(self.client, "committee")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=self._committee_user()),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[]),
        ):
            resp = self._upload(b"email,full_name,note\nnot-an-email,Alice Example,Hello\n,Missing,\n")

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertEqual(
            [(row["email"], row["status"], row["reason"]) for row in payload["rows"]],
            [("not-an-email", "invalid", "invalid_email"), ("", "invalid", "missing_email")],
        )
        self.assertEqual(payload["counts"]["invalid"], 2)

    def test_account_invitations_upload_rejects_non_utf8_csv(self) -> None:
        login_as_freeipa(self.client, "committee")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=self._committee_user()):
            resp = self._upload(b"email,full_name,note\nuser@example.com,Jos\xe9 Example,Hello\n")

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json(), {"ok": False, "errors": {"csv_file": ["CSV file must be UTF-8 encoded."]}})
        self.assertNotIn("account_invitation_preview_v1", self.client.session)

    @override_settings(ACCOUNT_INVITATION_MAX_CSV_ROWS=1)
    def test_account_invitations_upload_rejects_csv_over_row_limit(self) -> None:
        login_as_freeipa(self.client, "committee")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=self._committee_user()):
            resp = self._upload(b"email\na@example.com\nb@example.com\n")

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["errors"], {"csv_file": ["CSV exceeds the maximum of 1 rows."]})

    @override_settings(ACCOUNT_INVITATION_MAX_UPLOAD_BYTES=10)
    def test_account_invitations_upload_rejects_oversized_csv(self) -> None:
        login_as_freeipa(self.client, "committee")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=self._committee_user()):
            resp = self._upload(b"email\nalice@example.com\n")

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["errors"], {"csv_file": ["CSV file is too large."]})

    def test_account_invitations_upload_requires_a_file(self) -> None:
        login_as_freeipa(self.client, "committee")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=self._committee_user()):
            resp = self.client.post(reverse("api-account-invitations-upload"), HTTP_ACCEPT="application/json")

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["errors"], {"csv_file": ["This field is required."]})

    @override_settings(ACCOUNT_INVITATION_EMAIL_TEMPLATE_NAMES=["missing-template"])
    def test_account_invitations_upload_requires_configured_templates(self) -> None:
        login_as_freeipa(self.client, "committee")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=self._committee_user()):
            resp = self._upload(b"email\nalice@example.com\n")

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["errors"], {"csv_file": ["No invitation templates are configured."]})

    def test_account_invitations_preview_marks_existing_users(self) -> None:
        login_as_freeipa(self.client, "committee")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=self._committee_user()),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.find_usernames_by_email", return_value=["existinguser"]),
        ):
            resp = self._upload(b"email,full_name,note\nexisting@example.com,Existing User,Hello\n")

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            resp.json()["rows"],
            [
                {
                    "email": "existing@example.com",
                    "full_name": "Existing User",
                    "note": "Hello",
                    "status": "existing",
                    "reason": "has_account",
                    "freeipa_usernames": ["existinguser"],
                }
            ],
        )

    def test_account_invitations_preview_uses_bulk_freeipa_lookup(self) -> None:
        login_as_freeipa(self.client, "committee")

        freeipa_user = FreeIPAUser(
            "existinguser",
            {
                "uid": ["existinguser"],
                "mail": ["existing@example.com"],
                "memberof_group": [],
            },
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=self._committee_user()),
            patch("core.account_invitations.FreeIPAUser.all", return_value=[freeipa_user]),
            patch(
                "core.account_invitations.FreeIPAUser.find_usernames_by_email",
                side_effect=AssertionError("per-email lookup should not run"),
            ),
        ):
            resp = self._upload(b"email,full_name,note\nexisting@example.com,Existing User,Hello\n")

        self.assertEqual(resp.status_code, 200)
        row = resp.json()["rows"][0]
        self.assertEqual(row["status"], "existing")
        self.assertEqual(row["freeipa_usernames"], ["existinguser"])

    def test_account_invitations_preview_searches_emails_missing_from_the_directory_listing(self) -> None:
        login_as_freeipa(self.client, "committee")

        # A cached listing taken before "newuser" registered.
        other_user = FreeIPAUser("other", {"uid": ["other"], "mail": ["other@example.com"]})

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=self._committee_user()),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[other_user]),
            patch("core.freeipa.user.FreeIPAUser.find_usernames_by_email", return_value=["newuser"]),
        ):
            resp = self._upload(b"email,full_name,note\nnew@example.com,New User,Hello\n")

        self.assertEqual(resp.status_code, 200)
        row = resp.json()["rows"][0]
        self.assertEqual(row["status"], "existing")
        self.assertEqual(row["freeipa_usernames"], ["newuser"])

    def test_account_invitations_preview_uses_existing_accepted_invitation(self) -> None:
        login_as_freeipa(self.client, "committee")

        AccountInvitation.objects.create(
            email="accepted@example.com",
            full_name="Accepted User",
            note="",
            invited_by_username="committee",
            accepted_at=timezone.now(),
            freeipa_matched_usernames=["accepteduser"],
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=self._committee_user()),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.find_usernames_by_email", return_value=[]),
        ):
            resp = self._upload(b"email,full_name,note\naccepted@example.com,Accepted User,Hello\n")

        self.assertEqual(resp.status_code, 200)
        row = resp.json()["rows"][0]
        self.assertEqual(row["status"], "existing")
        self.assertEqual(row["reason"], "accepted_invitation")
        self.assertEqual(row["freeipa_usernames"], ["accepteduser"])

    def test_account_invitations_preview_matches_existing_accepted_invitation_case_insensitive_email(self) -> None:
        login_as_freeipa(self.client, "committee")

        invitation = AccountInvitation.objects.create(
            email="Accepted@Example.com",
            full_name="Accepted User",
            note="",
            invited_by_username="committee",
            accepted_at=timezone.now(),
            freeipa_matched_usernames=["accepteduser"],
        )
        # Simulate legacy data written before save() lowercased email values.
        AccountInvitation.objects.filter(pk=invitation.pk).update(email="Accepted@Example.com")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=self._committee_user()),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.find_usernames_by_email", return_value=[]),
        ):
            resp = self._upload(b"email,full_name,note\naccepted@example.com,Accepted User,Hello\n")

        self.assertEqual(resp.status_code, 200)
        row = resp.json()["rows"][0]
        self.assertEqual(row["status"], "existing")
        self.assertEqual(row["freeipa_usernames"], ["accepteduser"])

    def test_account_invitations_page_does_not_refresh_freeipa(self) -> None:
        login_as_freeipa(self.client, "committee")

        invitation = AccountInvitation.objects.create(
            email="pending@example.com",
            full_name="Pending User",
            note="",
            invited_by_username="committee",
        )

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=self._committee_user()):
            resp = self.client.get(reverse("account-invitations"))

        self.assertEqual(resp.status_code, 200)
        invitation.refresh_from_db()
        self.assertIsNone(invitation.freeipa_last_checked_at)

    def test_account_invitations_manual_refresh_updates_pending(self) -> None:
        login_as_freeipa(self.client, "committee")

        invitation = AccountInvitation.objects.create(
            email="pending@example.com",
            full_name="Pending User",
            note="",
            invited_by_username="committee",
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=self._committee_user()),
            patch("core.account_invitations.find_account_invitation_matches", return_value=[]),
        ):
            resp = self.client.post(reverse("api-account-invitations-refresh"))

        self.assertEqual(resp.status_code, 200)
        invitation.refresh_from_db()
        self.assertIsNotNone(invitation.freeipa_last_checked_at)

    def test_account_invitations_refresh_command_updates_pending(self) -> None:
        invitation = AccountInvitation.objects.create(
            email="pending@example.com",
            full_name="Pending User",
            note="",
            invited_by_username="committee",
        )

        with self.assertLogs("core.management.commands.account_invitations_refresh", level="INFO") as logs:
            with patch("core.account_invitations.find_account_invitation_matches", return_value=[]):
                call_command("account_invitations_refresh")

        invitation.refresh_from_db()
        self.assertIsNotNone(invitation.freeipa_last_checked_at)
        self.assertTrue(
            any("Checked" in line and "Updated" in line for line in logs.output),
            f"Expected a summary log, got: {logs.output}",
        )

    def test_account_invitations_upload_preview_and_send(self) -> None:
        login_as_freeipa(self.client, "committee")

        queued_email = SimpleNamespace(id=123)

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=self._committee_user()),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.find_usernames_by_email", return_value=[]),
            patch("core.account_invitations.queue_templated_email", return_value=queued_email) as queue_mock,
        ):
            preview_resp = self._upload(b"email,full_name,note\nalice@example.com,Alice Example,Hello\n")

            self.assertEqual(preview_resp.status_code, 200)
            preview = preview_resp.json()
            self.assertTrue(preview["ok"])
            self.assertEqual(preview["counts"], {"new": 1, "resend": 0, "existing": 0, "invalid": 0, "duplicate": 0})
            self.assertEqual(preview["rows"][0]["status"], "new")
            # The preview only reads; nothing is created until the send step.
            self.assertFalse(AccountInvitation.objects.exists())

            send_resp = self._send("account-invite")

        self.assertEqual(send_resp.status_code, 200)
        self.assertEqual(
            send_resp.json(),
            {
                "ok": True,
                "queued": 1,
                "existing": 0,
                "invalid": 0,
                "duplicate": 0,
                "skipped_org_linked": 0,
                "config_error": 0,
                "failed": 0,
            },
        )
        invitation = AccountInvitation.objects.get(email="alice@example.com")
        self.assertEqual(invitation.sends.filter(result=AccountInvitationSend.Result.queued).count(), 1)
        _, kwargs = queue_mock.call_args
        self.assertNotIn("note", kwargs["context"])
        self.assertIn("invitation_token", kwargs["context"])
        self.assertEqual(kwargs["context"]["invitation_token"], str(invitation.invitation_token))
        self.assertIn("register_url", kwargs["context"])
        encoded_token = quote(str(invitation.invitation_token))
        self.assertIn(f"invite={encoded_token}", kwargs["context"]["register_url"])
        self.assertIn("login_url", kwargs["context"])
        self.assertIn(f"invite={encoded_token}", kwargs["context"]["login_url"])
        self.assertEqual(kwargs["context"].get("membership_committee_email"), settings.MEMBERSHIP_COMMITTEE_EMAIL)
        self.assertEqual(kwargs.get("reply_to"), [settings.MEMBERSHIP_COMMITTEE_EMAIL])

    def test_account_invitations_rows_too_long_for_the_database_are_invalid_not_a_failed_send(self) -> None:
        login_as_freeipa(self.client, "committee")
        long_name = "N" * 300
        long_email = f"{'a' * 250}@example.com"

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=self._committee_user()),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.find_usernames_by_email", return_value=[]),
            patch("core.account_invitations.queue_templated_email", return_value=SimpleNamespace(id=1)),
        ):
            preview = self._upload(
                f"email,full_name\n{long_email},Ok\nlongname@example.com,{long_name}\nfine@example.com,Fine\n".encode()
            )
            send_resp = self._send()

        self.assertEqual([row["status"] for row in preview.json()["rows"]], ["invalid", "invalid", "new"])
        self.assertEqual({row["reason"] for row in preview.json()["rows"][:2]}, {"too_long"})
        self.assertEqual(send_resp.status_code, 200)
        self.assertEqual(send_resp.json()["invalid"], 2)
        self.assertEqual(list(AccountInvitation.objects.values_list("email", flat=True)), ["fine@example.com"])

    def test_account_invitations_send_consumes_the_preview(self) -> None:
        login_as_freeipa(self.client, "committee")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=self._committee_user()),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.find_usernames_by_email", return_value=[]),
            patch("core.account_invitations.queue_templated_email", return_value=SimpleNamespace(id=1)),
        ):
            self._upload(b"email\nalice@example.com\n")
            first = self._send()
            second = self._send()

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 400)
        self.assertEqual(
            second.json(),
            {"ok": False, "error": "Invitation preview data is missing. Please upload the CSV again."},
        )

    def test_account_invitations_send_requires_a_preview(self) -> None:
        login_as_freeipa(self.client, "committee")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=self._committee_user()):
            resp = self._send()

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(
            resp.json(),
            {"ok": False, "error": "Invitation preview data is missing. Please upload the CSV again."},
        )

    def test_account_invitations_send_is_rate_limited(self) -> None:
        login_as_freeipa(self.client, "committee")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=self._committee_user()),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.find_usernames_by_email", return_value=[]),
            patch("core.views_invitations_api.allow_request", return_value=False),
            patch("core.account_invitations.queue_templated_email") as queue_mock,
        ):
            self._upload(b"email\nalice@example.com\n")
            resp = self._send()

        self.assertEqual(resp.status_code, 429)
        self.assertEqual(resp.json(), {"ok": False, "error": "Too many send attempts. Try again shortly."})
        queue_mock.assert_not_called()

    @override_settings(ACCOUNT_INVITATION_EMAIL_TEMPLATE_NAMES=["account-invite", "account-invite-org-claim"])
    def test_account_invitations_upload_hides_org_claim_template_in_bulk_preview(self) -> None:
        login_as_freeipa(self.client, "committee")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=self._committee_user()),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.find_usernames_by_email", return_value=[]),
        ):
            preview_resp = self._upload(b"email,full_name,note\nalice@example.com,Alice Example,Hello\n")

        self.assertEqual(preview_resp.status_code, 200)
        self.assertEqual([template["name"] for template in preview_resp.json()["email_templates"]], ["account-invite"])

    @override_settings(ACCOUNT_INVITATION_EMAIL_TEMPLATE_NAMES=["account-invite", "account-invite-org-claim"])
    def test_account_invitations_send_rejects_org_claim_template_in_bulk_flow(self) -> None:
        login_as_freeipa(self.client, "committee")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=self._committee_user()),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.find_usernames_by_email", return_value=[]),
            patch("core.account_invitations.queue_templated_email", return_value=SimpleNamespace(id=101)) as queue_mock,
        ):
            self.assertEqual(self._upload(b"email,full_name,note\nalice@example.com,Alice Example,Hello\n").status_code, 200)
            send_resp = self._send(settings.ORG_CLAIM_INVITATION_EMAIL_TEMPLATE_NAME)

        self.assertEqual(send_resp.status_code, 400)
        self.assertEqual(
            send_resp.json(),
            {"ok": False, "error": "The organization claim template cannot be used for CSV bulk invitations."},
        )
        queue_mock.assert_not_called()
        self.assertFalse(AccountInvitation.objects.filter(email="alice@example.com").exists())

    def test_account_invitations_send_rejects_unknown_template(self) -> None:
        login_as_freeipa(self.client, "committee")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=self._committee_user()),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.find_usernames_by_email", return_value=[]),
        ):
            self._upload(b"email\nalice@example.com\n")
            resp = self._send("not-a-template")

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json(), {"ok": False, "error": "Select a valid email template."})

    @override_settings(ACCOUNT_INVITATION_EMAIL_TEMPLATE_NAMES=["account-invite", "account-invite-alt"])
    def test_account_invitations_allows_alternate_template_and_stores(self) -> None:
        login_as_freeipa(self.client, "committee")

        EmailTemplate.objects.update_or_create(
            name="account-invite-alt",
            defaults={
                "subject": "Alt invite",
                "description": "Alternate wording",
                "content": "Hello {{ email }}",
                "html_content": "<p>Hello {{ email }}</p>",
            },
        )

        queued_email = SimpleNamespace(id=789)

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=self._committee_user()),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.find_usernames_by_email", return_value=[]),
            patch("core.account_invitations.queue_templated_email", return_value=queued_email) as queue_mock,
        ):
            preview_resp = self._upload(b"email,full_name,note\nalice@example.com,Alice Example,Hello\n")
            self.assertEqual(preview_resp.status_code, 200)
            templates = preview_resp.json()["email_templates"]
            self.assertEqual([template["name"] for template in templates], ["account-invite", "account-invite-alt"])
            self.assertEqual(templates[1]["description"], "Alternate wording")

            send_resp = self._send("account-invite-alt")

        self.assertEqual(send_resp.status_code, 200)
        invitation = AccountInvitation.objects.get(email="alice@example.com")
        self.assertEqual(invitation.email_template_name, "account-invite-alt")
        self.assertTrue(
            AccountInvitationSend.objects.filter(invitation=invitation, template_name="account-invite-alt").exists()
        )
        _, kwargs = queue_mock.call_args
        self.assertEqual(kwargs["template_name"], "account-invite-alt")

    @override_settings(
        ACCOUNT_INVITATION_EMAIL_TEMPLATE_NAMES=[
            "account-invite",
            "account-invite-org-claim",
        ]
    )
    def test_account_invitation_resend_org_claim_template_includes_claim_context(self) -> None:
        login_as_freeipa(self.client, "committee")

        organization = Organization.objects.create(
            name="Org Claim Target",
            business_contact_email="contact@example.com",
        )

        invitation = AccountInvitation.objects.create(
            email="contact@example.com",
            full_name="Contact Person",
            note="",
            invited_by_username="committee",
            email_template_name=settings.ORG_CLAIM_INVITATION_EMAIL_TEMPLATE_NAME,
            organization=organization,
        )

        queued_email = SimpleNamespace(id=999)

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=self._committee_user()),
            patch("core.views_invitations_api.find_account_invitation_matches", return_value=[]),
            patch("core.account_invitations.queue_templated_email", return_value=queued_email) as queue_mock,
        ):
            resend_resp = self.client.post(reverse("api-account-invitations-resend", args=[invitation.pk]))

        self.assertEqual(resend_resp.status_code, 200)
        _args, kwargs = queue_mock.call_args
        self.assertEqual(kwargs["template_name"], settings.ORG_CLAIM_INVITATION_EMAIL_TEMPLATE_NAME)
        self.assertEqual(kwargs["context"]["organization_name"], "Org Claim Target")
        self.assertIn("claim_url", kwargs["context"])
        self.assertIn("/organizations/claim/", kwargs["context"]["claim_url"])

    def test_account_invitations_send_skips_existing_users(self) -> None:
        login_as_freeipa(self.client, "committee")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=self._committee_user()),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.find_usernames_by_email", return_value=["alice"]),
            patch("core.account_invitations.queue_templated_email") as queue_mock,
        ):
            self.assertEqual(self._upload(b"email,full_name,note\naccepted@example.com,Alice Example,Hello\n").status_code, 200)
            send_resp = self._send()

        self.assertEqual(send_resp.status_code, 200)
        self.assertEqual(send_resp.json()["existing"], 1)
        self.assertEqual(send_resp.json()["queued"], 0)
        queue_mock.assert_not_called()
        self.assertFalse(AccountInvitation.objects.filter(email="accepted@example.com").exists())

    def test_account_invitations_send_skips_org_linked_collision_without_mutation(self) -> None:
        login_as_freeipa(self.client, "committee")

        organization = Organization.objects.create(
            name="Collision Org",
            business_contact_email="contact@example.com",
        )
        invitation = AccountInvitation.objects.create(
            email="contact@example.com",
            full_name="Original Name",
            note="Original note",
            invited_by_username="committee",
            organization=organization,
            email_template_name=settings.ORG_CLAIM_INVITATION_EMAIL_TEMPLATE_NAME,
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=self._committee_user()),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.find_usernames_by_email", return_value=[]),
            patch("core.account_invitations.queue_templated_email") as queue_mock,
        ):
            self.assertEqual(self._upload(b"email,full_name,note\ncontact@example.com,Changed Name,Changed note\n").status_code, 200)
            send_resp = self._send()

        self.assertEqual(send_resp.status_code, 200)
        self.assertEqual(send_resp.json()["skipped_org_linked"], 1)
        queue_mock.assert_not_called()

        invitation.refresh_from_db()
        self.assertEqual(invitation.full_name, "Original Name")
        self.assertEqual(invitation.note, "Original note")
        self.assertEqual(invitation.invited_by_username, "committee")
        self.assertEqual(invitation.email_template_name, settings.ORG_CLAIM_INVITATION_EMAIL_TEMPLATE_NAME)
        self.assertFalse(invitation.sends.filter(result=AccountInvitationSend.Result.queued).exists())

    @override_settings(PUBLIC_BASE_URL="")
    def test_account_invitations_send_surfaces_public_base_url_configuration_error(self) -> None:
        login_as_freeipa(self.client, "committee")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=self._committee_user()),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.find_usernames_by_email", return_value=[]),
            patch("core.account_invitations.queue_templated_email") as queue_mock,
        ):
            self.assertEqual(self._upload(b"email,full_name,note\nalice@example.com,Alice Example,Hello\n").status_code, 200)
            send_resp = self._send()

        self.assertEqual(send_resp.status_code, 200)
        self.assertEqual(send_resp.json()["config_error"], 1)
        self.assertEqual(send_resp.json()["queued"], 0)
        queue_mock.assert_not_called()

    def test_account_invitations_send_treats_unexpected_value_error_as_send_failure(self) -> None:
        login_as_freeipa(self.client, "committee")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=self._committee_user()),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.find_usernames_by_email", return_value=[]),
            patch(
                "core.account_invitations._build_invitation_email_context",
                side_effect=ValueError("unexpected value error"),
            ),
        ):
            self.assertEqual(self._upload(b"email,full_name,note\nalice@example.com,Alice Example,Hello\n").status_code, 200)
            send_resp = self._send()

        self.assertEqual(send_resp.status_code, 200)
        self.assertEqual(send_resp.json()["failed"], 1)
        self.assertEqual(send_resp.json()["config_error"], 0)

        invitation = AccountInvitation.objects.get(email="alice@example.com")
        send = AccountInvitationSend.objects.get(invitation=invitation)
        self.assertEqual(send.result, AccountInvitationSend.Result.failed)
        self.assertEqual(send.error_category, "send_error")

    def test_account_invitations_refreshes_pending_acceptance(self) -> None:
        login_as_freeipa(self.client, "committee")

        invitation = AccountInvitation.objects.create(
            email="pending@example.com",
            full_name="Pending User",
            note="",
            invited_by_username="committee",
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=self._committee_user()),
            patch("core.freeipa.user.FreeIPAUser.get_many", return_value={"pendinguser": Mock()}),
            patch("core.account_invitations.find_account_invitation_matches", return_value=["pendinguser"]),
        ):
            resp = self.client.post(reverse("api-account-invitations-refresh"))

        self.assertEqual(resp.status_code, 200)
        invitation.refresh_from_db()
        self.assertIsNotNone(invitation.accepted_at)
        self.assertEqual(invitation.freeipa_matched_usernames, ["pendinguser"])

    def test_account_invitations_refresh_emits_signal_only_for_first_email_match_acceptance(self) -> None:
        login_as_freeipa(self.client, "committee")

        invitation = AccountInvitation.objects.create(
            email="pending@example.com",
            full_name="Pending User",
            note="",
            invited_by_username="committee",
        )
        signal_module = importlib.import_module("core.signals")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=self._committee_user()),
            patch("core.account_invitations.find_account_invitation_matches", return_value=["pendinguser"]),
            patch("core.account_invitations.confirm_existing_usernames", return_value=["pendinguser"]),
            patch.object(signal_module.account_invitation_accepted, "send", autospec=True) as send_mock,
            self.captureOnCommitCallbacks(execute=True),
        ):
            first_response = self.client.post(reverse("api-account-invitations-refresh"))
            second_response = self.client.post(reverse("api-account-invitations-refresh"))

        self.assertEqual(first_response.status_code, 200)
        self.assertEqual(second_response.status_code, 200)
        invitation.refresh_from_db()
        self.assertIsNotNone(invitation.accepted_at)
        send_mock.assert_called_once()
        kwargs = send_mock.call_args.kwargs
        self.assertEqual(kwargs.get("actor"), "committee")
        self.assertEqual(kwargs.get("account_invitation").pk, invitation.pk)

    def test_account_invitations_refresh_does_not_accept_org_linked_invitation_from_account_match(self) -> None:
        login_as_freeipa(self.client, "committee")

        organization = Organization.objects.create(
            name="Pending Claim Org",
            business_contact_email="contact@example.com",
        )
        invitation = AccountInvitation.objects.create(
            email="pending-claim@example.com",
            full_name="Pending Claim User",
            note="",
            invited_by_username="committee",
            organization=organization,
            email_template_name=settings.ORG_CLAIM_INVITATION_EMAIL_TEMPLATE_NAME,
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=self._committee_user()),
            patch("core.account_invitations.find_account_invitation_matches", return_value=["pendingclaim"]),
        ):
            resp = self.client.post(reverse("api-account-invitations-refresh"))

        self.assertEqual(resp.status_code, 200)
        invitation.refresh_from_db()
        self.assertIsNone(invitation.accepted_at)
        self.assertEqual(invitation.freeipa_matched_usernames, ["pendingclaim"])

    def test_account_invitations_refresh_clears_stale_accepted(self) -> None:
        login_as_freeipa(self.client, "committee")

        invitation = AccountInvitation.objects.create(
            email="stale@example.com",
            full_name="Stale User",
            note="",
            invited_by_username="committee",
            accepted_at=timezone.now(),
            freeipa_matched_usernames=["staleuser"],
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=self._committee_user()),
            patch("core.account_invitations.confirm_existing_usernames", return_value=[]),
        ):
            resp =self.client.post(reverse("api-account-invitations-refresh"))

        self.assertEqual(resp.status_code, 200)
        invitation.refresh_from_db()
        self.assertIsNone(invitation.accepted_at)
        self.assertEqual(invitation.freeipa_matched_usernames, [])

    def test_account_invitations_refresh_clears_stale_accepted_without_emitting_signal(self) -> None:
        login_as_freeipa(self.client, "committee")

        invitation = AccountInvitation.objects.create(
            email="stale@example.com",
            full_name="Stale User",
            note="",
            invited_by_username="committee",
            accepted_at=timezone.now(),
            freeipa_matched_usernames=["staleuser"],
        )
        signal_module = importlib.import_module("core.signals")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=self._committee_user()),
            patch("core.account_invitations.confirm_existing_usernames", return_value=[]),
            patch.object(signal_module.account_invitation_accepted, "send", autospec=True) as send_mock,
        ):
            response = self.client.post(reverse("api-account-invitations-refresh"))

        self.assertEqual(response.status_code, 200)
        invitation.refresh_from_db()
        self.assertIsNone(invitation.accepted_at)
        send_mock.assert_not_called()

    @override_settings(PUBLIC_BASE_URL="")
    def test_build_invitation_email_context_raises_when_public_base_url_missing(self) -> None:
        invitation = AccountInvitation.objects.create(
            email="absolute@example.com",
            invited_by_username="committee",
        )

        with self.assertRaisesMessage(ValueError, "PUBLIC_BASE_URL"):
            _build_invitation_email_context(invitation=invitation, actor_username="committee")
