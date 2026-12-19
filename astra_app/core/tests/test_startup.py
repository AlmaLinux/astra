import importlib
from types import SimpleNamespace
from unittest.mock import patch

import requests
from django.conf import settings
from django.core.cache import cache
from django.test import SimpleTestCase, override_settings

import core.startup


# The sync remembers success in the cache; keep these database-free tests off the DB cache.
@override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}})
class StartupFreeIPARetryTests(SimpleTestCase):
    def setUp(self) -> None:
        super().setUp()
        cache.clear()

    def test_startup_retries_on_transient_freeipa_failure(self) -> None:
        startup_module = importlib.reload(core.startup)

        # The first two attempts fail on their first lookup; the third finds everything in place.
        transient_failures = [
            requests.exceptions.ConnectionError("temporary-1"),
            requests.exceptions.ConnectionError("temporary-2"),
        ]

        def group_get(cn: str) -> SimpleNamespace:
            if transient_failures:
                raise transient_failures.pop()
            return SimpleNamespace(cn=cn, fas_group=cn in committee_cns)

        committee_cns = {settings.FREEIPA_ELECTION_COMMITTEE_GROUP, settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP}
        with (
            patch(
                "core.startup.membership_type_group_cns",
                return_value={"individual-members"},
            ),
            patch("core.startup.FreeIPAGroup.get", side_effect=group_get),
            patch("core.startup.FreeIPAFASAgreement.get", return_value=SimpleNamespace()),
            patch("core.startup.time", create=True) as time_mock,
        ):
            startup_module.ensure_membership_type_groups_exist()

        self.assertEqual(time_mock.sleep.call_count, 2)
        self.assertTrue(startup_module._membership_groups_synced)

    def test_startup_logs_error_after_all_retries_exhausted(self) -> None:
        startup_module = importlib.reload(core.startup)

        with (
            patch(
                "core.startup.membership_type_group_cns",
                return_value={"individual-members"},
            ),
            patch(
                "core.startup.FreeIPAGroup.get",
                side_effect=requests.exceptions.ConnectionError("still-down"),
            ) as get_mock,
            patch("core.startup.time", create=True) as time_mock,
            self.assertLogs("core.startup", level="ERROR") as log_context,
        ):
            startup_module.ensure_membership_type_groups_exist()

        self.assertEqual(get_mock.call_count, 3)
        self.assertEqual(time_mock.sleep.call_count, 2)
        self.assertFalse(startup_module._membership_groups_synced)
        self.assertTrue(
            any(
                "FreeIPA unavailable after" in message
                for message in log_context.output
            ),
        )
