import datetime
import importlib
import re
from typing import Any

from django.apps import apps
from django.conf import settings
from django.test import TestCase, override_settings
from django.utils import timezone
from post_office.models import Email, EmailTemplate

from core.elections_services.emails import (
    build_voting_credential_email_context,
    election_vote_url_with_credential_fragment,
)
from core.models import Election
from core.templated_email import queue_templated_email
from core.tests.utils_test_data import patch_freeipa_users

_REMINDER_TEMPLATE_NAME = "election-voting-reminder"
_CREDENTIAL = "C4SqDzfcmjwC0TvAYg_vfOtOCRtZbHqEYGy5Y4lKIo"


@override_settings(PUBLIC_BASE_URL="https://accounts.example.org")
class ElectionEmailVoteButtonTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        now = timezone.now()
        self.election = Election.objects.create(
            name="Board election",
            start_datetime=now,
            end_datetime=now + datetime.timedelta(days=7),
            number_of_seats=1,
        )

    def _send(self, template_name: str) -> Email:
        with patch_freeipa_users():
            context = build_voting_credential_email_context(
                election=self.election, username="alice", credential_public_id=_CREDENTIAL
            )
        return queue_templated_email(
            recipients=["alice@example.org"],
            sender=settings.DEFAULT_FROM_EMAIL,
            template_name=template_name,
            context=context,
        )

    def test_the_credential_email_and_its_reminder_lead_with_a_button_to_the_ballot(self) -> None:
        url = election_vote_url_with_credential_fragment(election=self.election, credential_public_id=_CREDENTIAL)
        for name in (settings.ELECTION_VOTING_CREDENTIAL_EMAIL_TEMPLATE_NAME, _REMINDER_TEMPLATE_NAME):
            with self.subTest(name=name):
                email = self._send(name)

                # The button follows the first sentence; the link further down stays.
                self.assertRegex(
                    email.html_message,
                    r"<strong>Board election</strong>\.</p>\s*"
                    rf'<p[^>]*><a class="button" href="{re.escape(url)}"[^>]*>Open ballot</a></p>',
                )
                self.assertEqual(email.html_message.count(f'href="{url}"'), 2)
                self.assertIn(f"**Board election**.\n\n[Open ballot]({url})\n\n", email.message)
                self.assertEqual(email.message.count(f"[Open ballot]({url})"), 2)


class ElectionEmailMigrationTests(TestCase):
    def _reword(self) -> None:
        migration: Any = importlib.import_module("core.migrations.0155_election_email_phone_layout")
        migration.reword(apps, None)

    def test_a_reworded_template_is_left_alone(self) -> None:
        template = EmailTemplate.objects.get(name=_REMINDER_TEMPLATE_NAME)
        template.html_content = "<p>Vote in <strong>{{ election_name }}</strong> now.</p>"
        template.content = "Vote in {{ election_name }} now."
        template.save()

        self._reword()

        template.refresh_from_db()
        self.assertEqual(template.html_content, "<p>Vote in <strong>{{ election_name }}</strong> now.</p>")
        self.assertEqual(template.content, "Vote in {{ election_name }} now.")

    def test_running_again_changes_nothing(self) -> None:
        before = {t.name: (t.html_content, t.content) for t in EmailTemplate.objects.all()}

        self._reword()

        self.assertEqual({t.name: (t.html_content, t.content) for t in EmailTemplate.objects.all()}, before)
