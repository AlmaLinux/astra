
from django.core.mail import EmailMessage
from django.test import TestCase


class MembershipRfiEmailTemplateIntegrityTests(TestCase):
    def test_rfi_template_has_subject_and_plaintext_is_not_html(self) -> None:
        from post_office.models import EmailTemplate

        tpl = EmailTemplate.objects.get(name="membership-request-rfi")

        self.assertTrue(str(tpl.subject or "").strip())

        plaintext = str(tpl.content or "")
        self.assertTrue(plaintext.strip())

        # Regression: some installs ended up with HTML copied into the plaintext part.
        self.assertNotIn("<p", plaintext)
        self.assertNotIn("</", plaintext)

    def test_rfi_template_subject_is_not_folded(self) -> None:
        from post_office.models import EmailTemplate

        tpl = EmailTemplate.objects.get(name="membership-request-rfi")
        msg = EmailMessage(subject=tpl.subject, body="body", from_email="from@example.com", to=["to@example.com"])
        headers = msg.message().as_string().split("\n\n", 1)[0].splitlines()
        idx = next(i for i, line in enumerate(headers) if line.startswith("Subject:"))

        # Some downstream tooling appears to treat folded Subject headers as malformed.
        self.assertFalse(idx + 1 < len(headers) and headers[idx + 1].startswith((" ", "\t")))
