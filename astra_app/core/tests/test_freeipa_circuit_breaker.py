
import time
from unittest.mock import patch

import requests
from django.conf import settings
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from core.cache_tools import state_cache
from core.freeipa.circuit_breaker import elections_freeipa_breaker, freeipa_breaker
from core.freeipa.client import with_freeipa_service_client_retry
from core.freeipa.exceptions import FreeIPAUnavailableError
from core.freeipa.group import get_freeipa_group_for_elections
from core.tests.utils_test_data import flood_default_cache_past_its_cap


class FreeIPACircuitBreakerTests(TestCase):
    def setUp(self) -> None:
        state_cache.clear()

    def tearDown(self) -> None:
        state_cache.clear()

    def test_circuit_opens_after_three_availability_failures(self) -> None:
        calls: dict[str, int] = {"count": 0}

        def get_client() -> object:
            calls["count"] += 1
            return object()

        def fail(_client: object) -> None:
            raise requests.exceptions.ConnectionError()

        for _ in range(3):
            with self.assertRaises(requests.exceptions.ConnectionError):
                with_freeipa_service_client_retry(get_client, fail)

        self.assertTrue(freeipa_breaker.is_open())

        calls["count"] = 0
        with self.assertRaises(FreeIPAUnavailableError):
            with_freeipa_service_client_retry(get_client, lambda _client: None)
        self.assertEqual(calls["count"], 0)

    def test_circuit_resets_after_success(self) -> None:
        def get_client() -> object:
            return object()

        def fail(_client: object) -> None:
            raise requests.exceptions.Timeout()

        with self.assertRaises(requests.exceptions.Timeout):
            with_freeipa_service_client_retry(get_client, fail)

        with_freeipa_service_client_retry(get_client, lambda _client: {"ok": True})

        for _ in range(2):
            with self.assertRaises(requests.exceptions.Timeout):
                with_freeipa_service_client_retry(get_client, fail)

        self.assertFalse(freeipa_breaker.is_open())

        with self.assertRaises(requests.exceptions.Timeout):
            with_freeipa_service_client_retry(get_client, fail)

        self.assertTrue(freeipa_breaker.is_open())

    def test_elections_circuit_requires_failure_threshold_before_open(self) -> None:
        threshold = settings.FREEIPA_CIRCUIT_BREAKER_CONSECUTIVE_FAILURES

        with (
            self.assertLogs("core.backends", level="WARNING") as captured,
            patch(
                "core.freeipa.group.with_freeipa_service_client_retry",
                side_effect=requests.exceptions.ConnectionError("transient network failure"),
            ) as mocked_lookup,
        ):
            with self.assertRaises(FreeIPAUnavailableError):
                get_freeipa_group_for_elections(cn="elections-voters", require_fresh=True)
            self.assertFalse(elections_freeipa_breaker.is_open())

            for _ in range(max(threshold - 2, 0)):
                with self.assertRaises(FreeIPAUnavailableError):
                    get_freeipa_group_for_elections(cn="elections-voters", require_fresh=True)
                self.assertFalse(elections_freeipa_breaker.is_open())

            with self.assertRaises(FreeIPAUnavailableError):
                get_freeipa_group_for_elections(cn="elections-voters", require_fresh=True)

        self.assertTrue(elections_freeipa_breaker.is_open())
        self.assertTrue(any("astra.freeipa.circuit_breaker.transition" in entry for entry in captured.output))
        self.assertGreaterEqual(mocked_lookup.call_count, threshold)

    def test_circuit_transition_log_contains_required_structured_fields(self) -> None:
        threshold = settings.FREEIPA_CIRCUIT_BREAKER_CONSECUTIVE_FAILURES

        with (
            patch(
                "core.freeipa.group.with_freeipa_service_client_retry",
                side_effect=requests.exceptions.ConnectionError("transient network failure"),
            ),
            patch("core.freeipa.circuit_breaker.logger.log") as log_mock,
        ):
            for _ in range(threshold):
                with self.assertRaises(FreeIPAUnavailableError):
                    get_freeipa_group_for_elections(cn="elections-voters", require_fresh=True)

        transition_call = None
        for call in log_mock.call_args_list:
            message = str(call.args[1]) if len(call.args) > 1 else ""
            if "astra.freeipa.circuit_breaker.transition" in message:
                transition_call = call
                break

        self.assertIsNotNone(transition_call)
        assert transition_call is not None
        extra = transition_call.kwargs.get("extra", {})

        self.assertEqual(extra.get("event"), "astra.freeipa.circuit_breaker.transition")
        self.assertEqual(extra.get("component"), "freeipa")
        self.assertEqual(extra.get("from_state"), "closed")
        self.assertEqual(extra.get("to_state"), "open")
        self.assertEqual(extra.get("outcome"), "transition")
        self.assertEqual(extra.get("breaker_name"), "freeipa.elections")
        self.assertIn("correlation_id", extra)


class FreeIPACircuitBreakerHalfOpenTests(TestCase):
    def setUp(self) -> None:
        state_cache.clear()
        self.addCleanup(state_cache.clear)

    @staticmethod
    def _open_breaker() -> None:
        for _ in range(settings.FREEIPA_CIRCUIT_BREAKER_CONSECUTIVE_FAILURES):
            freeipa_breaker.record_failure()
        assert freeipa_breaker.is_open()

    @staticmethod
    def _after(seconds: int):  # noqa: ANN205
        real_time = time.time
        return patch("core.freeipa.circuit_breaker.time.time", side_effect=lambda: real_time() + seconds + 1)

    @override_settings(FREEIPA_CIRCUIT_BREAKER_CONSECUTIVE_FAILURES=1, FREEIPA_CIRCUIT_BREAKER_COOLDOWN_SECONDS=0)
    def test_only_the_start_of_an_outage_is_an_error(self) -> None:
        # Failed probes reopen the breaker every cooldown for as long as the outage lasts.
        self.addCleanup(freeipa_breaker.reset)

        with self.assertLogs("core.backends", level="WARNING") as logs:
            freeipa_breaker.record_failure()
            for _ in range(2):
                self.assertTrue(freeipa_breaker.allow_request())
                freeipa_breaker.record_failure()
            self.assertTrue(freeipa_breaker.allow_request())
            freeipa_breaker.reset()
            freeipa_breaker.record_failure()

        opened = ("ERROR", "closed", "open")
        probe = [("WARNING", "open", "half_open"), ("WARNING", "half_open", "open")]
        self.assertEqual(
            [(record.levelname, record.from_state, record.to_state) for record in logs.records],
            [opened, *probe, *probe, ("WARNING", "open", "half_open"), ("WARNING", "open", "closed"), opened],
        )

    def test_open_breaker_survives_the_default_cache_culling(self) -> None:
        self._open_breaker()
        # The process-local reset flag outlives the test otherwise.
        self.addCleanup(freeipa_breaker.reset)

        flood_default_cache_past_its_cap()

        self.assertTrue(freeipa_breaker.is_open())

    def test_success_with_a_clean_breaker_costs_one_statement(self) -> None:
        with CaptureQueriesContext(connection) as queries:
            with_freeipa_service_client_retry(object, lambda _client: {"ok": True})

        self.assertEqual(len(queries), 1, [q["sql"] for q in queries])
        self.assertFalse(any("DELETE" in q["sql"].upper() for q in queries))

    def test_success_after_a_recorded_failure_clears_the_failure_count(self) -> None:
        freeipa_breaker.record_failure()
        self.assertEqual(state_cache.get(freeipa_breaker.failures_key), 1)

        with_freeipa_service_client_retry(object, lambda _client: {"ok": True})

        self.assertIsNone(state_cache.get(freeipa_breaker.failures_key))

    def test_failure_count_expires_with_the_cooldown_however_often_it_is_written(self) -> None:
        for breaker, cooldown in (
            (freeipa_breaker, settings.FREEIPA_CIRCUIT_BREAKER_COOLDOWN_SECONDS),
            (elections_freeipa_breaker, settings.ELECTION_FREEIPA_CIRCUIT_BREAKER_SECONDS),
        ):
            with self.subTest(breaker=breaker.name):
                self.addCleanup(breaker.reset)
                breaker.record_failure()
                breaker.record_failure()
                self.assertEqual(state_cache.get(breaker.failures_key), 2)

                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT EXTRACT(EPOCH FROM expires - now()) FROM astra_state_cache WHERE cache_key = %s",
                        [state_cache.make_key(breaker.failures_key)],
                    )
                    (seconds_left,) = cursor.fetchone()
                self.assertLessEqual(seconds_left, cooldown + 1)

    def test_only_one_request_probes_after_the_cooldown(self) -> None:
        self._open_breaker()
        calls: list[int] = []

        def succeed(_client: object) -> str:
            calls.append(1)
            return "ok"

        def probe(client: object) -> str:
            # While the probe is in flight, every other request keeps failing fast.
            with self.assertRaises(FreeIPAUnavailableError):
                with_freeipa_service_client_retry(object, succeed)
            self.assertEqual(calls, [])
            return succeed(client)

        with self._after(settings.FREEIPA_CIRCUIT_BREAKER_COOLDOWN_SECONDS):
            # Readers (middleware, views) must not treat half-open as open, or no request would ever probe.
            self.assertFalse(freeipa_breaker.is_open())
            self.assertEqual(with_freeipa_service_client_retry(object, probe), "ok")
            self.assertEqual(calls, [1])

            # The probe succeeded, so the breaker is closed for everyone.
            self.assertEqual(with_freeipa_service_client_retry(object, succeed), "ok")
            self.assertEqual(calls, [1, 1])

    def test_failed_probe_reopens_the_breaker_for_a_full_cooldown(self) -> None:
        self._open_breaker()

        def fail(_client: object) -> None:
            raise requests.exceptions.Timeout()

        with self._after(settings.FREEIPA_CIRCUIT_BREAKER_COOLDOWN_SECONDS):
            with self.assertRaises(requests.exceptions.Timeout):
                with_freeipa_service_client_retry(object, fail)
            self.assertTrue(freeipa_breaker.is_open())

            calls: list[int] = []
            with self.assertRaises(FreeIPAUnavailableError):
                with_freeipa_service_client_retry(object, lambda _client: calls.append(1))
            self.assertEqual(calls, [])

    def test_elections_breaker_lets_one_lookup_probe_after_the_cooldown(self) -> None:
        for _ in range(settings.FREEIPA_CIRCUIT_BREAKER_CONSECUTIVE_FAILURES):
            elections_freeipa_breaker.record_failure()
        self.assertTrue(elections_freeipa_breaker.is_open())

        group_data = {"cn": ["elections-voters"]}
        with (
            self._after(settings.ELECTION_FREEIPA_CIRCUIT_BREAKER_SECONDS),
            patch(
                "core.freeipa.group.with_freeipa_service_client_retry",
                return_value={"count": 1, "result": [group_data]},
            ) as lookup,
        ):
            get_freeipa_group_for_elections(cn="elections-voters", require_fresh=True)
            self.assertEqual(lookup.call_count, 1)
            self.assertFalse(elections_freeipa_breaker.is_open())
