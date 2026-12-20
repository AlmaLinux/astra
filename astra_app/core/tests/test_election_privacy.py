import datetime
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone
from post_office.models import Email, EmailTemplate

from core import mail_runs
from core.elections_services.ballots import submit_ballot
from core.elections_services.close_tally import close_election
from core.elections_services.emails import (
    election_email_spec,
    send_vote_receipt_email,
    send_voting_credential_email,
)
from core.mail_runner import process_mail_runs
from core.mail_runs import MailRunProgress
from core.models import Election, MailRunKind, VotingCredential
from core.tests.utils_test_data import make_freeipa_user, patch_freeipa_users, record_template_contexts


class ElectionPrivacyTest(TestCase):
    def setUp(self):
        self.enterContext(patch_freeipa_users(make_freeipa_user("alice", email="alice@example.com")))
        self.enterContext(patch("core.freeipa.user.FreeIPAUser.warm_user_cache"))
        self.election = Election.objects.create(
            name="Privacy Test Election",
            start_datetime=timezone.now() - datetime.timedelta(hours=1),
            end_datetime=timezone.now() + datetime.timedelta(hours=1),
            status=Election.Status.open,
            number_of_seats=1,
        )
        self.template = EmailTemplate.objects.create(
            name="test_template",
            subject="Test Subject",
            content="Test Content",
            html_content="<p>Test Content</p>",
        )
        # Mock settings to use this template
        from django.conf import settings
        self.original_cred_template = getattr(settings, "ELECTION_VOTING_CREDENTIAL_EMAIL_TEMPLATE_NAME", "credential_template")
        self.original_receipt_template = getattr(settings, "ELECTION_VOTE_RECEIPT_EMAIL_TEMPLATE_NAME", "receipt_template")
        settings.ELECTION_VOTING_CREDENTIAL_EMAIL_TEMPLATE_NAME = "test_template"
        settings.ELECTION_VOTE_RECEIPT_EMAIL_TEMPLATE_NAME = "test_template"

    def tearDown(self):
        from django.conf import settings
        settings.ELECTION_VOTING_CREDENTIAL_EMAIL_TEMPLATE_NAME = self.original_cred_template
        settings.ELECTION_VOTE_RECEIPT_EMAIL_TEMPLATE_NAME = self.original_receipt_template

    def test_emails_leak_sensitive_info(self):
        # 1. Issue Credential
        username = "alice"
        email_addr = "alice@example.com"
        cred = VotingCredential.objects.create(
            election=self.election,
            public_id="privacy-test-credential-1",
            freeipa_username=username,
            weight=1,
        )

        contexts = record_template_contexts(self)
        send_voting_credential_email(
            election=self.election,
            username=username,
            email=email_addr,
            credential_public_id=cred.public_id,
        )

        # Verify the email exists and was rendered with the credential ID
        self.assertTrue(Email.objects.filter(to=email_addr).exists())
        self.assertIn(cred.public_id, str(contexts["test_template"][-1]))

        # 2. Submit Vote
        from core.models import Candidate
        from core.tests.utils_test_data import seed_row
        candidate = seed_row(Candidate, election=self.election, freeipa_username="bob")
        receipt = submit_ballot(
            election=self.election,
            credential_public_id=cred.public_id,
            ranking=[candidate.id],
        )

        send_vote_receipt_email(
            election=self.election,
            username=username,
            email=email_addr,
            receipt=receipt,
        )

        # Verify receipt email exists and contains ballot hash
        emails = Email.objects.filter(to=email_addr)
        self.assertEqual(emails.count(), 2)
        self.assertIn(receipt.ballot.ballot_hash, str(contexts["test_template"][-1]))

        # 3. Close Election
        close_election(election=self.election)

        # 4. Verify credentials are anonymized for non-open elections.
        cred.refresh_from_db()
        self.assertIsNone(cred.freeipa_username)

        # 5. Verify Emails are deleted (The fix)
        emails_after_close = Email.objects.filter(to=email_addr)
        self.assertEqual(emails_after_close.count(), 0)

    def test_credential_delivery_uses_delivery_safe_privacy_override(self) -> None:
        VotingCredential.objects.create(
            election=self.election, public_id="cred-1", freeipa_username="alice", weight=1
        )
        private_user = type(
            "_User",
            (),
            {
                "email": "alice@example.com",
                "timezone": "UTC",
            },
        )()

        def _get(username: str, **kwargs: object):
            self.assertEqual(username, "alice")
            self.assertFalse(kwargs.get("respect_privacy", True))
            return private_user

        with (
            patch("core.freeipa.user.FreeIPAUser.get", side_effect=_get),
            patch("core.freeipa.user.FreeIPAUser.warm_user_cache"),
            patch(
                "core.mail_runner.send_voting_credential_email",
                autospec=True,
                return_value=None,
            ) as send_mock,
        ):
            mail_runs.start(
                kind=MailRunKind.election_reminder,
                scope=str(self.election.id),
                actor="admin",
                spec=election_email_spec(
                    subject_template=None,
                    html_template=None,
                    text_template=None,
                    include_credentials=True,
                    priority="high",
                ),
                recipients=[{"username": "alice"}],
            )
            process_mail_runs()

        self.assertEqual(
            mail_runs.read(scope=str(self.election.id), kind=MailRunKind.election_reminder),
            MailRunProgress(
                state="done",
                total=1,
                processed=1,
                emailed=1,
                skipped=0,
                failures=0,
                delivered=0,
                pending_delivery=0,
                delivery_failed=0,
            ),
        )
        send_mock.assert_called_once()
        self.assertEqual(send_mock.call_args.kwargs["email"], "alice@example.com")
