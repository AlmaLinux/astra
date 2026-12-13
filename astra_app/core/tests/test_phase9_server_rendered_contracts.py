import datetime
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from post_office.models import EmailTemplate

from core.freeipa.user import FreeIPAUser
from core.models import AccountInvitation, Election, FreeIPAPermissionGrant, MembershipRequest, MembershipType
from core.permissions import ASTRA_ADD_ELECTION, ASTRA_ADD_MEMBERSHIP, ASTRA_ADD_SEND_MAIL
from core.tests.utils_test_data import ensure_core_categories, grant_permission, login_as_freeipa


class Phase9ServerRenderedContractsTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()

        grant_permission(
            settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
            ASTRA_ADD_MEMBERSHIP,
            principal_type=FreeIPAPermissionGrant.PrincipalType.group,
        )
        grant_permission(
            settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
            ASTRA_ADD_SEND_MAIL,
            principal_type=FreeIPAPermissionGrant.PrincipalType.group,
        )
        grant_permission("reviewer", ASTRA_ADD_ELECTION)

    def _reviewer(self) -> FreeIPAUser:
        return FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
                "memberofindirect_group": [],
            },
        )

    def test_bulk_table_contracts_render_for_membership_requests_and_account_invitations(self) -> None:
        login_as_freeipa(self.client, "reviewer")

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
        MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )
        MembershipRequest.objects.create(
            requested_username="bob",
            membership_type_id="individual",
            status=MembershipRequest.Status.on_hold,
            on_hold_at=timezone.now() - datetime.timedelta(days=1),
        )

        AccountInvitation.objects.create(
            email="pending@example.com",
            full_name="Pending User",
            note="",
            invited_by_username="reviewer",
        )
        AccountInvitation.objects.create(
            email="accepted@example.com",
            full_name="Accepted User",
            note="",
            invited_by_username="reviewer",
            accepted_at=timezone.now(),
        )

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=self._reviewer()):
            requests_resp = self.client.get(reverse("membership-requests"))
            invitations_resp = self.client.get(reverse("account-invitations"))

        self.assertEqual(requests_resp.status_code, 200)
        self.assertEqual(invitations_resp.status_code, 200)

        requests_html = requests_resp.content.decode("utf-8")
        invitations_html = invitations_resp.content.decode("utf-8")

        self.assertIn('data-membership-requests-root', requests_html)
        self.assertIn('data-membership-requests-pending-api-url="/api/v1/membership/requests/pending"', requests_html)
        self.assertIn('data-membership-requests-on-hold-api-url="/api/v1/membership/requests/on-hold"', requests_html)
        self.assertIn('data-membership-request-note-summary-template="/api/v1/membership/notes/__request_id__/summary"', requests_html)
        self.assertIn('data-membership-request-note-detail-template="/api/v1/membership/notes/__request_id__"', requests_html)
        self.assertIn('data-membership-request-note-add-template="/api/v1/membership/requests/__request_id__/notes/add"', requests_html)

        self.assertIn('data-account-invitations-root', invitations_html)
        self.assertIn("src/entrypoints/accountInvitations.ts", invitations_html)
        self.assertIn(
            f'data-account-invitations-pending-api-url="{reverse("api-account-invitations-pending-detail")}"',
            invitations_html,
        )
        self.assertIn(
            f'data-account-invitations-accepted-api-url="{reverse("api-account-invitations-accepted-detail")}"',
            invitations_html,
        )
        self.assertIn(
            f'data-account-invitations-bulk-api-url="{reverse("api-account-invitations-bulk")}"',
            invitations_html,
        )
        self.assertIn(
            'data-account-invitations-resend-api-url="/api/v1/membership/invitations/__invitation_id__/resend"',
            invitations_html,
        )

    def test_compose_embed_contract_renders_for_send_mail_election_edit_and_email_template_edit(self) -> None:
        login_as_freeipa(self.client, "reviewer")

        now = timezone.now()
        election = Election.objects.create(
            name="Compose contract election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.draft,
        )
        template = EmailTemplate.objects.create(
            name="phase9-compose-contract",
            subject="Subject",
            content="Text",
            html_content="<p>HTML</p>",
        )

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=self._reviewer()):
            send_mail_resp = self.client.get(reverse("send-mail"))
            election_edit_resp = self.client.get(reverse("election-edit", args=[election.pk]))
            template_edit_resp = self.client.get(reverse("email-template-edit", kwargs={"template_id": template.pk}))

        self.assertEqual(send_mail_resp.status_code, 200)
        self.assertEqual(election_edit_resp.status_code, 200)
        self.assertEqual(template_edit_resp.status_code, 200)

        send_mail_html = send_mail_resp.content.decode("utf-8")
        self.assertIn('data-send-mail-root=""', send_mail_html)
        self.assertIn('data-send-mail-detail-url="/api/v1/email-tools/send-mail/detail"', send_mail_html)
        self.assertNotIn("data-templated-email-compose", send_mail_html)
        self.assertIn("core/vendor/codemirror/codemirror.min.css", send_mail_html)
        self.assertIn("core/js/templated_email.js", send_mail_html)

        election_edit_html = election_edit_resp.content.decode("utf-8")
        self.assertIn("data-election-edit-root", election_edit_html)
        self.assertNotIn("data-templated-email-compose", election_edit_html)
        self.assertIn("core/vendor/codemirror/codemirror.min.css", election_edit_html)
        self.assertIn("core/js/templated_email.js", election_edit_html)

        template_edit_html = template_edit_resp.content.decode("utf-8")
        self.assertIn("data-email-template-editor-root", template_edit_html)
        self.assertIn("data-email-template-editor-api-url", template_edit_html)
        self.assertIn("core/vendor/codemirror/codemirror.min.css", template_edit_html)
        self.assertIn("core/js/templated_email.js", template_edit_html)
