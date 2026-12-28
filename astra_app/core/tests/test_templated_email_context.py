from django.test import TestCase
from post_office.models import EmailTemplate

from core.templated_email import queue_templated_email


class PersistedEmailContextTests(TestCase):
    def test_only_lookup_keys_are_stored_not_link_secrets(self) -> None:
        EmailTemplate.objects.create(
            name="context-allow-list-test",
            subject="Hello",
            content="Reset: {{ reset_url }}",
            html_content="",
        )

        email = queue_templated_email(
            recipients=["alice@example.com"],
            sender="from@example.com",
            template_name="context-allow-list-test",
            context={
                "reset_url": "https://example.com/reset/secret-token",
                "invitation_token": "tok",
                "membership_type_code": "individual",
                "organization_id": 7,
            },
        )

        email.refresh_from_db()
        self.assertEqual(
            email.context,
            {
                "template_name": "context-allow-list-test",
                "membership_type_code": "individual",
                "organization_id": 7,
            },
        )
