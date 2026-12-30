import importlib
from typing import Any

from django.apps import apps
from django.conf import settings
from django.core.cache import cache
from django.test import TestCase, override_settings
from post_office.models import Email, EmailTemplate

from core.account_security import send_account_security_notice, send_email_change_notice
from core.freeipa.user import FreeIPAUser
from core.templated_email import queue_templated_email
from core.tests.utils_test_data import patch_freeipa_users

_RESET_URL = "https://accounts.example.org/password-reset/"
_SUPPORT_URL = "mailto:help@example.org"


def _alice() -> FreeIPAUser:
    return FreeIPAUser(
        "alice",
        {"uid": ["alice"], "displayname": ["Alice O'Hara <A&B>"], "mail": ["new@example.org"]},
    )


@override_settings(PUBLIC_BASE_URL="https://accounts.example.org", DEFAULT_FROM_EMAIL="Alma <help@example.org>")
class SecurityNoticeLinkTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        cache.clear()

    def _by_recipient(self) -> dict[str, Email]:
        return {email.to[0]: email for email in Email.objects.all()}

    def assert_links_both(self, email: Email) -> None:
        self.assertIn(
            f'<a href="{_RESET_URL}" style="',
            email.html_message,
        )
        self.assertRegex(email.html_message, r">Reset your password</a> right away and <a [^>]*>contact support</a>\.")
        self.assertIn(f'href="{_SUPPORT_URL}"', email.html_message)
        self.assertIn(
            f"[Reset your password]({_RESET_URL}) right away and [contact support]({_SUPPORT_URL}).", email.message
        )

    def test_only_the_replaced_address_is_told_that_a_reset_will_not_reach_it(self) -> None:
        with patch_freeipa_users(_alice()):
            send_email_change_notice(username="alice", attr="mail", old="old@example.org", new="new@example.org")

        sent = self._by_recipient()
        old = sent["old@example.org"]
        self.assertRegex(
            old.html_message,
            rf'<a href="{_SUPPORT_URL}"[^>]*>Contact support</a> right away; '
            r"a password reset won't reach you at this address any more\.",
        )
        self.assertNotIn(_RESET_URL, old.html_message)
        self.assertNotIn("Reset your password", old.html_message)
        self.assertIn(
            f"[Contact support]({_SUPPORT_URL}) right away; a password reset won't reach you at this address any more.",
            old.message,
        )
        self.assertNotIn(_RESET_URL, old.message)
        self.assert_links_both(sent["new@example.org"])
        self.assertNotIn("won't reach you", sent["new@example.org"].message)
        # Names are escaped in HTML only.
        self.assertIn("Hello Alice O'Hara &lt;A&amp;B&gt;,", old.html_message)
        self.assertIn("Hello Alice O'Hara <A&B>,", old.message)

    def test_other_security_changes_link_both_the_reset_and_support(self) -> None:
        with patch_freeipa_users(_alice()):
            send_account_security_notice(username="alice", change="Your password was changed.")
            send_email_change_notice(username="alice", attr="fasRHBZEmail", old="", new="bz@example.org")

        self.assertEqual(Email.objects.count(), 2)
        for email in Email.objects.all():
            self.assert_links_both(email)

    def test_the_links_are_filled_when_the_template_is_sent_by_hand(self) -> None:
        email = queue_templated_email(
            recipients=["someone@example.org"],
            sender=settings.DEFAULT_FROM_EMAIL,
            template_name=settings.ACCOUNT_SECURITY_CHANGE_EMAIL_TEMPLATE_NAME,
            context={"username": "alice", "full_name": "Alice", "change": "Something changed."},
        )

        self.assert_links_both(email)


class SecurityNoticeMigrationTests(TestCase):
    def _reword(self) -> None:
        migration: Any = importlib.import_module("core.migrations.0153_security_notice_links")
        migration.reword(apps, None)

    def _template(self) -> EmailTemplate:
        return EmailTemplate.objects.get(name="account-security-change")

    def test_a_reworded_template_is_left_alone(self) -> None:
        # Only the text part was reworded: changing the HTML alone would leave the two disagreeing.
        template = self._template()
        template.html_content = "<p>Reset your password right away and contact support.</p>"
        template.content = "Ring us.\n"
        template.save()

        self._reword()

        template = self._template()
        self.assertEqual(template.html_content, "<p>Reset your password right away and contact support.</p>")
        self.assertEqual(template.content, "Ring us.\n")

    def test_running_again_changes_nothing(self) -> None:
        before = self._template()

        self._reword()

        after = self._template()
        self.assertEqual((after.html_content, after.content), (before.html_content, before.content))
