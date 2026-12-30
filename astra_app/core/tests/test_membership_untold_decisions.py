"""A decision taken with a custom email stays visibly untold until that email goes out."""

from typing import Any, override

from django.urls import reverse

from core.models import MembershipRequest, MembershipType, Note
from core.tests.membership_committee_case import CommitteeTestCase
from core.tests.utils_test_data import deliver_mail_runs_inline


class UntoldDecisionTests(CommitteeTestCase):
    @override
    def setUp(self) -> None:
        super().setUp()
        patcher = deliver_mail_runs_inline()
        patcher.start()
        self.addCleanup(patcher.stop)
        self.add_user("alice")
        self.membership_request = MembershipRequest.objects.create(
            requested_username="alice", membership_type=MembershipType.objects.get(code="individual")
        )

    def _act(self, action: str, **data: str) -> Any:
        response = self.client.post(
            reverse(f"api-membership-request-{action}", args=[self.membership_request.pk]), data=data
        )
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def _untold(self) -> str | None:
        url = reverse("api-membership-request-detail", args=[self.membership_request.pk])
        return self.client.get(url).json()["committee"]["untold_decision"]

    def _send(self, send_mail: dict[str, Any]) -> Any:
        """Send what Send Mail is prepared with."""
        return self.client.post(
            reverse("api-send-mail-send"),
            data={
                "recipient_mode": "users",
                "user_usernames": [send_mail["to"]],
                "action_status": send_mail["action_status"],
                "subject": "About your request",
                "text_content": "Hello",
                "html_content": "<p>Hello</p>",
                "extra_context_json": f'{{"membership_request_id": "{self.membership_request.pk}"}}',
            },
        ).json()

    def test_each_custom_email_decision_is_untold_until_the_email_is_written_and_sent(self) -> None:
        for action, status, template in (
            ("approve", "approved", "membership-request-approved"),
            ("reject", "rejected", "membership-request-rejected"),
            ("rfi", "on_hold", "membership-request-rfi"),
        ):
            with self.subTest(action=action):
                MembershipRequest.objects.all().delete()
                self.membership_request = MembershipRequest.objects.create(
                    requested_username="alice", membership_type=MembershipType.objects.get(code="individual")
                )
                first_handoff = self._act(action, custom_email="1")["send_mail"]
                self.assertEqual(self._untold(), status)

                # Writing it later prepares Send Mail the same way.
                handoff = self._act("write-email")["send_mail"]
                self.assertEqual(handoff, first_handoff)
                self.assertTrue(handoff["template"].startswith(template), handoff["template"])

                sent = self._send(handoff)

                self.assertEqual(
                    sent["membership_request"],
                    {"id": self.membership_request.pk, "status": status, "target": "alice"},
                )
                self.assertIsNone(self._untold())
                response = self.client.post(
                    reverse("api-membership-request-write-email", args=[self.membership_request.pk])
                )
                self.assertEqual(response.status_code, 400)

    def test_a_standard_email_decision_is_never_untold(self) -> None:
        payload = self._act("reject")

        self.assertTrue(payload["email_queued"])
        self.assertIsNone(self._untold())

    def test_a_mail_for_an_earlier_question_does_not_count_for_the_next(self) -> None:
        self._send(self._act("rfi", custom_email="1")["send_mail"])
        MembershipRequest.objects.filter(pk=self.membership_request.pk).update(status="pending", on_hold_at=None)

        self._act("rfi", custom_email="1")

        self.assertEqual(self._untold(), "on_hold")

    def test_a_decision_recorded_without_how_it_was_told_shows_nothing(self) -> None:
        self._act("reject", custom_email="1")
        Note.objects.filter(action__type="request_rejected").update(action={"type": "request_rejected"})

        self.assertIsNone(self._untold())
