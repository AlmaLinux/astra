import io
from contextlib import redirect_stdout
from importlib import import_module

from django.apps import apps
from django.test import TestCase
from post_office.models import EmailTemplate

_WORDING = import_module("core.migrations.0147_update_election_email_templates_for_algorithm_2")
_SHIPPED_RECEIPT = import_module("core.migrations.0096_update_election_vote_receipt_template_ballot_verification_copy")
_SHIPPED_CONCLUDED = import_module("core.migrations.0098_create_election_voting_reminder_and_concluded_email_templates")

RECEIPT = "election-vote-receipt"
CONCLUDED = "election-concluded"
REMINDER = "election-voting-reminder"
CREDENTIAL = "election-voting-credential"
# The line the credential and reminder emails gain.
KEEP_EMAIL_LINE = "<li>Keep this email if you want to verify your ballot after the election.</li>"


def _run_migration() -> str:
    output = io.StringIO()
    with redirect_stdout(output):
        _WORDING.update_election_email_templates(apps, None)
    return output.getvalue()


class ElectionEmailTemplateWordingMigrationTests(TestCase):
    def _restore_shipped_templates(self) -> None:
        """The templates as the earlier migrations left them, before this migration's wording."""
        _SHIPPED_RECEIPT.update_election_vote_receipt_template_ballot_verification_copy(apps, None)
        _SHIPPED_CONCLUDED.forward(apps, None)
        credential = EmailTemplate.objects.get(name=CREDENTIAL)
        credential.html_content = credential.html_content.replace(f"\n{KEEP_EMAIL_LINE}", "")
        credential.save()

    def test_unedited_templates_get_the_new_wording_in_html_and_plain_text(self) -> None:
        self._restore_shipped_templates()

        output = _run_migration()

        receipt = EmailTemplate.objects.get(name=RECEIPT)
        for part in (receipt.html_content, receipt.content):
            self.assertIn("each with its receipt code, ranking and vote weight", part)
            self.assertNotIn("The election closes", part)
            self.assertNotIn("all anonymized ballots and receipts will be published", part)
        self.assertIn("Voting is scheduled to end:", receipt.html_content)
        self.assertIn("so that anyone can recount the result", receipt.content)
        concluded = EmailTemplate.objects.get(name=CONCLUDED)
        self.assertIn("a note of your ranking", concluded.html_content)
        self.assertIn("a note of your ranking", concluded.content)
        for name in (CREDENTIAL, REMINDER):
            template = EmailTemplate.objects.get(name=name)
            self.assertIn(KEEP_EMAIL_LINE, template.html_content)
            self.assertIn("Keep this email if you want to verify your ballot", template.content)
        self.assertEqual(output, "")

    def test_an_edited_template_is_left_alone_and_named(self) -> None:
        self._restore_shipped_templates()
        edited = EmailTemplate.objects.get(name=RECEIPT)
        edited.html_content = edited.html_content.replace(
            "Thank you for participating in the election!", "Thanks a lot for voting!"
        ).replace("Ballots are published without voter identities.", "Ballots are published anonymously.")
        edited.save()
        before = edited.html_content

        output = _run_migration()

        edited.refresh_from_db()
        self.assertEqual(edited.html_content, before)
        self.assertIn(RECEIPT, output)
        # The other templates are still updated, and not reported.
        self.assertIn(KEEP_EMAIL_LINE, EmailTemplate.objects.get(name=REMINDER).html_content)
        self.assertNotIn(REMINDER, output)

    def test_running_it_again_changes_nothing_and_reports_nothing(self) -> None:
        self._restore_shipped_templates()
        _run_migration()
        first = {t.name: t.html_content for t in EmailTemplate.objects.filter(name__in=[RECEIPT, CONCLUDED, REMINDER, CREDENTIAL])}

        output = _run_migration()

        second = {t.name: t.html_content for t in EmailTemplate.objects.filter(name__in=[RECEIPT, CONCLUDED, REMINDER, CREDENTIAL])}
        self.assertEqual(first, second)
        self.assertEqual(output, "")
