
import json
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.models import FreeIPAPermissionGrant, MembershipRequest, MembershipType, Note
from core.permissions import ASTRA_ADD_SEND_MAIL
from core.tests.utils_test_data import grant_permission, login_as_freeipa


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

    def test_send_records_contacted_action_note_when_membership_request_id_is_provided(self) -> None:
        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")

        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer),
            patch("core.views_send_mail.queue_composed_email") as queue_mock,
        ):
            queue_mock.return_value = type("_QueuedEmail", (), {"id": 4242})()
            resp = self.client.post(
                reverse("api-send-mail-send"),
                data={
                    "recipient_mode": "manual",
                    "manual_to": "alice@example.com",
                    "cc": "",
                    "bcc": "",
                    "subject": "Hello",
                    "html_content": "<p>Hi</p>",
                    "text_content": "Hi",
                    "extra_context_json": json.dumps({"membership_request_id": str(req.pk)}),
                },
            )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"ok": True, "sent": 1})
        queue_mock.assert_called()
        self.assertTrue(
            Note.objects.filter(
                membership_request=req,
                username="reviewer",
                action__type="contacted",
                action__kind="custom",
                action__email_id=4242,
            ).exists()
        )
