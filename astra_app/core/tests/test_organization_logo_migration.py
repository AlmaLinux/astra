from importlib import import_module

from django.apps import apps
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.test import TestCase, override_settings

from core.models import Organization
from core.tests.test_sponsorship_invoices import IN_MEMORY_STORAGES

# Run in a normal TestCase: a TransactionTestCase migration test would flush the seeded rows
# and break later --keepdb runs.
rename_logos = import_module("core.migrations.0128_organization_logo_keys").rename_logos


@override_settings(STORAGES=IN_MEMORY_STORAGES)
class OrganizationLogoKeyMigrationTests(TestCase):
    def _organization_with_logo(self, name: str, representative: str, *, stored: bool) -> Organization:
        organization = Organization.objects.create(name=name, representative=representative)
        old_name = f"organizations/logos/{organization.pk}.png"
        Organization.objects.filter(pk=organization.pk).update(logo=old_name)
        if stored:
            default_storage.save(old_name, ContentFile(b"stored-logo"))
        return organization

    def _logo_names(self) -> dict[int, str]:
        return dict(Organization.objects.values_list("pk", "logo"))

    def test_existing_logos_move_to_keys_not_derived_from_the_id(self) -> None:
        stored = self._organization_with_logo("Stored", "rep1", stored=True)
        old_name = f"organizations/logos/{stored.pk}.png"

        rename_logos(apps, None)

        new_name = self._logo_names()[stored.pk]
        self.assertNotEqual(new_name, old_name)
        self.assertTrue(new_name.startswith("organizations/logos/"))
        with default_storage.open(new_name, "rb") as moved:
            self.assertEqual(moved.read(), b"stored-logo")
        self.assertFalse(default_storage.exists(old_name))

    def test_rows_without_a_stored_object_are_left_alone(self) -> None:
        missing = self._organization_with_logo("Missing", "rep2", stored=False)
        plain = Organization.objects.create(name="Plain", representative="rep3")

        rename_logos(apps, None)

        names = self._logo_names()
        self.assertEqual(names[missing.pk], f"organizations/logos/{missing.pk}.png")
        self.assertEqual(names[plain.pk], "")

    def test_running_it_again_changes_nothing(self) -> None:
        stored = self._organization_with_logo("Stored", "rep1", stored=True)
        rename_logos(apps, None)
        before = self._logo_names()

        rename_logos(apps, None)

        self.assertEqual(self._logo_names(), before)
        with default_storage.open(before[stored.pk], "rb") as moved:
            self.assertEqual(moved.read(), b"stored-logo")
