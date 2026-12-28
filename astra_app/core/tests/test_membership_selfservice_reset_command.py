from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings


class MembershipSelfServiceResetCommandTests(TestCase):
    @override_settings(ASTRA_E2E_MODE=False, ASTRA_E2E_FAKE_FREEIPA_ENABLED=False)
    def test_command_rejects_runs_outside_fake_freeipa_e2e_mode(self) -> None:
        with self.assertRaisesMessage(CommandError, "ASTRA_E2E_FAKE_FREEIPA_ENABLED"):
            call_command("membership_selfservice_reset")
