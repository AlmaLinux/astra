from unittest.mock import MagicMock, patch

from django.conf import settings
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase

from core.maintenance_shell import build_maintenance_shell_namespace
from core.models import MembershipRequest, MembershipType
from core.tests.utils_test_data import ensure_membership_type


class MaintenanceShellNamespaceTests(TestCase):
    def _membership_type(self) -> MembershipType:
        membership_type = ensure_membership_type("individual")
        return membership_type

    def test_preview_helper_uses_existing_repair_service(self) -> None:
        membership_type = self._membership_type()
        membership_request = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type=membership_type,
            status=MembershipRequest.Status.rejected,
            responses=[
                {"Contributions": "Old"},
                {"Rejection reason": "No."},
            ],
        )

        namespace = build_maintenance_shell_namespace()
        result = namespace["preview_reset_rejected_request"](membership_request.pk)

        self.assertEqual(result.request_id, membership_request.pk)
        self.assertTrue(result.dry_run)
        self.assertTrue(result.trimmed_rejection_reason)
        membership_request.refresh_from_db()
        self.assertEqual(membership_request.status, MembershipRequest.Status.rejected)

        namespace["apply_reset_rejected_request"](membership_request.pk, actor_username="deploy", note_content="Reopen")

        membership_request.refresh_from_db()
        self.assertEqual(membership_request.status, MembershipRequest.Status.pending)
        self.assertTrue(membership_request.notes.filter(username="deploy", content="Reopen").exists())

    def test_inspect_cache_reports_live_process_keys_and_previews(self) -> None:
        cache.set("freeipa_user_alice", {"mail": "alice@example.com"}, timeout=60)

        namespace = build_maintenance_shell_namespace()
        payload = namespace["inspect_cache"](prefix="freeipa_", key="freeipa_user_alice")

        self.assertTrue(payload["supports_key_listing"])
        self.assertIn("freeipa_user_alice", payload["keys"])
        self.assertEqual(payload["key"], "freeipa_user_alice")
        self.assertIn("alice@example.com", payload["value_preview"])

    def test_clear_cache_clears_existing_entries(self) -> None:
        cache.set("freeipa_user_alice", "present", timeout=60)

        namespace = build_maintenance_shell_namespace()
        result = namespace["clear_cache"]()

        self.assertTrue(result["cleared"])
        self.assertIsNone(cache.get("freeipa_user_alice"))

    def test_send_test_email_queues_email_via_ssot_helper(self) -> None:
        queued_email = MagicMock()
        queued_email.id = 17

        namespace = build_maintenance_shell_namespace()
        with patch("core.maintenance_shell.queue_composed_email", return_value=queued_email) as queue_mock:
            result = namespace["send_test_email"]("alice@example.com")

        queue_mock.assert_called_once()
        kwargs = queue_mock.call_args.kwargs
        self.assertEqual(kwargs["recipients"], ["alice@example.com"])
        self.assertEqual(kwargs["sender"], settings.DEFAULT_FROM_EMAIL)
        self.assertIn("Astra test email", kwargs["subject_source"])
        self.assertFalse(result["delivered"])
        self.assertEqual(result["email_id"], 17)

    def test_send_test_email_can_trigger_send_queued_mail(self) -> None:
        queued_email = MagicMock()
        queued_email.id = 18

        namespace = build_maintenance_shell_namespace()
        with (
            patch("core.maintenance_shell.queue_composed_email", return_value=queued_email),
            patch("core.maintenance_shell.call_command") as call_command_mock,
        ):
            result = namespace["send_test_email"]("alice@example.com", deliver_queued=True)

        call_command_mock.assert_called_once_with("send_queued_mail")
        self.assertTrue(result["delivered"])


class MaintenanceShellCommandTests(TestCase):
    def test_command_opens_interactive_console_with_preloaded_namespace(self) -> None:
        with patch("core.management.commands.maintenance_shell.code.interact") as interact_mock:
            call_command("maintenance_shell")

        interact_mock.assert_called_once()
        _args, kwargs = interact_mock.call_args
        self.assertIn("local", kwargs)
        self.assertIn("banner", kwargs)
        self.assertIn("preview_reset_rejected_request", kwargs["local"])
        self.assertIn("membership_request_repair", kwargs["banner"])

    def test_command_logs_the_operating_system_user_at_start(self) -> None:
        # The helpers take a self-declared actor, so the OS user is the only audit trail of who opened the shell.
        with (
            patch("core.management.commands.maintenance_shell.code.interact"),
            patch("core.management.commands.maintenance_shell.getpass.getuser", return_value="deploy"),
            self.assertLogs("core.management.commands.maintenance_shell", level="INFO") as logs,
        ):
            call_command("maintenance_shell")

        self.assertIn("os_user=deploy", "\n".join(logs.output))