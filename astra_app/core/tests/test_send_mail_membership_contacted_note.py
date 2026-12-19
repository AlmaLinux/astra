
import json
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.models import FreeIPAPermissionGrant, MembershipRequest, Note
from core.permissions import ASTRA_ADD_SEND_MAIL
from core.tests.utils_test_data import ensure_membership_type, grant_permission, login_as_freeipa, patch_freeipa_users


class SendMailMembershipContactedNoteTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        patcher = patch("core.mail_progress._spawn", side_effect=lambda target, *, name: target())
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
    ) -> None:
        # The default sender is a committee member, whose seeded grants include membership notes.
        sender = sender or FreeIPAUser(
            "reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]}
        )
        login_as_freeipa(self.client, sender.username)
        with (
            patch_freeipa_users(sender, *extra_users),
            patch("core.views_send_mail.queue_composed_email") as queue_mock,
        ):
            queue_mock.return_value = type("_QueuedEmail", (), {"id": 4242})()
            resp = self.client.post(
                reverse("api-send-mail-send"),
                data={
                    "recipient_mode": "users",
                    "user_usernames": [to],
                    "subject": "Hello",
                    "html_content": "<p>Hi</p>",
                    "text_content": "Hi",
                    "extra_context_json": json.dumps({"membership_request_id": str(membership_request.pk)}),
                },
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"ok": True, "sent": 1})
        queue_mock.assert_called()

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
                action__email_id=4242,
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

    def test_send_to_someone_other_than_the_requester_adds_no_note(self) -> None:
        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")

        self._send(to="bob", extra_users=[self._user("alice"), self._user("bob")], membership_request=req)

        self.assertFalse(Note.objects.filter(membership_request=req).exists())
