
import json
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase
from django.urls import reverse
from post_office.models import Email

from core.freeipa.user import FreeIPAUser
from core.models import FreeIPAPermissionGrant, MembershipRequest, Note, Organization
from core.permissions import ASTRA_ADD_SEND_MAIL
from core.tests.utils_test_data import (
    deliver_mail_runs_inline,
    ensure_membership_type,
    grant_permission,
    login_as_freeipa,
    patch_freeipa_users,
)


class SendMailMembershipContactedNoteTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        patcher = deliver_mail_runs_inline()
        patcher.start()
        self.addCleanup(patcher.stop)
        grant_permission(
            settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
            ASTRA_ADD_SEND_MAIL,
            principal_type=FreeIPAPermissionGrant.PrincipalType.group,
        )

        ensure_membership_type("individual")

    def _send(
        self,
        *,
        to: str,
        extra_users: list[FreeIPAUser],
        membership_request: MembershipRequest,
        sender: FreeIPAUser | None = None,
        manual_to: str = "",
        action_status: str = "",
    ) -> None:
        # The default sender is a committee member, whose seeded grants include membership notes.
        sender = sender or FreeIPAUser(
            "reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]}
        )
        login_as_freeipa(self.client, sender.username)
        with (
            patch_freeipa_users(sender, *extra_users),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[sender, *extra_users]),
        ):
            resp = self.client.post(
                reverse("api-send-mail-send"),
                data={
                    **(
                        {"recipient_mode": "manual", "manual_to": manual_to}
                        if manual_to
                        else {"recipient_mode": "users", "user_usernames": [to]}
                    ),
                    "action_status": action_status,
                    "subject": "Hello",
                    "html_content": "<p>Hi</p>",
                    "text_content": "Hi",
                    "extra_context_json": json.dumps({"membership_request_id": str(membership_request.pk)}),
                },
            )
        self.assertEqual(resp.status_code, 200)
        expected: dict[str, object] = {"ok": True, "sent": 1}
        # A send that is noted on the request also says which request that was.
        if Note.objects.filter(membership_request=membership_request, action__type="contacted").exists():
            expected["membership_request"] = {
                "id": membership_request.pk,
                "status": membership_request.status,
                "target": membership_request.requested_username or membership_request.organization_display_name,
            }
        self.assertEqual(resp.json(), expected)

    @staticmethod
    def _user(username: str) -> FreeIPAUser:
        return FreeIPAUser(username, {"uid": [username], "mail": [f"{username}@example.com"]})

    def test_send_records_contacted_action_note_for_the_requester_when_reviewer_can_write_notes(self) -> None:
        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")

        self._send(to="alice", extra_users=[self._user("alice")], membership_request=req)

        self.assertTrue(
            Note.objects.filter(
                membership_request=req,
                username="reviewer",
                action__type="contacted",
                action__kind="custom",
                action__email_id=Email.objects.get(to=["alice@example.com"]).pk,
            ).exists()
        )

    def test_send_with_only_send_mail_permission_sends_but_adds_no_note(self) -> None:
        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")

        grant_permission("mailer", ASTRA_ADD_SEND_MAIL)

        self._send(
            to="alice",
            extra_users=[self._user("alice")],
            membership_request=req,
            sender=self._user("mailer"),
        )

        self.assertFalse(Note.objects.filter(membership_request=req).exists())

    def test_the_note_says_which_decision_the_email_followed(self) -> None:
        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")

        for action_status, kind in (
            ("approved", "approved"),
            ("accepted", "approved"),
            ("rejected", "rejected"),
            ("rfi", "rfi"),
            ("on_hold", "rfi"),
        ):
            with self.subTest(action_status=action_status):
                self._send(to="alice", extra_users=[self._user("alice")], membership_request=req, action_status=action_status)

                self.assertEqual(Note.objects.filter(membership_request=req).latest("pk").action["kind"], kind)

    def test_only_the_email_to_an_organizations_contact_is_noted(self) -> None:
        organization = Organization.objects.create(name="Org", business_contact_email="Contact@Example.com")
        req = MembershipRequest.objects.create(requested_organization=organization, membership_type_id="individual")

        self._send(to="", manual_to="other@example.com", extra_users=[], membership_request=req)
        self.assertFalse(Note.objects.filter(membership_request=req).exists())

        self._send(to="", manual_to="contact@example.com", extra_users=[], membership_request=req)
        self.assertEqual(Note.objects.get(membership_request=req).action["type"], "contacted")

    def test_send_to_someone_other_than_the_requester_adds_no_note(self) -> None:
        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")

        self._send(to="bob", extra_users=[self._user("alice"), self._user("bob")], membership_request=req)

        self.assertFalse(Note.objects.filter(membership_request=req).exists())
