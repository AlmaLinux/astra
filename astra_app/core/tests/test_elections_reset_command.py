from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone

from core.models import Election


class ElectionsResetCommandTests(TestCase):
    @override_settings(ASTRA_E2E_MODE=False, ASTRA_E2E_FAKE_FREEIPA_ENABLED=False)
    def test_command_rejects_runs_outside_fake_freeipa_e2e_mode(self) -> None:
        with self.assertRaisesMessage(CommandError, "ASTRA_E2E_FAKE_FREEIPA_ENABLED"):
            call_command("elections_reset")

    @override_settings(ASTRA_E2E_MODE=True, ASTRA_E2E_FAKE_FREEIPA_ENABLED=True)
    def test_reset_removes_the_election_the_lifecycle_spec_renames(self) -> None:
        now = timezone.now()
        renamed, unrelated = (
            Election.objects.create(name=name, start_datetime=now, end_datetime=now)
            for name in ("Large electorate, revised", "Large electorate, revised by hand")
        )

        call_command("elections_reset", stdout=StringIO())

        self.assertEqual(
            set(Election.objects.active().filter(pk__in=[renamed.pk, unrelated.pk]).values_list("pk", flat=True)),
            {unrelated.pk},
        )
