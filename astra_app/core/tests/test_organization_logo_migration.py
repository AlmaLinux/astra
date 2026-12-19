from importlib import import_module
from typing import override

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, override_settings

from core.tests.test_sponsorship_invoices import IN_MEMORY_STORAGES
from core.tests.utils_test_data import migrate_to_latest


@override_settings(STORAGES=IN_MEMORY_STORAGES)
class OrganizationLogoKeyMigrationTests(TransactionTestCase):
    migrate_from = [("core", "0127_ratelimitcounter")]
    migrate_to = [("core", "0128_organization_logo_keys")]

    @override
    def setUp(self) -> None:
        super().setUp()
        self.addCleanup(migrate_to_latest)
        executor = MigrationExecutor(connection)
        executor.migrate(self.migrate_from)

        organization_model = executor.loader.project_state(self.migrate_from).apps.get_model("core", "Organization")
        self.stored = organization_model.objects.create(name="Stored", representative="rep")
        self.stored.logo = f"organizations/logos/{self.stored.pk}.png"
        self.stored.save(update_fields=["logo"])
        default_storage.save(self.stored.logo.name, ContentFile(b"stored-logo"))
        # The row names a logo whose object is gone, e.g. deleted by hand in the bucket.
        self.missing = organization_model.objects.create(name="Missing", representative="rep2")
        self.missing.logo = f"organizations/logos/{self.missing.pk}.png"
        self.missing.save(update_fields=["logo"])
        self.without_logo = organization_model.objects.create(name="Plain", representative="rep3")

        executor = MigrationExecutor(connection)
        executor.migrate(self.migrate_to)
        self.apps = executor.loader.project_state(self.migrate_to).apps
        self.organization_model = self.apps.get_model("core", "Organization")

    def test_existing_logos_move_to_keys_not_derived_from_the_id(self) -> None:
        old_name = f"organizations/logos/{self.stored.pk}.png"
        stored = self.organization_model.objects.get(pk=self.stored.pk)

        self.assertNotEqual(stored.logo.name, old_name)
        self.assertTrue(stored.logo.name.startswith("organizations/logos/"))
        with default_storage.open(stored.logo.name, "rb") as moved:
            self.assertEqual(moved.read(), b"stored-logo")
        self.assertFalse(default_storage.exists(old_name))

    def test_rows_without_a_stored_object_are_left_alone(self) -> None:
        missing = self.organization_model.objects.get(pk=self.missing.pk)
        plain = self.organization_model.objects.get(pk=self.without_logo.pk)

        self.assertEqual(missing.logo.name, f"organizations/logos/{self.missing.pk}.png")
        self.assertFalse(plain.logo)

    def test_running_it_again_changes_nothing(self) -> None:
        before = dict(self.organization_model.objects.values_list("pk", "logo"))

        import_module("core.migrations.0128_organization_logo_keys").rename_logos(self.apps, None)

        self.assertEqual(dict(self.organization_model.objects.values_list("pk", "logo")), before)
        with default_storage.open(before[self.stored.pk], "rb") as moved:
            self.assertEqual(moved.read(), b"stored-logo")
