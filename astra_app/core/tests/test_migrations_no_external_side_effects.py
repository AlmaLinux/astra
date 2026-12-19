import os
from importlib import import_module
from typing import override
from unittest.mock import MagicMock, patch

from django.apps import apps
from django.core.cache import cache
from django.db import migrations
from django.test import TestCase

# Migrations run unattended on every deploy and on every fresh database, so they must not touch
# FreeIPA: 0050 used to delete every agreement (and with it every signature) on an empty database.
_FREEIPA_MIGRATIONS = (
    "core.migrations.0050_reset_agreements_to_almalinux_coc",
    "core.migrations.0051_seed_membership_type_groups_and_election_committee",
)


class FreeIPAMigrationsAreHermeticTests(TestCase):
    @override
    def setUp(self) -> None:
        super().setUp()
        cache.clear()

    def test_running_migrations_makes_no_freeipa_calls(self) -> None:
        client = MagicMock()
        client.group_find.return_value = {"count": 0, "result": []}
        client._request.return_value = {"result": []}

        # The old code skipped FreeIPA only under `manage.py test`; undo that to run it as in production.
        with (
            patch.dict(os.environ, {"ASTRA_HERMETIC_MIGRATIONS": "0"}),
            patch("core.freeipa.user._get_freeipa_service_client_cached", return_value=client),
        ):
            for module_name in _FREEIPA_MIGRATIONS:
                for operation in import_module(module_name).Migration.operations:
                    assert isinstance(operation, migrations.RunPython)
                    operation.code(apps, None)

        self.assertEqual(client.mock_calls, [])
