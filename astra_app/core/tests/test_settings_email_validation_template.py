import importlib
from typing import Any

from django.apps import apps
from django.conf import settings
from django.test import TestCase
from post_office.models import EmailTemplate

from core.templated_email import queue_templated_email

_NAME = "settings-email-validation"


class SettingsEmailValidationTemplateTests(TestCase):
    def test_the_email_greets_once(self) -> None:
        email = queue_templated_email(
            recipients=["new@example.org"],
            sender=settings.DEFAULT_FROM_EMAIL,
            template_name=_NAME,
            context={"username": "alice", "full_name": "Alice User", "email_to_validate": "new@example.org"},
        )

        self.assertEqual(email.html_message.count("Hello Alice User,"), 1)
        self.assertEqual(email.message.count("Hello Alice User,"), 1)

    def test_an_edited_template_loses_only_the_repeated_greeting(self) -> None:
        # The template editor saves Windows line ends.
        template = EmailTemplate.objects.get(name=_NAME)
        template.html_content = "<p>Hello {{ full_name }},</p>\r\n<p>Hello {{ full_name }},</p>\r\n<p>Our own words.</p>"
        template.content = "Hello {{ full_name }},\r\n\r\nHello {{ full_name }},\r\n\r\nOur own words."
        template.save()

        migration: Any = importlib.import_module("core.migrations.0157_single_greeting_in_email_validation")
        migration.drop_repeated_greeting(apps, None)

        template.refresh_from_db()
        self.assertEqual(template.html_content, "<p>Hello {{ full_name }},</p>\r\n<p>Our own words.</p>")
        self.assertEqual(template.content, "Hello {{ full_name }},\r\n\r\nOur own words.")
