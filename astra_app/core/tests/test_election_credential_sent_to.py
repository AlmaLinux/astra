"""The address the vote and election pages say a voter's credential was emailed to."""

import datetime
from unittest.mock import patch

from django.urls import reverse
from post_office.models import STATUS as POST_OFFICE_STATUS
from post_office.models import Email, RecipientDeliveryStatus

from core.elections_services.ballots import submit_ballot
from core.elections_services.close_tally import close_election
from core.elections_services.emails import send_vote_receipt_email, send_voting_credential_email
from core.freeipa.user import FreeIPAUser
from core.models import Candidate, Election, VotingCredential
from core.tests.test_election_close_privacy import _DraftElectionCase
from core.tests.utils_test_data import ensure_email_templates, login_as_freeipa, patch_freeipa_users

_STARTED_AT = "voter1@example.com"
_RESENT_TO = "voter1-new@example.com"


class CredentialSentToTests(_DraftElectionCase):
    def setUp(self) -> None:
        super().setUp()
        ensure_email_templates()
        # Start sends each voter the composed form of the email (the election has its own text).
        self._start()
        self.election.refresh_from_db()
        Email.objects.update(status=POST_OFFICE_STATUS.sent)

    def _send(
        self,
        address: str,
        *,
        status: int = POST_OFFICE_STATUS.sent,
        delivery: int | None = None,
        composed: bool = True,
        election: Election | None = None,
    ) -> Email:
        email = send_voting_credential_email(
            election=election or self.election,
            username="voter1",
            email=address,
            credential_public_id="x",
            user=self.users[1],
            subject_template="Reminder" if composed else None,
            html_template="<p>Reminder</p>" if composed else None,
            text_template="Reminder" if composed else None,
        )
        assert email is not None
        Email.objects.filter(pk=email.pk).update(status=status, recipient_delivery_status=delivery)
        return email

    def _sent_to(self) -> str | None:
        login_as_freeipa(self.client, "voter1")
        with (
            patch_freeipa_users(*self.users),
            patch("core.views_elections.vote.block_action_without_coc", return_value=None),
        ):
            response = self.client.get(reverse("api-election-vote", args=[self.election.id]))
        self.assertEqual(response.status_code, 200)
        return response.json()["credential_sent_to"]

    def _election_page(self, username: str = "voter1") -> dict[str, object]:
        login_as_freeipa(self.client, username)
        with patch_freeipa_users(*self.users):
            response = self.client.get(reverse("api-election-detail-page", args=[self.election.id]))
        self.assertEqual(response.status_code, 200)
        return response.json()["election"]

    def test_the_election_page_names_where_it_went_not_the_account_address(self) -> None:
        self.users[1] = FreeIPAUser(
            "voter1", {"uid": ["voter1"], "memberof_group": [], "mail": ["moved@example.com"]}
        )

        payload = self._election_page()

        self.assertEqual(payload["credential_sent_to"], _STARTED_AT)
        self.assertNotIn("viewer_email", payload)

    def test_the_election_page_names_no_address_after_a_bounce(self) -> None:
        Email.objects.filter(to=[_STARTED_AT]).update(recipient_delivery_status=RecipientDeliveryStatus.HARD_BOUNCED)

        payload = self._election_page()

        self.assertTrue(payload["can_vote"])
        self.assertIsNone(payload["credential_sent_to"])

    def test_the_election_page_looks_no_address_up_for_someone_who_cannot_vote(self) -> None:
        with patch("core.views_elections.detail.credential_sent_to") as lookup:
            payload = self._election_page("admin")

        self.assertFalse(payload["can_vote"])
        self.assertIsNone(payload["credential_sent_to"])
        lookup.assert_not_called()

    def test_the_election_page_looks_no_address_up_once_the_election_is_not_open(self) -> None:
        close_election(election=self.election)

        with patch("core.views_elections.detail.credential_sent_to") as lookup:
            payload = self._election_page()

        self.assertIsNone(payload["credential_sent_to"])
        lookup.assert_not_called()

    def test_the_account_address_changing_after_the_send_does_not_change_it(self) -> None:
        self.users[1] = FreeIPAUser(
            "voter1", {"uid": ["voter1"], "memberof_group": [], "mail": ["moved@example.com"]}
        )

        self.assertEqual(self._sent_to(), _STARTED_AT)

    def test_a_resend_to_a_new_address_is_the_one_shown(self) -> None:
        self._send(_RESENT_TO)

        self.assertEqual(self._sent_to(), _RESENT_TO)

    def test_delivery_events_other_than_bounces_keep_the_email(self) -> None:
        for delivery in (RecipientDeliveryStatus.DELIVERED, RecipientDeliveryStatus.OPENED):
            with self.subTest(delivery=delivery.name):
                self._send(_RESENT_TO, delivery=delivery)

                self.assertEqual(self._sent_to(), _RESENT_TO)

    def test_a_newest_email_that_bounced_or_never_left_gives_way_to_an_older_good_one(self) -> None:
        bad: dict[str, dict[str, int]] = {
            "soft bounce": {"delivery": RecipientDeliveryStatus.SOFT_BOUNCED},
            "undetermined bounce": {"delivery": RecipientDeliveryStatus.UNDETERMINED_BOUNCED},
            "hard bounce": {"delivery": RecipientDeliveryStatus.HARD_BOUNCED},
            "failed": {"status": POST_OFFICE_STATUS.failed},
            "queued": {"status": POST_OFFICE_STATUS.queued},
        }
        for label, state in bad.items():
            with self.subTest(label):
                newest = self._send(_RESENT_TO, **state)

                self.assertEqual(self._sent_to(), _STARTED_AT)
                newest.delete()

    def test_with_no_good_email_there_is_no_address(self) -> None:
        Email.objects.filter(to=[_STARTED_AT]).update(status=POST_OFFICE_STATUS.failed)
        self._send(_RESENT_TO, delivery=RecipientDeliveryStatus.HARD_BOUNCED)
        self._send(_RESENT_TO, status=POST_OFFICE_STATUS.queued)

        self.assertIsNone(self._sent_to())

    def test_a_vote_receipt_is_not_a_credential_email(self) -> None:
        credential = VotingCredential.objects.get(election=self.election, freeipa_username="voter1")
        candidate = Candidate.objects.get(election=self.election, freeipa_username="alice")
        receipt = submit_ballot(election=self.election, credential_public_id=credential.public_id, ranking=[candidate.id])
        send_vote_receipt_email(
            election=self.election, username="voter1", email=_RESENT_TO, receipt=receipt, user=self.users[1]
        )
        Email.objects.filter(to=[_RESENT_TO]).update(status=POST_OFFICE_STATUS.sent)

        self.assertEqual(self._sent_to(), _STARTED_AT)

    def test_the_templated_and_the_composed_email_are_both_found(self) -> None:
        for composed in (False, True):
            with self.subTest(composed=composed):
                Email.objects.all().delete()
                self._send(_RESENT_TO, composed=composed)

                self.assertEqual(self._sent_to(), _RESENT_TO)

    def test_another_voters_or_elections_email_is_never_used(self) -> None:
        other = Election.objects.create(
            name="Other election",
            start_datetime=self.election.start_datetime,
            end_datetime=self.election.end_datetime + datetime.timedelta(days=1),
            status=Election.Status.open,
        )
        self._send(_RESENT_TO, election=other)
        Email.objects.filter(to=[_STARTED_AT]).delete()

        self.assertIsNone(self._sent_to())

    def test_an_email_with_several_recipients_names_none_of_them(self) -> None:
        # Which address is the voter's cannot be told, and the others are not theirs to see.
        email = self._send(_RESENT_TO)
        Email.objects.filter(pk=email.pk).update(to=["voter2@example.com", _RESENT_TO])

        self.assertEqual(self._sent_to(), _STARTED_AT)

    def test_closing_the_election_leaves_no_stored_email_with_the_address(self) -> None:
        self.assertEqual(self._sent_to(), _STARTED_AT)

        close_election(election=self.election)

        self.assertFalse([email for email in Email.objects.all() if _STARTED_AT in email.to])
