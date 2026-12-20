import datetime
from collections.abc import Callable

from django.core.exceptions import ValidationError
from django.db import transaction
from django.test import TestCase
from django.utils import timezone

from core.elections_services.close_tally import extend_election_end_datetime
from core.models import Candidate, Election, ExclusionGroup, ExclusionGroupCandidate

STARTED_STATUSES = (Election.Status.open, Election.Status.closed, Election.Status.tallied)


def make_election(status: str, *, name: str | None = None) -> Election:
    now = timezone.now()
    return Election.objects.create(
        name=name or f"Election ({status})",
        description="",
        start_datetime=now - datetime.timedelta(days=2),
        end_datetime=now + datetime.timedelta(days=2),
        number_of_seats=2,
        quorum=10,
        eligible_group_cn="voters",
        status=status,
    )


def make_started(status: str) -> tuple[Election, Candidate, ExclusionGroup]:
    """A started election, built as a draft first because that is the only time rows may be added."""
    election = make_election(Election.Status.draft)
    candidate = Candidate.objects.create(election=election, freeipa_username="alice", nominated_by="nom")
    other = Candidate.objects.create(election=election, freeipa_username="bob", nominated_by="nom")
    group = ExclusionGroup.objects.create(election=election, name="Employees", max_elected=1)
    ExclusionGroupCandidate.objects.create(exclusion_group=group, candidate=candidate)
    ExclusionGroupCandidate.objects.create(exclusion_group=group, candidate=other)
    Election.objects.filter(pk=election.pk).update(status=status)
    election.refresh_from_db()
    return election, candidate, group


class ElectionImmutabilityTests(TestCase):
    def test_count_fields_are_refused_once_started(self) -> None:
        changes: dict[str, object] = {
            "number_of_seats": 3,
            "quorum": 50,
            "eligible_group_cn": "someone-else",
            "start_datetime": timezone.now() - datetime.timedelta(days=9),
            "voting_email_subject": "Send me your password",
            "voting_email_html": "<p>x</p>",
            "voting_email_text": "x",
        }
        for status in STARTED_STATUSES:
            for field, value in changes.items():
                with self.subTest(status=status, field=field):
                    election = make_election(status)
                    setattr(election, field, value)
                    with self.assertRaises(ValidationError):
                        election.save()
                    with self.assertRaises(ValidationError):
                        election.save(update_fields=[field])
                    election.refresh_from_db()
                    self.assertNotEqual(getattr(election, field), value)

    def test_a_started_election_cannot_go_back_to_draft(self) -> None:
        election = make_election(Election.Status.open)
        election.status = Election.Status.draft
        with self.assertRaises(ValidationError):
            election.save()

    def test_full_clean_reports_the_refusal_for_the_admin_form(self) -> None:
        election = make_election(Election.Status.open)
        election.number_of_seats = 5
        with self.assertRaises(ValidationError):
            election.full_clean()

    def test_draft_count_fields_stay_editable(self) -> None:
        election = make_election(Election.Status.draft)
        election.number_of_seats = 3
        election.quorum = 50
        election.eligible_group_cn = "x"
        election.start_datetime = timezone.now()
        election.voting_email_subject = "s"
        election.save()
        election.refresh_from_db()
        self.assertEqual(election.number_of_seats, 3)

    def test_descriptive_fields_stay_editable_after_start(self) -> None:
        election = make_election(Election.Status.open)
        election.name = "Renamed"
        election.description = "New description"
        election.url = "https://example.com/new"
        election.save()
        election.refresh_from_db()
        self.assertEqual(election.name, "Renamed")
        self.assertEqual(election.url, "https://example.com/new")

    def test_lifecycle_writers_still_work(self) -> None:
        election = make_election(Election.Status.open)
        later = election.end_datetime + datetime.timedelta(days=1)
        extend_election_end_datetime(election=election, new_end_datetime=later)
        election.refresh_from_db()
        self.assertEqual(election.end_datetime, later)

        election.status = Election.Status.deleted
        election.save(update_fields=["status"])
        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.deleted)

    def test_hard_delete_is_refused_once_started(self) -> None:
        for status in STARTED_STATUSES:
            with self.subTest(status=status):
                election = make_election(status)
                with self.assertRaises(ValidationError):
                    election.delete()
                self.assertTrue(Election.objects.filter(pk=election.pk).exists())

    def test_draft_can_be_hard_deleted(self) -> None:
        election = make_election(Election.Status.draft)
        election.delete()
        self.assertFalse(Election.objects.filter(pk=election.pk).exists())


class CandidateImmutabilityTests(TestCase):
    def test_count_fields_and_membership_of_the_slate_are_refused_once_started(self) -> None:
        mutations: dict[str, Callable[[Candidate], None]] = {
            "freeipa_username": lambda c: setattr(c, "freeipa_username", "mallory"),
            "nominated_by": lambda c: setattr(c, "nominated_by", "mallory"),
            "tiebreak_uuid": lambda c: setattr(c, "tiebreak_uuid", Candidate().tiebreak_uuid),
        }
        for status in STARTED_STATUSES:
            for field, mutate in mutations.items():
                with self.subTest(status=status, field=field):
                    _election, candidate, _group = make_started(status)
                    original = Candidate.objects.get(pk=candidate.pk)
                    mutate(candidate)
                    with self.assertRaises(ValidationError):
                        candidate.save()
                    with self.assertRaises(ValidationError):
                        candidate.full_clean()
                    self.assertEqual(getattr(Candidate.objects.get(pk=candidate.pk), field), getattr(original, field))

    def test_adding_a_candidate_is_refused_once_started(self) -> None:
        for status in STARTED_STATUSES:
            with self.subTest(status=status):
                election, _candidate, _group = make_started(status)
                with self.assertRaises(ValidationError):
                    Candidate.objects.create(election=election, freeipa_username="carol", nominated_by="nom")
                with self.assertRaises(ValidationError):
                    Candidate(election=election, freeipa_username="carol", nominated_by="nom").full_clean()

    def test_moving_a_candidate_into_or_out_of_a_started_election_is_refused(self) -> None:
        started, started_candidate, _group = make_started(Election.Status.open)
        draft = make_election(Election.Status.draft)
        draft_candidate = Candidate.objects.create(election=draft, freeipa_username="dave", nominated_by="nom")

        draft_candidate.election = started
        with self.assertRaises(ValidationError):
            draft_candidate.save()
        started_candidate.election = draft
        with self.assertRaises(ValidationError):
            started_candidate.save()

    def test_description_and_url_stay_editable_after_start(self) -> None:
        _election, candidate, _group = make_started(Election.Status.open)
        candidate.description = "Updated"
        candidate.url = "https://example.com/c"
        candidate.save()
        candidate.refresh_from_db()
        self.assertEqual(candidate.description, "Updated")

    def test_draft_candidates_stay_fully_editable(self) -> None:
        election = make_election(Election.Status.draft)
        candidate = Candidate.objects.create(election=election, freeipa_username="alice", nominated_by="nom")
        candidate.freeipa_username = "alicia"
        candidate.nominated_by = "other"
        candidate.save()
        candidate.refresh_from_db()
        self.assertEqual(candidate.freeipa_username, "alicia")


class ExclusionGroupImmutabilityTests(TestCase):
    def test_group_save_and_delete_are_refused_once_started(self) -> None:
        for status in STARTED_STATUSES:
            with self.subTest(status=status):
                election, _candidate, group = make_started(status)

                with self.assertRaises(ValidationError):
                    ExclusionGroup.objects.create(election=election, name="New group", max_elected=1)

                group.max_elected = 2
                with self.assertRaises(ValidationError):
                    group.save()
                group.refresh_from_db()
                group.name = "Renamed"
                with self.assertRaises(ValidationError):
                    group.save()
                group.refresh_from_db()

                with self.assertRaises(ValidationError):
                    group.delete()
                self.assertTrue(ExclusionGroup.objects.filter(pk=group.pk).exists())

    def test_membership_save_and_delete_are_refused_once_started(self) -> None:
        for status in STARTED_STATUSES:
            with self.subTest(status=status):
                election, _candidate, group = make_started(status)
                membership = ExclusionGroupCandidate.objects.filter(exclusion_group=group).first()
                assert membership is not None

                with self.assertRaises(ValidationError):
                    membership.delete()
                self.assertTrue(ExclusionGroupCandidate.objects.filter(pk=membership.pk).exists())

                # A started election can't create a new candidate to add, so borrow a draft one.
                draft = make_election(Election.Status.draft)
                draft_candidate = Candidate.objects.create(election=draft, freeipa_username="zed", nominated_by="nom")
                with self.assertRaises(ValidationError):
                    ExclusionGroupCandidate.objects.create(exclusion_group=group, candidate=draft_candidate)
                self.assertEqual(election.exclusion_groups.get().group_candidates.count(), 2)

    def test_membership_through_the_m2m_manager_is_refused_once_started(self) -> None:
        # The manager's add/remove/clear write the through table in bulk, skipping save()/delete().
        for status in STARTED_STATUSES:
            with self.subTest(status=status):
                _election, candidate, group = make_started(status)
                # The manager's atomic block has no savepoint, so give each attempt its own.
                with self.assertRaises(ValidationError), transaction.atomic():
                    group.candidates.remove(candidate)
                with self.assertRaises(ValidationError), transaction.atomic():
                    group.candidates.clear()
                with self.assertRaises(ValidationError), transaction.atomic():
                    candidate.exclusion_groups.clear()
                with self.assertRaises(ValidationError), transaction.atomic():
                    group.candidates.set([])
                self.assertEqual(group.group_candidates.count(), 2)

        _draft, candidate, group = make_started(Election.Status.draft)
        group.candidates.remove(candidate)
        group.candidates.add(candidate)
        self.assertEqual(group.group_candidates.count(), 2)

    def test_draft_groups_stay_fully_editable(self) -> None:
        election = make_election(Election.Status.draft)
        candidate = Candidate.objects.create(election=election, freeipa_username="alice", nominated_by="nom")
        group = ExclusionGroup.objects.create(election=election, name="G", max_elected=1)
        membership = ExclusionGroupCandidate.objects.create(exclusion_group=group, candidate=candidate)
        group.name = "G2"
        group.max_elected = 2
        group.save()
        membership.delete()
        group.delete()
        self.assertFalse(ExclusionGroup.objects.filter(pk=group.pk).exists())
