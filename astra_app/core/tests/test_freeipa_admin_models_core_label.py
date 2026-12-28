from django.core.management import call_command
from django.test import TestCase


class NoMissingMigrationsTests(TestCase):
    def test_no_app_has_pending_model_changes(self) -> None:
        # Raises SystemExit(1) when any app, `auth` included, would get a new migration.
        call_command("makemigrations", check=True, dry_run=True, verbosity=0)
