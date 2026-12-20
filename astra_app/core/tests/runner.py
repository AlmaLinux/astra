import inspect
import json
import unittest
from typing import override
from urllib.parse import urlsplit

import requests
from django.conf import settings
from django.test import override_settings
from django.test.runner import DiscoverRunner


class UnmockedFreeIPACallError(Exception):
    """A test reached the real FreeIPA server instead of patching the users, groups or agreements it needs.

    Deliberately not a FreeIPA availability error: the middleware and views would otherwise
    degrade quietly and the test would pass on the wrong path.
    """


_violations: list[str] = []
_real_send = requests.adapters.HTTPAdapter.send


def _freeipa_rpc_name(request: requests.PreparedRequest) -> str:
    """The JSON-RPC method of a FreeIPA request, falling back to its URL path (login, session endpoints)."""
    if isinstance(request.body, bytes | str):
        try:
            return str(json.loads(request.body)["method"])
        except (ValueError, KeyError, TypeError):
            pass
    return urlsplit(request.url or "").path


def _running_test_id() -> str:
    """The test whose code is on the stack, so a swallowed guard error can still be traced to it."""
    for frame_info in inspect.stack():
        test = frame_info.frame.f_locals.get("self")
        if isinstance(test, unittest.TestCase):
            return test.id()
    return "unknown test"


def _guarded_send(
    self: requests.adapters.HTTPAdapter, request: requests.PreparedRequest, **kwargs: object
) -> requests.Response:
    # Patched at the adapter, below `requests.Session.request`, so tests that mock the session or
    # the client keep working; only a request that would leave the process for FreeIPA is stopped.
    if urlsplit(request.url or "").hostname == settings.FREEIPA_HOST:
        message = f"Unmocked FreeIPA call to {_freeipa_rpc_name(request)}: patch the users, groups and agreements this test needs"
        _violations.append(f"{message} (in {_running_test_id()})")
        raise UnmockedFreeIPACallError(message)
    return _real_send(self, request, **kwargs)


class FreeIPAGuardRunner(DiscoverRunner):
    """Test runner that forbids real FreeIPA HTTP calls and keeps uploads out of the real bucket."""

    # Without this, tests would write to (and delete from) the bucket the dev stack serves from.
    _in_memory_storage = override_settings(
        STORAGES={**settings.STORAGES, "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"}}
    )

    @override
    def setup_test_environment(self, **kwargs: object) -> None:
        super().setup_test_environment(**kwargs)
        requests.adapters.HTTPAdapter.send = _guarded_send  # type: ignore[method-assign]
        self._in_memory_storage.enable()

    @override
    def teardown_test_environment(self, **kwargs: object) -> None:
        self._in_memory_storage.disable()
        requests.adapters.HTTPAdapter.send = _real_send  # type: ignore[method-assign]
        super().teardown_test_environment(**kwargs)

    @override
    def suite_result(self, suite: object, result: object, **kwargs: object) -> int:
        # A test may swallow the guard's exception; the recorded calls still fail the run.
        failures = super().suite_result(suite, result, **kwargs)
        if _violations:
            print("\nUnmocked FreeIPA calls during the run:")
            for message in sorted(set(_violations)):
                print(f"  {message}")
            failures += 1
        return failures
