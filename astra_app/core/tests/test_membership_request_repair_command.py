import io
import json
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.utils import timezone

from core.membership_request_repairs import reset_rejected_membership_request_to_pending
from core.models import MembershipRequest, MembershipType, Note
from core.tests.utils_test_data import ensure_membership_type


class ResetRejectedMembershipRequestTests(TestCase):
    def _membership_type(self) -> MembershipType:
        membership_type = ensure_membership_type("individual")
        return membership_type

    def test_apply_clears_decision_fields_and_trims_trailing_rejection_reason(self) -> None:
        membership_type = self._membership_type()
        membership_request = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type=membership_type,
            status=MembershipRequest.Status.rejected,
            decided_at=timezone.now(),
            decided_by_username="reviewer",
            responses=[
                {"Contributions": "Old"},
                {"Rejection reason": "No."},
            ],
        )

        result = reset_rejected_membership_request_to_pending(
            membership_request=membership_request,
            actor_username="alex",
            note_content="Resetting due to email bug",
            apply_changes=True,
        )

        membership_request.refresh_from_db()
        self.assertEqual(membership_request.status, MembershipRequest.Status.pending)
        self.assertIsNone(membership_request.on_hold_at)
        self.assertIsNone(membership_request.decided_at)
        self.assertEqual(membership_request.decided_by_username, "")
        self.assertEqual(membership_request.responses, [{"Contributions": "Old"}])
        self.assertTrue(result.trimmed_rejection_reason)
        self.assertFalse(result.dry_run)

        note = Note.objects.get(membership_request=membership_request, username="alex")
        self.assertEqual(note.content, "Resetting due to email bug")

    def test_apply_preserves_non_trailing_rejection_reason_rows(self) -> None:
        membership_type = self._membership_type()
        responses = [
            {"Rejection reason": "Earlier"},
            {"Contributions": "Old"},
        ]
        membership_request = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type=membership_type,
            status=MembershipRequest.Status.rejected,
            decided_at=timezone.now(),
            decided_by_username="reviewer",
            responses=responses,
        )

        result = reset_rejected_membership_request_to_pending(
            membership_request=membership_request,
            actor_username="alex",
            note_content="Resetting due to email bug",
            apply_changes=True,
        )

        membership_request.refresh_from_db()
        self.assertEqual(membership_request.responses, responses)
        self.assertFalse(result.trimmed_rejection_reason)

    def test_apply_rejects_non_rejected_requests(self) -> None:
        membership_type = self._membership_type()
        membership_request = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type=membership_type,
            status=MembershipRequest.Status.pending,
            responses=[{"Contributions": "Old"}],
        )

        with self.assertRaisesMessage(
            ValidationError,
            "Only rejected requests can be reset to pending",
        ):
            reset_rejected_membership_request_to_pending(
                membership_request=membership_request,
                actor_username="alex",
                note_content="Resetting due to email bug",
                apply_changes=True,
            )

    def test_a_request_is_not_reset_beside_another_open_one_in_its_category(self) -> None:
        individual = self._membership_type()
        # Not covered by the database constraint, which is per type.
        associate = MembershipType.objects.create(
            code="associate", name="Associate", category=individual.category, enabled=True, group_cn="associate"
        )
        rejected = MembershipRequest.objects.create(
            requested_username="alice", membership_type=individual, status=MembershipRequest.Status.rejected
        )
        for open_type in (individual, associate):
            newer = MembershipRequest.objects.create(
                requested_username="alice", membership_type=open_type, status=MembershipRequest.Status.on_hold
            )
            for apply_changes in (False, True):
                with (
                    self.subTest(open_type=open_type.code, apply_changes=apply_changes),
                    self.assertRaisesMessage(ValidationError, "an open request already exists in this category"),
                ):
                    reset_rejected_membership_request_to_pending(
                        membership_request=rejected,
                        actor_username="alex",
                        note_content="Resetting due to email bug",
                        apply_changes=apply_changes,
                    )
                rejected.refresh_from_db()
                self.assertEqual(rejected.status, MembershipRequest.Status.rejected)
            newer.delete()


class MembershipRequestRepairCommandTests(TestCase):
    def _membership_type(self) -> MembershipType:
        membership_type = ensure_membership_type("individual")
        return membership_type

    def test_apply_requires_actor_and_reason(self) -> None:
        with self.assertRaisesMessage(
            CommandError,
            "--apply requires both --actor and --reason.",
        ):
            call_command(
                "membership_request_repair",
                "--request-id",
                "1",
                "--reset-to-pending",
                "--apply",
            )

    def test_refused_invocations_change_nothing(self) -> None:
        membership_request = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type=self._membership_type(),
            status=MembershipRequest.Status.pending,
        )
        request_id = str(membership_request.pk)
        for args, error in (
            ((request_id,), "Choose one repair action."),
            ((request_id, "--reset-to-pending", "--dry-run", "--apply"), "Choose only one of --dry-run or --apply."),
            ((str(membership_request.pk + 1000), "--reset-to-pending"), "does not exist"),
            # The preview refuses what the repair itself would.
            ((request_id, "--reset-to-pending", "--dry-run"), "Only rejected requests can be reset to pending"),
        ):
            with self.subTest(args=args), self.assertRaisesMessage(CommandError, error):
                call_command("membership_request_repair", "--request-id", *args, stdout=io.StringIO())

        # The command checks these too, but the repair must never go unattributed from any caller.
        MembershipRequest.objects.filter(pk=membership_request.pk).update(status=MembershipRequest.Status.rejected)
        for actor, reason in (("", "why"), ("alex", "  ")):
            with self.subTest(actor=actor), self.assertRaisesMessage(ValidationError, "requires both actor"):
                reset_rejected_membership_request_to_pending(
                    membership_request=membership_request,
                    actor_username=actor,
                    note_content=reason,
                    apply_changes=True,
                )

        membership_request.refresh_from_db()
        self.assertEqual(membership_request.status, MembershipRequest.Status.rejected)
        self.assertFalse(Note.objects.exists())

    def test_only_a_trailing_rejection_reason_is_trimmed_from_odd_stored_answers(self) -> None:
        for responses in ([], ["free text"], {"legacy": "shape"}):
            with self.subTest(responses=responses):
                MembershipRequest.objects.all().delete()
                membership_request = MembershipRequest.objects.create(
                    requested_username="alice",
                    membership_type=self._membership_type(),
                    status=MembershipRequest.Status.rejected,
                    responses=responses,
                )

                result = reset_rejected_membership_request_to_pending(
                    membership_request=membership_request,
                    actor_username="alex",
                    note_content="why",
                    apply_changes=True,
                )

                self.assertFalse(result.trimmed_rejection_reason)
                membership_request.refresh_from_db()
                self.assertEqual(membership_request.responses, responses if isinstance(responses, list) else [])

    def test_multi_message_validation_error_becomes_command_error(self) -> None:
        membership_request = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type=self._membership_type(),
            status=MembershipRequest.Status.rejected,
        )

        with (
            patch(
                "core.management.commands.membership_request_repair.reset_rejected_membership_request_to_pending",
                side_effect=ValidationError(["first problem", "second problem"]),
            ),
            self.assertRaisesMessage(CommandError, "first problem; second problem"),
        ):
            call_command(
                "membership_request_repair",
                "--request-id",
                str(membership_request.pk),
                "--reset-to-pending",
            )

    def test_dry_run_reports_without_mutating(self) -> None:
        membership_type = self._membership_type()
        membership_request = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type=membership_type,
            status=MembershipRequest.Status.rejected,
            decided_at=timezone.now(),
            decided_by_username="reviewer",
            responses=[
                {"Contributions": "Old"},
                {"Rejection reason": "No."},
            ],
        )

        stdout = io.StringIO()
        call_command(
            "membership_request_repair",
            "--request-id",
            str(membership_request.pk),
            "--reset-to-pending",
            "--dry-run",
            stdout=stdout,
        )

        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload["request_id"], membership_request.pk)
        self.assertEqual(payload["from_status"], MembershipRequest.Status.rejected)
        self.assertEqual(payload["to_status"], MembershipRequest.Status.pending)
        self.assertTrue(payload["dry_run"])
        self.assertTrue(payload["trimmed_rejection_reason"])

        membership_request.refresh_from_db()
        self.assertEqual(membership_request.status, MembershipRequest.Status.rejected)
        self.assertEqual(len(membership_request.responses), 2)
        self.assertFalse(Note.objects.filter(membership_request=membership_request).exists())

    def test_apply_resets_request_and_records_note(self) -> None:
        membership_type = self._membership_type()
        membership_request = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type=membership_type,
            status=MembershipRequest.Status.rejected,
            decided_at=timezone.now(),
            decided_by_username="reviewer",
            responses=[
                {"Contributions": "Old"},
                {"Rejection reason": "No."},
            ],
        )

        stdout = io.StringIO()
        call_command(
            "membership_request_repair",
            "--request-id",
            str(membership_request.pk),
            "--reset-to-pending",
            "--apply",
            "--actor",
            "alex",
            "--reason",
            "Resetting due to email bug",
            stdout=stdout,
        )

        payload = json.loads(stdout.getvalue())
        self.assertFalse(payload["dry_run"])
        self.assertTrue(payload["note_created"])

        membership_request.refresh_from_db()
        self.assertEqual(membership_request.status, MembershipRequest.Status.pending)
        self.assertEqual(membership_request.responses, [{"Contributions": "Old"}])
        self.assertTrue(
            Note.objects.filter(
                membership_request=membership_request,
                username="alex",
                content="Resetting due to email bug",
            ).exists()
        )