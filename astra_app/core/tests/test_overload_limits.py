"""What keeps a slow FreeIPA or a backlog from taking every app thread.

Anonymous requests may only hold a few of a worker's threads in FreeIPA, and a request that waited
too long for a thread is dropped before any work is done for it.
"""

import contextlib
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from django.conf import settings
from django.db import connections
from django.http import HttpRequest, HttpResponse
from django.test import RequestFactory, TestCase, override_settings
from django.urls import path, reverse

from core.freeipa.circuit_breaker import freeipa_breaker
from core.freeipa.client import (
    clear_current_viewer_username,
    freeipa_user_call,
    set_current_viewer_username,
    with_freeipa_service_client_retry,
)
from core.freeipa.exceptions import FreeIPAUnavailableError
from core.middleware import FreeIPAServiceClientReuseMiddleware

# What one anonymous request may use of a worker's four threads.
_ANONYMOUS_SLOTS = 2


def _rpc[T](fn: Callable[[], T]) -> T:
    """One FreeIPA call through the service-account wrapper."""
    return with_freeipa_service_client_retry(object, lambda _client: fn())


def _web_request(view: Callable[[], object]) -> HttpResponse:
    """Run `view` as the FreeIPA-using part of one web request."""

    def get_response(_request: HttpRequest) -> HttpResponse:
        view()
        return HttpResponse("ok")

    return FreeIPAServiceClientReuseMiddleware(get_response)(RequestFactory().get("/"))


@contextmanager
def _hanging_anonymous_requests(count: int = _ANONYMOUS_SLOTS) -> Iterator[threading.Event]:
    """`count` anonymous requests stuck in a FreeIPA call until the yielded event is set."""
    answer = threading.Event()
    in_call = threading.Semaphore(0)

    def hang() -> None:
        in_call.release()
        answer.wait(10)

    def request_thread() -> None:
        try:
            _web_request(lambda: _rpc(hang))
        finally:
            connections.close_all()

    threads = [threading.Thread(target=request_thread) for _ in range(count)]
    for thread in threads:
        thread.start()
    try:
        for _ in threads:
            assert in_call.acquire(timeout=5), "a hanging request never reached FreeIPA"
        yield answer
    finally:
        answer.set()
        for thread in threads:
            thread.join()


@override_settings(FREEIPA_ANONYMOUS_WAIT_SECONDS=0.05, FREEIPA_CIRCUIT_BREAKER_CONSECUTIVE_FAILURES=1)
class AnonymousFreeIPACapTests(TestCase):
    def test_anonymous_call_is_refused_while_the_slots_are_taken(self) -> None:
        calls: list[str] = []

        def view() -> None:
            with self.assertRaises(FreeIPAUnavailableError):
                _rpc(lambda: calls.append("service"))
            with self.assertRaises(FreeIPAUnavailableError), freeipa_user_call():
                calls.append("user")

        with _hanging_anonymous_requests():
            response = _web_request(view)

        self.assertEqual(calls, [])
        # Even though the view swallowed the refusal.
        self.assertEqual(response.status_code, 503)
        # A refusal says nothing about FreeIPA's health.
        self.assertFalse(freeipa_breaker.is_open())

    def test_a_full_cap_is_an_error_once_per_window(self) -> None:
        def view() -> None:
            with self.assertRaises(FreeIPAUnavailableError):
                _rpc(lambda: None)

        with _hanging_anonymous_requests(), self.assertLogs("core.backends", level="WARNING") as logs:
            for _ in range(3):
                self.assertEqual(_web_request(view).status_code, 503)

        refusals = [
            r.levelname for r in logs.records if getattr(r, "event", "") == "astra.freeipa.anonymous_cap_exhausted"
        ]
        self.assertEqual(refusals, ["ERROR", "WARNING", "WARNING"])

    def test_signed_in_requests_and_commands_are_not_capped(self) -> None:
        calls: list[str] = []

        def signed_in_view() -> None:
            set_current_viewer_username("alice")
            try:
                _rpc(lambda: calls.append("signed in"))
                with freeipa_user_call():
                    calls.append("signed in, own credentials")
            finally:
                clear_current_viewer_username()

        with _hanging_anonymous_requests():
            response = _web_request(signed_in_view)
            # Outside a web request, as in management commands and startup.
            _rpc(lambda: calls.append("command"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(calls, ["signed in", "signed in, own credentials", "command"])

    @override_settings(FREEIPA_ANONYMOUS_WAIT_SECONDS=5)
    def test_anonymous_call_waits_for_a_free_slot(self) -> None:
        calls: list[str] = []
        with _hanging_anonymous_requests() as answer:
            threading.Timer(0.2, answer.set).start()
            response = _web_request(lambda: _rpc(lambda: calls.append("waited")))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(calls, ["waited"])

    def test_refused_request_stays_refused(self) -> None:
        """A view that swallows the refusal must not go on to change something in FreeIPA."""
        calls: list[str] = []

        with _hanging_anonymous_requests() as answer:

            def view() -> None:
                with self.assertRaises(FreeIPAUnavailableError):
                    _rpc(lambda: calls.append("first"))
                answer.set()
                time.sleep(0.2)
                with self.assertRaises(FreeIPAUnavailableError):
                    _rpc(lambda: calls.append("second"))

            response = _web_request(view)

        self.assertEqual(response.status_code, 503)
        self.assertEqual(calls, [])

    def test_admitted_request_is_never_refused_between_calls(self) -> None:
        """A refusal between two writes would leave an account half changed."""
        calls: list[str] = []

        def view() -> None:
            _rpc(lambda: calls.append("first"))
            with _hanging_anonymous_requests(_ANONYMOUS_SLOTS - 1):
                _rpc(lambda: calls.append("second"))
                with freeipa_user_call():
                    calls.append("third")

        self.assertEqual(_web_request(view).status_code, 200)
        self.assertEqual(calls, ["first", "second", "third"])

    def test_nested_calls_take_one_slot(self) -> None:
        calls: list[str] = []

        def view() -> None:
            with freeipa_user_call():
                _rpc(lambda: _rpc(lambda: calls.append("nested")))

        with _hanging_anonymous_requests(_ANONYMOUS_SLOTS - 1):
            self.assertEqual(_web_request(view).status_code, 200)

        self.assertEqual(calls, ["nested"])

    def test_slot_is_released_when_the_request_fails(self) -> None:
        def fail() -> None:
            raise ValueError("boom")

        for _ in range(_ANONYMOUS_SLOTS + 1):
            with self.assertRaises(ValueError):
                _web_request(lambda: _rpc(fail))

        calls: list[str] = []
        with _hanging_anonymous_requests(_ANONYMOUS_SLOTS - 1):
            _web_request(lambda: _rpc(lambda: calls.append("after")))

        self.assertEqual(calls, ["after"])

    def test_login_by_email_is_answered_503_not_wrong_password(self) -> None:
        with _hanging_anonymous_requests():
            response = self.client.post(reverse("login"), {"username": "alice@example.org", "password": "secret"})

        self.assertEqual(response.status_code, 503)


def _swallowing_view(_request: HttpRequest) -> HttpResponse:
    with contextlib.suppress(FreeIPAUnavailableError):
        _rpc(lambda: None)
    return HttpResponse("no such account")


def _outage_view(_request: HttpRequest) -> HttpResponse:
    raise FreeIPAUnavailableError("FreeIPA is down")


def _other_503_view(_request: HttpRequest) -> HttpResponse:
    return HttpResponse(status=503)


urlpatterns = [
    path("swallowing/", _swallowing_view),
    path("outage/", _outage_view),
    path("other/", _other_503_view),
]


@override_settings(
    ROOT_URLCONF=__name__,
    MIDDLEWARE=[
        "core.middleware.StaleRequestMiddleware",
        "core.middleware.FreeIPAUnavailableMiddleware",
        "core.middleware.FreeIPAServiceClientReuseMiddleware",
    ],
    FREEIPA_ANONYMOUS_WAIT_SECONDS=0.05,
)
class DeliberateRefusalLogTests(TestCase):
    """Django logs every 503 as an error, which under a flood would be an alert per refused request."""

    def test_a_dropped_stale_request_is_not_a_django_error(self) -> None:
        with self.assertNoLogs("django.request"):
            response = self.client.get("/other/", headers={"X-Request-Start": "1000"})

        self.assertEqual(response.status_code, 503)

    def test_a_full_cap_refusal_is_not_a_django_error(self) -> None:
        with _hanging_anonymous_requests(), self.assertNoLogs("django.request"):
            response = self.client.get("/swallowing/")

        self.assertEqual(response.status_code, 503)

    def test_a_freeipa_outage_is_logged_once_by_its_own_event(self) -> None:
        with self.assertNoLogs("django.request"), self.assertLogs("core.middleware", level="WARNING") as logs:
            response = self.client.get("/outage/")

        self.assertEqual(response.status_code, 503)
        self.assertEqual([r.event for r in logs.records], ["astra.freeipa.unavailable"])

    def test_other_server_errors_are_still_logged(self) -> None:
        with self.assertLogs("django.request", level="ERROR"):
            self.client.get("/other/")


@override_settings(REQUEST_QUEUE_MAX_SECONDS=5, REQUEST_QUEUE_MAX_SIGNED_IN_SECONDS=15)
class StaleRequestTests(TestCase):
    def _get(self, *, age_seconds: float | None = None, raw: str | None = None) -> HttpResponse:
        if age_seconds is not None:
            raw = str(int((time.time() - age_seconds) * 1000))
        headers = {} if raw is None else {"X-Request-Start": raw}
        return self.client.get("/robots.txt", headers=headers)

    def test_request_that_waited_too_long_is_dropped_before_any_work(self) -> None:
        with self.assertNumQueries(0):
            response = self._get(age_seconds=6)

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.content, b"")
        self.assertGreater(int(response["Retry-After"]), 0)
        self.assertEqual(self._get(age_seconds=4).status_code, 200)

    def test_signed_in_requests_may_wait_longer(self) -> None:
        self.client.cookies[settings.SESSION_COOKIE_NAME] = "0" * 32

        self.assertEqual(self._get(age_seconds=6).status_code, 200)
        self.assertEqual(self._get(age_seconds=16).status_code, 503)

    def test_requests_without_a_usable_start_time_are_served(self) -> None:
        for raw in (None, "", "soon", "nan", "1.5", "9" * 400, str(int((time.time() + 3600) * 1000))):
            with self.subTest(raw=raw):
                self.assertEqual(self._get(raw=raw).status_code, 200)
