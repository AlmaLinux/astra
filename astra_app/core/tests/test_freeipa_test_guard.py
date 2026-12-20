from django.core.files.storage import InMemoryStorage, storages
from django.test import TestCase

from core.freeipa.circuit_breaker import is_freeipa_availability_error
from core.freeipa.user import FreeIPAUser
from core.tests import runner


class TestStorageIsolationTests(TestCase):
    def test_default_storage_is_in_memory_so_tests_never_touch_the_dev_bucket(self) -> None:
        self.assertIsInstance(storages["default"], InMemoryStorage)


class FreeIPATestGuardTests(TestCase):
    def test_an_unpatched_lookup_raises_the_guard_error_naming_the_rpc_method(self) -> None:
        recorded = len(runner._violations)

        with self.assertRaises(Exception) as caught:
            FreeIPAUser.get("nobody")

        # The error must not read as "FreeIPA is down", or the middleware would degrade quietly.
        self.assertIsInstance(caught.exception, runner.UnmockedFreeIPACallError)
        self.assertFalse(is_freeipa_availability_error(caught.exception))
        self.assertIn("Unmocked FreeIPA call to", str(caught.exception))
        # The runner would fail the whole run for this deliberate call; drop it.
        del runner._violations[recorded:]
