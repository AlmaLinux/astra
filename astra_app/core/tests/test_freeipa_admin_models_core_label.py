from typing import override

from django.apps.registry import Apps
from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase

from core.tests.utils_test_data import migrate_to_latest

FREEIPA_MODELS = ("ipauser", "ipagroup", "ipafasagreement")


def _migrate(target: list[tuple[str, str]]) -> Apps:
    executor = MigrationExecutor(connection)
    executor.migrate(target)
    # The state must also include the Django apps whose tables the test populates.
    django_leaves = [node for node in executor.loader.graph.leaf_nodes() if node[0] in {"auth", "admin", "contenttypes"}]
    return executor.loader.project_state([*target, *django_leaves]).apps


class NoMissingMigrationsTests(TestCase):
    def test_no_app_has_pending_model_changes(self) -> None:
        # Raises SystemExit(1) when any app, `auth` included, would get a new migration.
        call_command("makemigrations", check=True, dry_run=True, verbosity=0)


class FreeIPAAdminModelsContentTypeMigrationTests(TransactionTestCase):
    before = [("core", "0148_post_office_email_indexes")]
    after = [("core", "0149_move_freeipa_admin_models_to_core")]

    @override
    def setUp(self) -> None:
        super().setUp()
        self.addCleanup(migrate_to_latest)
        self.apps = _migrate(self.before)
        self.content_type_model = self.apps.get_model("contenttypes", "ContentType")
        stale = self.content_type_model.objects.filter(model__in=FREEIPA_MODELS, app_label__in=("auth", "core"))
        self.apps.get_model("auth", "Permission").objects.filter(content_type__in=stale).delete()
        self.apps.get_model("admin", "LogEntry").objects.filter(content_type__in=stale).delete()
        stale.delete()

    def _log_entry(self, content_type: object) -> object:
        user = self.apps.get_model("auth", "User").objects.get_or_create(username="admin-actor")[0]
        return self.apps.get_model("admin", "LogEntry").objects.create(
            user=user,
            content_type=content_type,
            object_id="alice",
            object_repr="alice",
            action_flag=2,
            change_message="[]",
        )

    def _labels(self) -> dict[str, tuple[str, int]]:
        rows = self.content_type_model.objects.filter(model__in=FREEIPA_MODELS)
        return {row.model: (row.app_label, row.pk) for row in rows}

    def test_renames_content_types_in_place_and_keeps_references(self) -> None:
        old = {
            model: self.content_type_model.objects.create(app_label="auth", model=model)
            for model in FREEIPA_MODELS
        }
        log = self._log_entry(old["ipauser"])
        permission = self.apps.get_model("auth", "Permission").objects.create(
            content_type=old["ipagroup"], codename="view_ipagroup", name="Can view group",
        )

        apps = _migrate(self.after)

        self.assertEqual(
            self._labels(), {model: ("core", old[model].pk) for model in FREEIPA_MODELS},
        )
        content_type_model = apps.get_model("contenttypes", "ContentType")
        self.assertEqual(
            apps.get_model("admin", "LogEntry").objects.get(pk=log.pk).content_type,
            content_type_model.objects.get(app_label="core", model="ipauser"),
        )
        self.assertEqual(
            apps.get_model("auth", "Permission").objects.get(pk=permission.pk).content_type_id,
            old["ipagroup"].pk,
        )

    def test_tolerates_missing_ipafasagreement_row(self) -> None:
        old = {
            model: self.content_type_model.objects.create(app_label="auth", model=model)
            for model in ("ipauser", "ipagroup")
        }

        _migrate(self.after)

        self.assertEqual(
            self._labels(), {model: ("core", old[model].pk) for model in ("ipauser", "ipagroup")},
        )

    def test_merges_into_the_old_row_when_a_core_row_already_exists(self) -> None:
        old = self.content_type_model.objects.create(app_label="auth", model="ipauser")
        duplicate = self.content_type_model.objects.create(app_label="core", model="ipauser")
        log = self._log_entry(old)
        duplicate_log = self._log_entry(duplicate)
        permission_model = self.apps.get_model("auth", "Permission")
        permission_model.objects.create(content_type=old, codename="view_ipauser", name="Can view user")
        duplicate_permission = permission_model.objects.create(
            content_type=duplicate, codename="view_ipauser", name="Can view user",
        )
        extra_permission = permission_model.objects.create(
            content_type=duplicate, codename="extra_ipauser", name="Extra",
        )

        apps = _migrate(self.after)

        self.assertEqual(self._labels(), {"ipauser": ("core", old.pk)})
        log_model = apps.get_model("admin", "LogEntry")
        self.assertEqual(log_model.objects.get(pk=log.pk).content_type_id, old.pk)
        self.assertEqual(log_model.objects.get(pk=duplicate_log.pk).content_type_id, old.pk)
        current_permissions = apps.get_model("auth", "Permission").objects
        self.assertFalse(current_permissions.filter(pk=duplicate_permission.pk).exists())
        self.assertEqual(current_permissions.get(pk=extra_permission.pk).content_type_id, old.pk)

    def test_reverse_renames_back_to_auth(self) -> None:
        _migrate(self.after)
        rows = {model: self.content_type_model.objects.get_or_create(app_label="core", model=model)[0] for model in FREEIPA_MODELS}
        log = self._log_entry(rows["ipagroup"])

        apps = _migrate(self.before)

        self.assertEqual(
            self._labels(), {model: ("auth", rows[model].pk) for model in FREEIPA_MODELS},
        )
        self.assertEqual(apps.get_model("admin", "LogEntry").objects.get(pk=log.pk).content_type_id, rows["ipagroup"].pk)
