import threading
from datetime import datetime, timedelta
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from core.models import RateLimitCounter
from core.rate_limit import _rate_limit_cache_key, allow_request, claim_once, clear_rate_limit

_PARTS = ["198.51.100.10", "alice"]


def _hit(*, limit: int = 1, window_seconds: int = 60) -> bool:
    return allow_request(scope="auth.login", key_parts=_PARTS, limit=limit, window_seconds=window_seconds)


class _Clock:
    """Controls `timezone.now()` as seen by the rate limiter."""

    def __init__(self) -> None:
        self.now = timezone.now()

    def advance(self, seconds: int) -> None:
        self.now += timedelta(seconds=seconds)

    def __call__(self) -> datetime:
        return self.now


class RateLimitCounterTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        self.clock = _Clock()
        patcher = patch("core.rate_limit.timezone.now", self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_window_is_fixed_and_rejected_hits_do_not_extend_it(self) -> None:
        self.assertTrue(_hit())
        self.clock.advance(30)
        self.assertFalse(_hit())
        self.clock.advance(29)
        self.assertFalse(_hit())
        # 61s after the first hit: a client that kept retrying must be let back in.
        self.clock.advance(2)
        self.assertTrue(_hit())
        self.assertFalse(_hit())

    def test_a_hit_costs_one_query(self) -> None:
        self.assertTrue(_hit(limit=5))
        with self.assertNumQueries(1):
            self.assertTrue(_hit(limit=5))

    def test_clear_rate_limit_reopens_only_that_bucket(self) -> None:
        self.assertTrue(_hit())
        self.assertTrue(allow_request(scope="auth.login", key_parts=["other"], limit=1, window_seconds=60))
        clear_rate_limit(scope="auth.login", key_parts=_PARTS)
        self.assertTrue(_hit())
        self.assertFalse(allow_request(scope="auth.login", key_parts=["other"], limit=1, window_seconds=60))

    def test_claim_once_is_single_use_until_it_expires(self) -> None:
        self.assertTrue(claim_once("astra:test:marker", ttl_seconds=60))
        self.assertFalse(claim_once("astra:test:marker", ttl_seconds=60))
        self.clock.advance(61)
        self.assertTrue(claim_once("astra:test:marker", ttl_seconds=60))

    def test_purge_removes_only_expired_rows(self) -> None:
        self.assertTrue(_hit(window_seconds=10))
        self.assertTrue(allow_request(scope="auth.login", key_parts=["live"], limit=1, window_seconds=600))
        self.clock.advance(11)

        call_command("purge_rate_limit_counters")

        self.assertEqual(
            list(RateLimitCounter.objects.values_list("key", flat=True)),
            [_rate_limit_cache_key("auth.login", ["live"])],
        )

    @override_settings(AUTH_RATE_LIMIT_NETWORK_MULTIPLIER=5)
    def test_ipv6_clients_of_one_48_share_a_larger_budget(self) -> None:
        def hit(ip: str) -> bool:
            return allow_request(scope="registration", key_parts=[ip], limit=1, window_seconds=60)

        # Each /64 is within its own limit; the /48 holds five times one /64's limit.
        results = [hit(f"2001:db8:1:{index}::1") for index in range(1, 7)]
        self.assertEqual(results, [True] * 5 + [False])
        self.assertTrue(hit("2001:db8:2:1::1"))

    @override_settings(AUTH_RATE_LIMIT_NETWORK_MULTIPLIER=5)
    def test_ipv4_clients_have_no_network_budget(self) -> None:
        results = [
            allow_request(scope="registration", key_parts=[f"198.51.100.{index}"], limit=1, window_seconds=60)
            for index in range(1, 9)
        ]
        self.assertEqual(results, [True] * 8)

    @override_settings(AUTH_RATE_LIMIT_NETWORK_MULTIPLIER=5)
    def test_a_client_refused_by_its_own_budget_does_not_spend_the_network_budget(self) -> None:
        for _ in range(10):
            allow_request(scope="registration", key_parts=["2001:db8:1:1::1"], limit=1, window_seconds=60)
        self.assertTrue(allow_request(scope="registration", key_parts=["2001:db8:1:2::1"], limit=1, window_seconds=60))


class RateLimitConcurrencyTests(TransactionTestCase):
    def test_parallel_hits_never_exceed_the_limit(self) -> None:
        limit = 5
        barrier = threading.Barrier(limit * 3)
        results: list[bool] = []

        def worker() -> None:
            try:
                barrier.wait()
                results.append(_hit(limit=limit))
            finally:
                connection.close()

        threads = [threading.Thread(target=worker) for _ in range(limit * 3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(len(results), limit * 3)
        self.assertEqual(sum(results), limit)
