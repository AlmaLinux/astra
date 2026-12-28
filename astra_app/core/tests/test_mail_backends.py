import io
from email.message import Message
from unittest.mock import patch

from django.core import mail
from django.core.files.base import ContentFile
from django.core.mail.backends.locmem import EmailBackend as LocmemBackend
from django.test import TestCase, override_settings
from django_ses.models import BlacklistedEmail
from django_ses.signals import bounce_received, complaint_received
from post_office.models import STATUS, Email

from core.mail_backends import SEND_DESPITE_COMPLAINT_HEADER, RelatedInlineImagesMixin
from core.password_reset import send_password_reset_email
from core.templated_email import queue_composed_email
from core.tests.utils_test_data import ensure_email_templates, make_freeipa_user, patch_freeipa_users

# Minimal valid 1x1 PNG for MIME type detection in inline-image rendering.
_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
    b"\x00\x00\x00\x0bIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)
_LOGO_HTML = (
    "{% load post_office %}"
    "<img src=\"{% inline_image 'http://localhost:9000/astra-media/mail-images/logo.png' %}\" /><p>Hi</p>"
)


class _Backend(RelatedInlineImagesMixin, LocmemBackend):
    pass


def _tree(part: Message) -> object:
    if part.is_multipart():
        return (part.get_content_type(), [_tree(child) for child in part.get_payload()])
    return part.get_content_type()


@override_settings(AWS_STORAGE_BUCKET_NAME="astra-media")
class RelatedInlineImagesTests(TestCase):
    def _send(self, *, html_source: str, text_source: str, attachments: dict[str, object] | None = None) -> Message:
        with (
            patch("core.templated_email.default_storage.open", side_effect=lambda *_args: io.BytesIO(_PNG_BYTES)),
            patch("post_office.models.Email.dispatch"),
        ):
            email = queue_composed_email(
                recipients=["alice@example.com"],
                sender="noreply@example.com",
                subject_source="Hello",
                text_source=text_source,
                html_source=html_source,
                context={},
                attachments=attachments,
            )
        _Backend().send_messages([email.email_message()])
        return mail.outbox[-1].message()

    def test_inline_images_are_related_to_the_html_and_other_attachments_stay_attached(self) -> None:
        message = self._send(
            html_source=_LOGO_HTML,
            text_source="Hi",
            attachments={"invoice.pdf": {"file": ContentFile(b"%PDF-1.4"), "mimetype": "application/pdf"}},
        )

        self.assertEqual(
            _tree(message),
            (
                "multipart/mixed",
                [
                    ("multipart/alternative", ["text/plain", ("multipart/related", ["text/html", "image/png"])]),
                    "application/pdf",
                ],
            ),
        )
        image = message.get_payload()[0].get_payload()[1].get_payload()[1]
        self.assertEqual(image.get_payload(decode=True), _PNG_BYTES)
        html = message.get_payload()[0].get_payload()[1].get_payload()[0].get_content()
        self.assertIn(f'src="cid:{image["Content-ID"].strip("<>")}"', html)

    def test_html_only_email_gets_related_images(self) -> None:
        message = self._send(html_source=_LOGO_HTML, text_source="")

        self.assertEqual(_tree(message), ("multipart/mixed", [("multipart/related", ["text/html", "image/png"])]))

    def test_email_without_inline_images_is_unchanged(self) -> None:
        message = self._send(html_source="<p>Hi</p>", text_source="Hi")

        self.assertEqual(_tree(message), ("multipart/alternative", ["text/plain", "text/html"]))


@override_settings(
    SES_BLACKLIST_ENABLED=True, AWS_SES_ADD_COMPLAINT_TO_BLACKLIST=True, AWS_SES_ADD_BOUNCE_TO_BLACKLIST=True
)
class SESPasswordResetAfterComplaintTests(TestCase):
    _ADDRESS = "alice@example.com"

    @classmethod
    def setUpTestData(cls) -> None:
        super().setUpTestData()
        ensure_email_templates()

    def setUp(self) -> None:
        session_patcher = patch("django_ses.boto3.Session")
        self.ses_client = session_patcher.start().return_value.client.return_value
        self.ses_client.send_email.return_value = {"MessageId": "ses-id", "ResponseMetadata": {"RequestId": "req"}}
        self.ses_client.get_account.return_value = {"SendQuota": {"MaxSendRate": 14}}
        self.addCleanup(session_patcher.stop)

    def _complain(self) -> None:
        complaint_received.send(
            sender=self.__class__,
            mail_obj={},
            complaint_obj={"complainedRecipients": [{"emailAddress": self._ADDRESS}]},
            raw_message=b"{}",
        )

    def _bounce(self) -> None:
        bounce_received.send(
            sender=self.__class__,
            mail_obj={},
            bounce_obj={
                "bounceType": "Permanent",
                "bouncedRecipients": [{"emailAddress": self._ADDRESS.upper(), "status": "5.1.1"}],
            },
            raw_message=b"{}",
        )

    def _dispatch_password_reset(self) -> Email:
        with patch_freeipa_users(make_freeipa_user("alice", email=self._ADDRESS)):
            send_password_reset_email(username="alice", email=self._ADDRESS, last_password_change="")
        email = Email.objects.get()
        email.backend_alias = "ses"
        email.dispatch(log_level=2)
        return email

    def _other_mail_status(self) -> int:
        email = Email.objects.create(
            from_email="noreply@example.com", to=[self._ADDRESS], subject="Hi", message="Hi", backend_alias="ses"
        )
        email.dispatch(log_level=2)
        return email.status

    def test_after_a_complaint_only_the_password_reset_is_sent(self) -> None:
        self._complain()

        reset = self._dispatch_password_reset()

        self.assertEqual(reset.status, STATUS.sent)
        # The marker that lets it through is for our backend, not for the recipient.
        raw = self.ses_client.send_email.call_args.kwargs["Content"]["Raw"]["Data"]
        self.assertNotIn(b"X-Astra", raw)
        self.assertEqual(self._other_mail_status(), STATUS.failed)
        self.ses_client.send_email.assert_called_once()

    def test_a_bounce_stops_the_password_reset_too(self) -> None:
        for events in ((self._bounce,), (self._complain, self._bounce), (self._bounce, self._complain)):
            with self.subTest(events=[event.__name__ for event in events]):
                BlacklistedEmail.objects.all().delete()
                Email.objects.all().delete()
                for event in events:
                    event()

                self.assertEqual(self._dispatch_password_reset().status, STATUS.failed)
        self.ses_client.send_email.assert_not_called()

    def test_an_entry_without_a_reason_is_treated_as_a_bounce(self) -> None:
        BlacklistedEmail.objects.create(email=self._ADDRESS)

        self.assertEqual(self._dispatch_password_reset().status, STATUS.failed)
        self.ses_client.send_email.assert_not_called()


@override_settings(SES_BLACKLIST_ENABLED=True)
class SESBlacklistTests(TestCase):
    def setUp(self) -> None:
        BlacklistedEmail.objects.create(email="blocked@example.com")
        session_patcher = patch("django_ses.boto3.Session")
        self.ses_client = session_patcher.start().return_value.client.return_value
        self.ses_client.send_email.return_value = {"MessageId": "ses-id", "ResponseMetadata": {"RequestId": "req"}}
        self.ses_client.get_account.return_value = {"SendQuota": {"MaxSendRate": 14}}
        self.addCleanup(session_patcher.stop)

    def _dispatch(self, *, to: list[str], cc: list[str] | None = None) -> Email:
        email = Email.objects.create(
            from_email="noreply@example.com",
            to=to,
            cc=cc or [],
            subject="Hello",
            message="Hi",
            backend_alias="ses",
        )
        email.dispatch(log_level=2)
        return email

    @override_settings(SES_BLACKLIST_ENABLED=False)
    def test_with_the_blacklist_off_mail_goes_out_without_the_internal_marker(self) -> None:
        email = Email.objects.create(
            from_email="noreply@example.com",
            to=["blocked@example.com"],
            subject="Hello",
            message="Hi",
            headers={SEND_DESPITE_COMPLAINT_HEADER: "1"},
            backend_alias="ses",
        )

        email.dispatch(log_level=2)

        self.assertEqual(email.status, STATUS.sent)
        raw = self.ses_client.send_email.call_args.kwargs["Content"]["Raw"]["Data"]
        self.assertNotIn(SEND_DESPITE_COMPLAINT_HEADER.encode(), raw)

    def test_email_with_only_blacklisted_recipients_is_logged_as_failed(self) -> None:
        email = self._dispatch(to=["Blocked <Blocked@example.com>"])

        self.assertEqual(email.status, STATUS.failed)
        log_entry = email.logs.get()
        self.assertEqual(log_entry.status, STATUS.failed)
        self.assertEqual(log_entry.exception_type, "BlacklistedRecipientsError")
        self.assertIn("Blocked@example.com", log_entry.message)
        self.ses_client.send_email.assert_not_called()

    def test_email_to_a_blacklisted_address_fails_even_when_cc_is_deliverable(self) -> None:
        # django-ses would send it to the CC alone and post_office would log it as sent,
        # though the addressee never gets it.
        for to in (["blocked@example.com"], ["blocked@example.com", "ok@example.com"]):
            with self.subTest(to=to):
                email = self._dispatch(to=to, cc=["committee@example.com"])

                self.assertEqual(email.status, STATUS.failed)
                self.assertEqual(email.logs.get().exception_type, "BlacklistedRecipientsError")
        self.ses_client.send_email.assert_not_called()

    def test_blacklisted_cc_is_dropped_and_the_email_still_goes_to_the_addressee(self) -> None:
        email = self._dispatch(to=["ok@example.com"], cc=["blocked@example.com"])

        self.assertEqual(email.status, STATUS.sent)
        self.ses_client.send_email.assert_called_once()
