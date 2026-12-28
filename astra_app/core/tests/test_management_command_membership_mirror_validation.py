from __future__ import annotations

import datetime
from typing import override
from unittest.mock import patch

from django.core.management import CommandError, call_command
from django.test import TestCase
from django.utils import timezone

from core.mirror_membership_validation import ValidationOutcome
from core.models import MembershipRequest, MembershipType, MirrorMembershipValidation
from core.tests.utils_test_data import ensure_core_categories, ensure_email_templates, ensure_membership_type


class MembershipMirrorValidationCommandTests(TestCase):
    @override
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        ensure_email_templates()

        ensure_membership_type("mirror")

    def _mirror_responses(self) -> list[dict[str, str]]:
        return [
            {"Domain": "https://mirror.example.org"},
            {"Pull request": "https://github.com/AlmaLinux/mirrors/pull/123"},
            {"Additional information": "Primary EU mirror"},
        ]

    def _create_mirror_request(
        self,
        *,
        username: str,
        status: str = MembershipRequest.Status.pending,
    ) -> MembershipRequest:
        membership_type = MembershipType.objects.get(code="mirror")
        return MembershipRequest.objects.create(
            requested_username=username,
            membership_type=membership_type,
            status=status,
            responses=self._mirror_responses(),
        )

    def _fake_validation_outcome(self) -> ValidationOutcome:
        return ValidationOutcome(
            overall_status=MirrorMembershipValidation.Status.completed,
            result={
                "domain": {"status": "not_checked", "detail": "test"},
                "timestamp": {"status": "not_checked", "detail": "test"},
                "almalinux_mirror_network": {"status": "not_checked", "detail": "test"},
                "github": {"status": "not_checked", "detail": "test"},
            },
            should_retry=False,
        )

    def test_a_run_stops_claiming_rows_once_its_time_budget_is_spent(self) -> None:
        for username in ("alice", "bobby"):
            MirrorMembershipValidation.objects.create(
                membership_request=self._create_mirror_request(username=username),
                status=MirrorMembershipValidation.Status.pending,
                answer_fingerprint=username,
                next_run_at=timezone.now() - datetime.timedelta(hours=1),
            )

        with (
            patch("core.management.commands.membership_mirror_validation.RUN_BUDGET_SECONDS", 0),
            patch(
                "core.management.commands.membership_mirror_validation.run_validation",
                autospec=True,
                return_value=self._fake_validation_outcome(),
            ) as run_validation,
        ):
            call_command("membership_mirror_validation")

        # One row always gets done, so a budget of zero still makes progress.
        self.assertEqual(run_validation.call_count, 1)
        self.assertEqual(MirrorMembershipValidation.objects.filter(status="pending").count(), 1)

    def test_refused_invocations_validate_nothing(self) -> None:
        ensure_membership_type("individual")
        other = MembershipRequest.objects.create(requested_username="carol", membership_type_id="individual")

        for options, error in (
            ({"dry_run": True, "fix": True}, "--fix cannot be used with --dry-run"),
            ({"request_id": other.pk + 1000}, "does not exist"),
            ({"request_id": other.pk}, "is not a mirror membership request"),
        ):
            with self.subTest(options=options), self.assertRaisesMessage(CommandError, error):
                call_command("membership_mirror_validation", **options)

        self.assertFalse(MirrorMembershipValidation.objects.exists())

    def test_a_closed_request_loses_its_row_only_outside_a_dry_run(self) -> None:
        closed = self._create_mirror_request(username="alice", status=MembershipRequest.Status.rejected)
        MirrorMembershipValidation.objects.create(
            membership_request=closed,
            status=MirrorMembershipValidation.Status.pending,
            answer_fingerprint="x",
            next_run_at=timezone.now() - datetime.timedelta(hours=1),
        )
        missing = self._create_mirror_request(username="bob")

        with patch(
            "core.management.commands.membership_mirror_validation.run_validation", autospec=True
        ) as run_validation:
            with self.assertLogs("core.management.commands.membership_mirror_validation", level="INFO") as logs:
                call_command("membership_mirror_validation", "--dry-run")
                call_command("membership_mirror_validation", "--dry-run", request_id=closed.pk)

            self.assertEqual(MirrorMembershipValidation.objects.count(), 1)
            output = "\n".join(logs.output)
            self.assertIn(f"would delete closed-request validation for request {closed.pk}", output)
            self.assertIn(f"would delete closed-request validation for request ID {closed.pk}", output)
            self.assertIn(f"missing mirror validation row for request {missing.pk}", output)

            call_command("membership_mirror_validation", request_id=closed.pk)
            self.assertFalse(MirrorMembershipValidation.objects.exists())

            # Nothing left to delete is not an error, dry run or not.
            call_command("membership_mirror_validation", request_id=closed.pk)
            call_command("membership_mirror_validation", "--dry-run", request_id=closed.pk)

        run_validation.assert_not_called()

    def test_a_row_left_behind_by_a_killed_run_is_taken_over_once_its_claim_lapses(self) -> None:
        validation = MirrorMembershipValidation.objects.create(
            membership_request=self._create_mirror_request(username="alice"),
            status=MirrorMembershipValidation.Status.pending,
            answer_fingerprint="x",
            next_run_at=timezone.now(),
        )

        with patch(
            "core.management.commands.membership_mirror_validation.run_validation",
            autospec=True,
            side_effect=[KeyboardInterrupt, self._fake_validation_outcome()],
        ) as run_validation:
            with self.assertRaises(KeyboardInterrupt):
                call_command("membership_mirror_validation")

            # Another run may still be working on the row while the claim lasts.
            call_command("membership_mirror_validation", "--force")
            self.assertEqual(run_validation.call_count, 1)

            MirrorMembershipValidation.objects.update(claim_expires_at=timezone.now())
            call_command("membership_mirror_validation")
            call_command("membership_mirror_validation")

        self.assertEqual(run_validation.call_count, 2)
        validation.refresh_from_db()
        self.assertEqual(
            (validation.status, validation.attempt_count), (MirrorMembershipValidation.Status.completed, 1)
        )
        self.assertEqual(validation.membership_request.notes.count(), 1)

    def test_dry_run_reports_open_mirror_requests_missing_validation_row(self) -> None:
        membership_request = self._create_mirror_request(username="alice")
        self.assertFalse(MirrorMembershipValidation.objects.filter(membership_request=membership_request).exists())

        with self.assertLogs("core.management.commands.membership_mirror_validation", level="INFO") as logs:
            call_command("membership_mirror_validation", "--dry-run")

        self.assertIn(
            f"dry-run: missing mirror validation row for request {membership_request.pk}",
            "\n".join(logs.output),
        )

    def test_fix_creates_validation_row_for_missing_open_request(self) -> None:
        membership_request = self._create_mirror_request(username="bob")
        self.assertFalse(MirrorMembershipValidation.objects.filter(membership_request=membership_request).exists())

        with (
            self.assertLogs("core.management.commands.membership_mirror_validation", level="INFO") as captured,
            patch(
                "core.management.commands.membership_mirror_validation.run_validation",
                autospec=True,
                return_value=self._fake_validation_outcome(),
            ),
        ):
            call_command("membership_mirror_validation", "--fix")

        self.assertTrue(MirrorMembershipValidation.objects.filter(membership_request=membership_request).exists())
        self.assertTrue(
            any(
                f"ensured mirror validation row exists for request {membership_request.pk}" in record.getMessage()
                for record in captured.records
            ),
            "expected --fix to emit an INFO log about the ensured validation row",
        )

    def test_fix_does_not_modify_existing_validation_rows(self) -> None:
        membership_request = self._create_mirror_request(username="carol")
        validation = MirrorMembershipValidation.objects.create(
            membership_request=membership_request,
            status=MirrorMembershipValidation.Status.completed,
            answer_fingerprint="existing",
            next_run_at=timezone.now() + datetime.timedelta(days=1),
        )

        with self.assertLogs("core.management.commands.membership_mirror_validation", level="INFO") as logs:
            call_command("membership_mirror_validation", "--fix")

        validation.refresh_from_db()
        self.assertEqual(validation.status, MirrorMembershipValidation.Status.completed)
        self.assertEqual(validation.answer_fingerprint, "existing")
        self.assertTrue(
            any("mirror_validation.none_due" in line or "processed" in line for line in logs.output),
            f"Expected fix mode to log its work, got: {logs.output}",
        )

    def test_closed_requests_are_ignored_by_detection_and_fix(self) -> None:
        closed_request = self._create_mirror_request(
            username="dave",
            status=MembershipRequest.Status.approved,
        )
        self.assertFalse(MirrorMembershipValidation.objects.filter(membership_request=closed_request).exists())

        with self.assertLogs("core.management.commands.membership_mirror_validation", level="INFO") as logs:
            call_command("membership_mirror_validation", "--dry-run")
        self.assertTrue(
            any("dry-run: no mirror validation rows are due." in line for line in logs.output),
            f"Expected a dry-run summary log, got: {logs.output}",
        )

        with patch(
            "core.management.commands.membership_mirror_validation.run_validation",
            autospec=True,
            return_value=self._fake_validation_outcome(),
        ):
            call_command("membership_mirror_validation", "--fix")

        self.assertFalse(MirrorMembershipValidation.objects.filter(membership_request=closed_request).exists())

    def test_unexpected_exception_in_one_row_does_not_stall_the_queue(self) -> None:
        poisoned = self._create_mirror_request(username="poisoned")
        healthy = self._create_mirror_request(username="healthy")
        now = timezone.now()
        poisoned_row = MirrorMembershipValidation.objects.create(
            membership_request=poisoned,
            status=MirrorMembershipValidation.Status.pending,
            answer_fingerprint="a",
            next_run_at=now - datetime.timedelta(hours=2),
        )
        healthy_row = MirrorMembershipValidation.objects.create(
            membership_request=healthy,
            status=MirrorMembershipValidation.Status.pending,
            answer_fingerprint="b",
            next_run_at=now - datetime.timedelta(hours=1),
        )

        def run(*, membership_request: MembershipRequest) -> ValidationOutcome:
            if membership_request.pk == poisoned.pk:
                raise ValueError("boom")
            return self._fake_validation_outcome()

        with patch("core.management.commands.membership_mirror_validation.run_validation", side_effect=run):
            call_command("membership_mirror_validation")

        poisoned_row.refresh_from_db()
        healthy_row.refresh_from_db()
        self.assertEqual(poisoned_row.status, MirrorMembershipValidation.Status.failed_retryable)
        self.assertEqual(poisoned_row.attempt_count, 1)
        self.assertEqual(healthy_row.status, MirrorMembershipValidation.Status.completed)

        for _ in range(2):
            MirrorMembershipValidation.objects.filter(pk=poisoned_row.pk).update(
                next_run_at=now - datetime.timedelta(hours=1),
            )
            with patch("core.management.commands.membership_mirror_validation.run_validation", side_effect=run):
                call_command("membership_mirror_validation")

        poisoned_row.refresh_from_db()
        self.assertEqual(poisoned_row.status, MirrorMembershipValidation.Status.failed_terminal)
        self.assertEqual(poisoned_row.attempt_count, 3)
