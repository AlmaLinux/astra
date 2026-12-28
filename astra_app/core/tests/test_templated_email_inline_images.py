import io
import tempfile
from unittest.mock import patch

from django.test import TestCase, override_settings

# Minimal valid 1x1 PNG so MIMEImage can infer the subtype.
_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
    b"\x00\x00\x00\x0bIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)


class TemplatedEmailInlineImagesTests(TestCase):
    @override_settings(
        AWS_STORAGE_BUCKET_NAME="almalinux-astra",
        AWS_S3_CUSTOM_DOMAIN="static.astra.almalinux.org",
    )
    def test_storage_key_accepts_custom_domain_without_bucket(self) -> None:
        from core.templated_email import _storage_key_from_inline_image_arg

        key = _storage_key_from_inline_image_arg(
            "https://static.astra.almalinux.org/mail-images/logo.svg"
        )

        self.assertEqual(key, "mail-images/logo.svg")

    @override_settings(AWS_STORAGE_BUCKET_NAME="astra-media", AWS_S3_CUSTOM_DOMAIN="https://cdn.example/assets")
    def test_every_way_of_pasting_an_image_address_reads_the_same_file(self) -> None:
        from core.templated_email import queue_composed_email

        def send(image: str) -> None:
            queue_composed_email(
                recipients=["alice@example.com"],
                sender="noreply@example.com",
                subject_source="S",
                text_source="T",
                html_source=f"<img src=\"{{% inline_image '{image}' %}}\" />",
                context={},
                strict_inline_images=True,
            )

        for image in (
            "mail-images/logo.png",
            "/mail-images/logo.png",
            "astra-media/mail-images/logo.png",
            "https://s3.example/astra-media/mail-images/logo.png",
            "https://astra-media.s3.example/mail-images/logo.png",
            "https://cdn.example/assets/mail-images/logo.png",
        ):
            with (
                self.subTest(image=image),
                patch("core.templated_email.default_storage.open", return_value=io.BytesIO(_PNG_BYTES)) as open_mock,
                patch("post_office.models.Email.dispatch"),
            ):
                send(image)
                open_mock.assert_called_once_with("mail-images/logo.png", "rb")

        # Neither another site nor another part of the configured domain is the image library.
        for image in ("https://example.com/mail-images/logo.png", "https://cdn.example/other/mail-images/logo.png"):
            with self.subTest(image=image), patch("core.templated_email.default_storage.open") as open_mock:
                with self.assertRaisesRegex(ValueError, "configured storage bucket"):
                    send(image)
                open_mock.assert_not_called()

    def test_images_that_cannot_be_sent_as_asked_stop_the_email(self) -> None:
        from post_office.models import Email

        from core.templated_email import queue_composed_email, validate_email_template_sources

        tag = "{% inline_image 'mail-images/logo.png' %}"

        def send() -> None:
            queue_composed_email(
                recipients=["alice@example.com"],
                sender="noreply@example.com",
                subject_source="S",
                text_source="T",
                html_source=tag,
                context={},
                strict_inline_images=True,
            )

        for stored, error in (
            ({"side_effect": FileNotFoundError}, "No such file in storage"),
            ({"return_value": io.BytesIO(b"x" * (10 * 1024 * 1024 + 1))}, "too large"),
        ):
            with self.subTest(error=error), patch("core.templated_email.default_storage.open", **stored):
                with self.assertRaisesRegex(Exception, error):
                    send()

        self.assertEqual(Email.objects.count(), 0)

        # Images are HTML only; the author is told at save time.
        with self.assertRaisesRegex(ValueError, "The plain-text version cannot use"):
            validate_email_template_sources(name="t", subject="S", html_content="", text_content=tag)
        with self.assertRaisesRegex(ValueError, "The subject cannot use"):
            validate_email_template_sources(name="t", subject=f"S {tag}", html_content="", text_content="T")

    @override_settings(AWS_STORAGE_BUCKET_NAME="astra-media")
    def test_queue_templated_email_drops_missing_inline_image_in_storage(self) -> None:
        """Missing inline images must not block email queuing.

        This catches regressions where `{% inline_image 'http(s)://...' %}`
        raises FileNotFoundError/ValueError and prevents emails from going out.
        """

        from post_office.models import EmailTemplate

        from core.templated_email import queue_templated_email

        EmailTemplate.objects.create(
            name="inline-image-missing-test",
            subject="Reset for {{ username }}",
            html_content=(
                "<img src=\"{% inline_image 'http://localhost:9000/astra-media/mail-images/logo.png' %}\" />\n"
                "<p>{{ reset_url }}</p>"
            ),
            content="Reset: {{ reset_url }}",
        )

        with (
            patch("core.templated_email.default_storage.open", side_effect=FileNotFoundError),
            patch("core.templated_email.logger.warning") as warning_mock,
            patch("post_office.models.Email.dispatch"),
        ):
            email = queue_templated_email(
                recipients=["alice@example.com"],
                sender="noreply@example.com",
                template_name="inline-image-missing-test",
                context={"username": "alice", "reset_url": "http://example.test/reset"},
            )

        self.assertIsNotNone(email.pk)
        self.assertIn("http://example.test/reset", email.html_message)

        warning_mock.assert_called_once()
        _warning_args, warning_kwargs = warning_mock.call_args
        extra = warning_kwargs.get("extra") or {}

        self.assertEqual(extra.get("event"), "astra.email.inline_image.missing")
        self.assertEqual(extra.get("component"), "email")
        self.assertEqual(extra.get("outcome"), "warning")
        self.assertEqual(extra.get("template_name"), "inline-image-missing-test")
        self.assertEqual(
            extra.get("image_ref"),
            "http://localhost:9000/astra-media/mail-images/logo.png",
        )
        self.assertEqual(extra.get("correlation_id"), "email.templated.queue")

    @override_settings(AWS_STORAGE_BUCKET_NAME="astra-media")
    def test_bulk_saved_emails_carry_their_inline_images(self) -> None:
        """Bulk runs build emails with commit=False; their inline images must still be sent,
        stored once and shared by every email in the run."""
        from post_office.models import Attachment

        from core.templated_email import bulk_save_emails, queue_composed_email

        png_bytes = (
            b"\x89PNG\r\n\x1a\n"
            b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
            b"\x00\x00\x00\x0bIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4"
            b"\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        html = "{% load post_office %}<img src=\"{% inline_image 'http://localhost:9000/astra-media/mail-images/logo.png' %}\" />"

        with (
            patch("core.templated_email.default_storage.open", side_effect=lambda *_args: io.BytesIO(png_bytes)),
            patch("post_office.models.Email.dispatch"),
        ):
            emails = [
                queue_composed_email(
                    recipients=[address],
                    sender="noreply@example.com",
                    subject_source="Hello",
                    text_source="Hi",
                    html_source=html,
                    context={},
                    commit=False,
                )
                for address in ["alice@example.com", "bob@example.com"]
            ]
            bulk_save_emails(emails)

        self.assertEqual(Attachment.objects.count(), 1)
        for email in emails:
            image_parts = [
                part for part in email.email_message().message().walk() if part.get_content_maintype() == "image"
            ]
            self.assertEqual(len(image_parts), 1)
            self.assertEqual(image_parts[0].get_payload(decode=True), png_bytes)

    @override_settings(AWS_STORAGE_BUCKET_NAME="astra-media")
    def test_delivered_inline_image_decodes_to_original_bytes(self) -> None:
        """post_office copies our attachment headers verbatim and never encodes the
        payload itself, so the stored bytes must match the declared base64 encoding."""
        from core.templated_email import queue_composed_email

        png_bytes = (
            b"\x89PNG\r\n\x1a\n"
            b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
            b"\x00\x00\x00\x0bIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4"
            b"\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        html = "{% load post_office %}<img src=\"{% inline_image 'http://localhost:9000/astra-media/mail-images/logo.png' %}\" />"

        with (
            patch("core.templated_email.default_storage.open", return_value=io.BytesIO(png_bytes)),
            patch("post_office.models.Email.dispatch"),
        ):
            email = queue_composed_email(
                recipients=["alice@example.com"],
                sender="noreply@example.com",
                subject_source="Hello",
                text_source="Hi",
                html_source=html,
                context={},
            )

        image_parts = [part for part in email.email_message().message().walk() if part.get_content_maintype() == "image"]
        self.assertEqual(len(image_parts), 1)
        self.assertEqual(image_parts[0].get_payload(decode=True), png_bytes)
        self.assertIn(f'src="cid:{image_parts[0]["Content-ID"].strip("<>")}"', email.html_message)

    @override_settings(AWS_STORAGE_BUCKET_NAME="astra-media")
    def test_unquoted_inline_image_key_sends(self) -> None:
        """The unquoted form previews and saves, so it must also send (it used to fail to compile)."""
        from post_office.models import Attachment

        from core.templated_email import queue_composed_email

        with (
            patch("core.templated_email.default_storage.open", return_value=io.BytesIO(_PNG_BYTES)),
            patch("post_office.models.Email.dispatch"),
        ):
            email = queue_composed_email(
                recipients=["alice@example.com"],
                sender="noreply@example.com",
                subject_source="Hello",
                text_source="Hi",
                html_source='<img src="{% inline_image mail-images/logo.png %}" />',
                context={},
            )

        self.assertEqual(Attachment.objects.count(), 1)
        self.assertIn('src="cid:', email.html_message)

    def test_inline_image_is_limited_to_the_mail_image_library(self) -> None:
        """Only quoted/unquoted keys under mail-images/ are accepted, so no path, variable or
        filter form can reach the filesystem or other bucket prefixes."""
        from core.templated_email import queue_composed_email, validate_email_template_sources

        with tempfile.NamedTemporaryFile(suffix=".png") as image:
            image.write(_PNG_BYTES)
            image.flush()
            rejected = [
                "{% inline_image '/etc/hostname' as x %}{{ x }}",
                f"{{% inline_image '{image.name}' as x %}}{{{{ x }}}}",
                f"{{% inline_image '{image.name}'|lower %}}",
                f"{{% inline_image {image.name} %}}",
                "{% inline_image 'post_office_attachments/x.png' %}",
                "{% inline_image some_variable %}",
                # Storage normalises the key, so this would open avatars/u.png.
                "{% inline_image 'mail-images/../avatars/u.png' %}",
                "{% inline_image 'mail-images/a/../../avatars/u.png' %}",
            ]
            for source in rejected:
                with self.subTest(source=source), patch("core.templated_email.default_storage.open") as open_mock:
                    with self.assertRaises(ValueError):
                        validate_email_template_sources(name="t", subject="S", html_content=source, text_content="T")
                    with self.assertRaises(Exception):  # noqa: B017 - any refusal will do at send
                        queue_composed_email(
                            recipients=["alice@example.com"],
                            sender="noreply@example.com",
                            subject_source="S",
                            text_source="T",
                            html_source=source,
                            context={},
                            strict_inline_images=True,
                        )
                    open_mock.assert_not_called()

    @override_settings(AWS_STORAGE_BUCKET_NAME="astra-media")
    def test_bulk_run_reads_each_image_and_the_layout_once(self) -> None:
        """A run of many recipients must not download the same image or reload the layout per recipient."""
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from post_office.models import Attachment, EmailTemplate

        from core import mail_runs
        from core.mail_runner import process_mail_runs
        from core.models import MailRunKind
        from core.templated_email import EMAIL_LAYOUT_TEMPLATE_NAME

        # A migration seeds the layout; replace its HTML with one that has a single logo image.
        EmailTemplate.objects.filter(name=EMAIL_LAYOUT_TEMPLATE_NAME).update(
            html_content="<img src=\"{% inline_image 'mail-images/logo.png' %}\" />{% block content %}{% endblock %}"
        )
        child = (
            "{% extends 'email-layout' %}{% block content %}"
            "<img src=\"{% inline_image 'mail-images/banner.png' %}\" />{% endblock %}"
        )

        mail_runs.start(
            kind=MailRunKind.send_mail,
            scope="operator",
            actor="operator",
            spec={
                "subject": "Hello",
                "html_content": child,
                "text_content": "Hi",
                "cc": [],
                "bcc": [],
                "reply_to": [],
                "attachment_ids": [],
                "membership_request_id": None,
                "email_kind": "",
            },
            recipients=[
                {"context": {"email": address}, "note": False}
                for address in ["a@example.com", "b@example.com", "c@example.com"]
            ],
        )

        with (
            patch(
                "core.templated_email.default_storage.open",
                side_effect=lambda key, *_args: io.BytesIO(_PNG_BYTES + key.encode()),
            ) as open_mock,
            patch("post_office.models.Email.dispatch"),
            CaptureQueriesContext(connection) as queries,
        ):
            process_mail_runs()

        self.assertEqual(mail_runs.read(scope="operator", kind=MailRunKind.send_mail).emailed, 3)
        self.assertEqual(
            sorted(call.args[0] for call in open_mock.call_args_list),
            ["mail-images/banner.png", "mail-images/logo.png"],
        )
        self.assertEqual(Attachment.objects.count(), 2)
        sql = [query["sql"] for query in queries]
        self.assertEqual(sum('FROM "post_office_emailtemplate"' in statement for statement in sql), 1)
        # Scans of the unindexed JSON column: per image, one existence check while rendering and one
        # lookup to link the batch; never one per recipient.
        self.assertEqual(sum('FROM "post_office_attachment"' in statement and "@>" in statement for statement in sql), 4)
