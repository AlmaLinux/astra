
from django.core.exceptions import ValidationError
from django.test import TestCase

from core.membership_notes import last_votes
from core.models import MembershipRequest, Note
from core.tests.utils_test_data import ensure_membership_type


class MembershipNotesModelTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        ensure_membership_type("individual")

    def test_note_requires_content_or_action(self) -> None:
        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")

        note = Note(membership_request=req, username="reviewer", content=None, action=None)
        with self.assertRaises(ValidationError):
            note.full_clean()

    def test_note_allows_action_without_content(self) -> None:
        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")

        note = Note(
            membership_request=req,
            username="reviewer",
            content=None,
            action={"type": "vote", "value": "approve"},
        )
        note.full_clean()
        note.save()

        self.assertIsNotNone(note.pk)

    def test_last_votes_keeps_only_latest_per_user(self) -> None:
        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")

        Note.objects.create(
            membership_request=req,
            username="reviewer1",
            content=None,
            action={"type": "vote", "value": "approve"},
        )
        Note.objects.create(
            membership_request=req,
            username="reviewer2",
            content=None,
            action={"type": "vote", "value": "approve"},
        )
        Note.objects.create(
            membership_request=req,
            username="reviewer1",
            content=None,
            action={"type": "vote", "value": "disapprove"},
        )

        # Nothing but a named reviewer's approve or disapprove is a vote.
        for username, action in (
            ("reviewer3", None),
            ("reviewer3", {"type": "contacted"}),
            ("reviewer3", {"type": "vote", "value": 1}),
            ("reviewer3", {"type": "vote", "value": "abstain"}),
            ("", {"type": "vote", "value": "approve"}),
        ):
            Note.objects.create(membership_request=req, username=username, content="x", action=action)

        self.assertEqual(
            last_votes(Note.objects.filter(membership_request=req)),
            {"reviewer1": "disapprove", "reviewer2": "approve"},
        )
