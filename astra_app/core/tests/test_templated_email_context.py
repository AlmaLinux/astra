from importlib import import_module

from django.apps import apps
from django.test import TestCase
from post_office.models import Email, EmailTemplate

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


class ScrubEmailContextMigrationTests(TestCase):
    def test_migration_drops_secrets_from_existing_rows_and_keeps_lookup_keys(self) -> None:
        dirty = Email.objects.create(
            from_email="f@example.com",
            to="a@example.com",
            context={
                "template_name": "t",
                "election_id": 3,
                "username": "alice",
                "reset_url": "https://example.com/reset/secret",
                "ballot_hash": "abc",
            },
        )
        clean = Email.objects.create(from_email="f@example.com", to="b@example.com", context={"send_mail_actor": "bob"})
        empty = Email.objects.create(from_email="f@example.com", to="c@example.com")

        migration = import_module("core.migrations.0135_scrub_email_context")
        migration.scrub_email_context(apps, None)

        dirty.refresh_from_db()
        clean.refresh_from_db()
        empty.refresh_from_db()
        self.assertEqual(dirty.context, {"template_name": "t", "election_id": 3, "username": "alice"})
        self.assertEqual(clean.context, {"send_mail_actor": "bob"})
        self.assertFalse(empty.context)
