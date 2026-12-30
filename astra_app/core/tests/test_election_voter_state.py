"""What a voter is told about their own vote, and what nobody else is."""

import datetime
import json
from unittest.mock import patch

from django.db import connection
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from post_office.models import STATUS as POST_OFFICE_STATUS
from post_office.models import Email

from core.elections_services.ballots import submit_ballot
from core.elections_services.close_tally import close_election
from core.models import Ballot, Candidate, Election, VotingCredential
from core.tests.test_election_close_privacy import _DraftElectionCase
from core.tests.utils_test_data import ensure_email_templates, login_as_freeipa, patch_freeipa_users


class _OpenElectionCase(_DraftElectionCase):
    """A started election: voter1 to voter3 (and two more) hold a credential, the manager `admin` none."""

    def setUp(self) -> None:
        super().setUp()
        ensure_email_templates()
        self._start()
        self.election.refresh_from_db()
        self.candidate = Candidate.objects.get(election=self.election, freeipa_username="alice")
        self.credentials = dict(
            VotingCredential.objects.filter(election=self.election).values_list("freeipa_username", "public_id")
        )
        self.enterContext(patch("core.views_utils.has_signed_coc", return_value=True))

    def _cast(self, username: str) -> Ballot:
        return submit_ballot(
            election=self.election,
            credential_public_id=self.credentials[username],
            ranking=[self.candidate.id],
        ).ballot

    def _get(self, username: str, route: str, *args: object):
        login_as_freeipa(self.client, username)
        with patch_freeipa_users(*self.users):
            response = self.client.get(reverse(route, args=args))
        self.assertEqual(response.status_code, 200)
        return response

    def _detail(self, username: str) -> dict[str, object]:
        return self._get(username, "api-election-detail-page", self.election.id).json()["election"]

    def _list_item(self, username: str) -> dict[str, object]:
        items = self._get(username, "api-elections").json()["items"]
        return next(item for item in items if item["id"] == self.election.id)

    def _submit(self, username: str, credential: str):
        login_as_freeipa(self.client, username)
        with patch_freeipa_users(*self.users):
            return self.client.post(
                reverse("api-election-vote-submit", args=[self.election.id]),
                data=json.dumps({"credential_public_id": credential, "ranking": [self.candidate.id]}),
                content_type="application/json",
            )


class VotedStateTests(_OpenElectionCase):
    def test_only_the_voter_is_told_that_they_voted(self) -> None:
        self._cast("voter1")

        self.assertIs(self._detail("voter1")["has_voted"], True)
        # Another voter, and the manager who sees everything else about the election.
        self.assertIs(self._detail("voter2")["has_voted"], False)
        self.assertIs(self._detail("admin")["has_voted"], False)

    def test_nothing_sent_to_the_voter_says_at_what_time_they_voted(self) -> None:
        # A time of day no other timestamp of the election can share by chance.
        cast_at = (timezone.now() + datetime.timedelta(hours=5)).replace(minute=47)
        with patch("django.utils.timezone.now", return_value=cast_at):
            ballot = self._cast("voter1")
        self.assertEqual(ballot.created_at, cast_at)
        # Not after a colon, where the digits are another time's minutes and seconds.
        clock = rf"(?<!:){cast_at:%H:%M}"

        for route, args in [
            ("elections", ()),
            ("api-elections", ()),
            ("election-detail", (self.election.id,)),
            ("api-election-detail-page", (self.election.id,)),
            ("election-vote", (self.election.id,)),
            ("api-election-vote", (self.election.id,)),
        ]:
            with self.subTest(route=route):
                self.assertNotRegex(self._get("voter1", route, *args).content.decode(), clock)
        with self.subTest(route="api-ballot-verify"), patch_freeipa_users(*self.users):
            response = self.client.post(
                reverse("api-ballot-verify"),
                data=json.dumps({"receipt": ballot.ballot_hash}),
                content_type="application/json",
            )
            self.assertIs(response.json()["found"], True)
            self.assertNotRegex(response.content.decode(), clock)

    def test_a_vote_changes_nothing_another_voter_is_sent(self) -> None:
        def seen() -> tuple[bytes, bytes]:
            return (
                self._get("voter2", "api-elections").content,
                self._get("voter2", "api-election-detail-page", self.election.id).content,
            )

        before = seen()
        # All the others: whichever row a query that forgot the voter landed on would show.
        for username in self.credentials.keys() - {"voter2"}:
            self._cast(username)

        self.assertEqual(seen(), before)

    def test_a_vote_changes_only_the_turnout_figures_a_manager_is_sent(self) -> None:
        def seen() -> tuple[dict[str, object], dict[str, object]]:
            return (
                self._get("admin", "api-elections").json(),
                self._get("admin", "api-election-detail-page", self.election.id).json(),
            )

        list_before, detail_before = seen()
        self._cast("voter1")
        list_after, detail_after = seen()

        self.assertEqual(list_after, list_before)
        for key in ("turnout_stats", "turnout_rows", "pending_voter_count"):
            figures = detail_before["election"].pop(key), detail_after["election"].pop(key)
            self.assertNotEqual(figures[0], figures[1])
            self.assertNotIn("voter1", json.dumps(figures[1]))
        self.assertEqual(detail_after, detail_before)

    def test_the_list_says_who_can_vote_and_who_has(self) -> None:
        self._cast("voter1")

        states = {
            username: (item["can_vote"], item["has_voted"])
            for username in ("voter1", "voter2", "admin")
            for item in [self._list_item(username)]
        }

        self.assertEqual(states, {"voter1": (True, True), "voter2": (True, False), "admin": (False, False)})

    def test_after_the_close_nothing_says_who_voted(self) -> None:
        self._cast("voter1")

        close_election(election=self.election)

        item = self._list_item("voter1")
        self.assertEqual((item["can_vote"], item["has_voted"]), (False, False))
        self.assertIs(self._detail("voter1")["has_voted"], False)

    def test_a_closed_election_is_silent_even_while_a_credential_still_names_its_voter(self) -> None:
        self._cast("voter1")
        Election.objects.filter(pk=self.election.pk).update(status=Election.Status.closed)

        self.assertFalse(self._list_item("voter1")["has_voted"])
        self.assertIs(self._detail("voter1")["has_voted"], False)

    def test_the_list_looks_the_state_up_once_however_many_elections_it_shows(self) -> None:
        def add_open_elections(count: int) -> None:
            for index in range(count):
                election = Election.objects.create(
                    name=f"Open {index}",
                    description="",
                    start_datetime=timezone.now() - datetime.timedelta(days=1),
                    end_datetime=timezone.now() + datetime.timedelta(days=1),
                    number_of_seats=1,
                    status=Election.Status.open,
                )
                VotingCredential.objects.create(
                    election=election, public_id=f"cred-{election.pk}", freeipa_username="voter1", weight=1
                )
                # Voted in every other one, so that a query for each voted row shows too.
                if index % 2 == 0:
                    Ballot.objects.create(
                        election=election,
                        credential_public_id=f"cred-{election.pk}",
                        ranking=[],
                        weight=1,
                        ballot_hash=f"{election.pk:064x}",
                        previous_chain_hash="0" * 64,
                        chain_hash=f"{election.pk:064x}",
                    )

        def queries() -> int:
            login_as_freeipa(self.client, "voter1")
            with patch_freeipa_users(*self.users), CaptureQueriesContext(connection) as captured:
                response = self.client.get(reverse("api-elections"))
            self.assertEqual(response.status_code, 200)
            return len(captured.captured_queries)

        add_open_elections(2)
        queries()  # The first request of a session does some one-off work.
        three = queries()
        add_open_elections(27)

        self.assertEqual(queries(), three)


class VoterPagesAreNotKeptTests(_OpenElectionCase):
    def test_no_browser_or_proxy_may_store_what_a_voter_is_shown(self) -> None:
        routes = [
            ("elections", ()),
            ("api-elections", ()),
            ("election-detail", (self.election.id,)),
            ("api-election-detail-page", (self.election.id,)),
            ("election-vote", (self.election.id,)),
            ("api-election-vote", (self.election.id,)),
            ("ballot-verify", ()),
        ]
        for route, args in routes:
            with self.subTest(route=route):
                self.assertIn("no-store", self._get("voter1", route, *args)["Cache-Control"])
        with self.subTest(route="api-ballot-verify"):
            with patch_freeipa_users(*self.users):
                response = self.client.post(
                    reverse("api-ballot-verify"),
                    data=json.dumps({"receipt": "0" * 64}),
                    content_type="application/json",
                )
            self.assertIn("no-store", response["Cache-Control"])

    @override_settings(SENTRY_DSN="https://public@example.ingest.sentry.io/1")
    def test_session_replay_does_not_record_the_pages_that_say_who_voted(self) -> None:
        for route, args in [("elections", ()), ("election-detail", (self.election.id,))]:
            with self.subTest(route=route):
                response = self._get("voter1", route, *args)
                self.assertContains(response, '<meta name="sentry-replay" content="">', html=True)


class WrongCredentialTests(_OpenElectionCase):
    def test_the_answer_names_the_election_and_where_the_voters_own_credential_went(self) -> None:
        Email.objects.update(status=POST_OFFICE_STATUS.sent)

        unknown = self._submit("voter1", "no-such-credential")
        someone_elses = self._submit("voter1", self.credentials["voter2"])

        self.assertEqual(unknown.status_code, 400)
        self.assertEqual(
            unknown.json()["error"],
            "This isn't your credential for this election. Each election has its own. "
            "Use the newest email about Progress election, sent to voter1@example.com.",
        )
        self.assertEqual((someone_elses.status_code, someone_elses.content), (400, unknown.content))

    def test_an_unknown_credential_costs_the_same_queries_as_someone_elses(self) -> None:
        def queries(credential: str) -> int:
            login_as_freeipa(self.client, "voter1")
            with patch_freeipa_users(*self.users), CaptureQueriesContext(connection) as captured:
                response = self.client.post(
                    reverse("api-election-vote-submit", args=[self.election.id]),
                    data=json.dumps({"credential_public_id": credential, "ranking": [self.candidate.id]}),
                    content_type="application/json",
                )
            self.assertEqual(response.status_code, 400)
            return len(captured.captured_queries)

        queries("no-such-credential")  # The first attempt creates the rate-limit counter.

        self.assertEqual(queries("no-such-credential"), queries(self.credentials["voter2"]))

    def test_a_credential_with_other_than_ascii_characters_is_just_a_wrong_one(self) -> None:
        response = self._submit("voter1", "crédential")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.content, self._submit("voter1", "no-such-credential").content)

    def test_the_address_is_left_out_when_none_is_known(self) -> None:
        Email.objects.all().delete()

        response = self._submit("voter1", "no-such-credential")

        self.assertEqual(
            response.json()["error"],
            "This isn't your credential for this election. Each election has its own. "
            "Use the newest email about Progress election.",
        )


class ReceiptTests(_OpenElectionCase):
    def test_the_page_is_told_where_the_receipt_went(self) -> None:
        with patch("core.views_elections.vote.has_vote_bearing_membership_in_force", return_value=True):
            response = self._submit("voter1", self.credentials["voter1"])

        self.assertEqual(response.json()["receipt_sent_to"], "voter1@example.com")

    def test_no_address_is_named_when_no_receipt_was_queued(self) -> None:
        with (
            patch("core.views_elections.vote.has_vote_bearing_membership_in_force", return_value=True),
            patch("core.views_elections.vote.emails.send_vote_receipt_email", return_value=False),
        ):
            response = self._submit("voter1", self.credentials["voter1"])

        self.assertIsNone(response.json()["receipt_sent_to"])

    def test_the_receipt_email_does_not_carry_the_ranking(self) -> None:
        Email.objects.all().delete()
        with patch("core.views_elections.vote.has_vote_bearing_membership_in_force", return_value=True):
            self.assertEqual(self._submit("voter1", self.credentials["voter1"]).status_code, 200)

        receipt = Email.objects.get()
        for part in (receipt.subject, receipt.message, receipt.html_message, json.dumps(receipt.context)):
            self.assertNotIn(self.candidate.freeipa_username, part)


class VotePageCandidateTests(_OpenElectionCase):
    def test_each_candidate_comes_with_their_statement_and_link(self) -> None:
        Candidate.objects.filter(pk=self.candidate.pk).update(
            description="I run a mirror.", url="https://example.org/me"
        )

        candidates = self._get("voter1", "api-election-vote", self.election.id).json()["candidates"]

        self.assertEqual(
            [(row["description"], row["url"]) for row in candidates],
            [("I run a mirror.", "https://example.org/me")],
        )


class OpenBallotCheckTests(_OpenElectionCase):
    def test_a_replaced_ballot_answers_exactly_like_a_current_one(self) -> None:
        replaced = self._cast("voter1")
        current = self._cast("voter1")

        anonymous = Client()
        answers = [
            anonymous.post(
                reverse("api-ballot-verify"),
                data=json.dumps({"receipt": ballot.ballot_hash}),
                content_type="application/json",
            )
            for ballot in (replaced, current)
        ]

        self.assertEqual(answers[0].status_code, answers[1].status_code)
        self.assertEqual(answers[0].content, answers[1].content)
