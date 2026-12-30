from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from core.management.commands.organizations_reset import NO_ORG_USERNAME, Command
from core.models import Organization


class OrganizationsResetCommandTests(TestCase):
    @override_settings(ASTRA_E2E_MODE=False, ASTRA_E2E_FAKE_FREEIPA_ENABLED=False)
    def test_command_rejects_runs_outside_fake_freeipa_e2e_mode(self) -> None:
        with self.assertRaisesMessage(CommandError, "ASTRA_E2E_FAKE_FREEIPA_ENABLED"):
            call_command("organizations_reset")

    def test_reset_removes_an_organization_left_by_the_user_who_must_have_none(self) -> None:
        # A browser test creates one as this user; failing halfway must not break later runs.
        Organization.objects.create(name="Left behind", representative=NO_ORG_USERNAME)

        Command()._clear_existing_slice()

        self.assertFalse(Organization.objects.filter(representative=NO_ORG_USERNAME).exists())
