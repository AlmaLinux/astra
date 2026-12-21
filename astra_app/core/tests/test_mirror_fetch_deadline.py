import itertools
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from unittest.mock import patch

import requests
from django.test import SimpleTestCase

from core.mirror_membership_validation import _bound_http_get, _validate_domain


@contextmanager
def _trickling_server(*, headers_complete: bool) -> Iterator[int]:
    """A local server that sends one byte every 0.2 s, so no single socket read ever times out."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    stop = threading.Event()
    head = b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\n" if headers_complete else b"HTTP/1.1 200 OK\r\nX-Slow: "

    def serve() -> None:
        connection, _ = listener.accept()
        with connection:
            connection.recv(4096)
            trickle = itertools.repeat(b"x")
            if headers_complete:
                connection.sendall(head)
            else:
                trickle = itertools.chain((bytes([b]) for b in head), trickle)
            for byte in trickle:
                if stop.is_set():
                    return
                try:
                    connection.sendall(byte)
                except OSError:
                    return
                time.sleep(0.2)

    threading.Thread(target=serve, daemon=True).start()
    try:
        yield listener.getsockname()[1]
    finally:
        stop.set()
        listener.close()


class MirrorFetchDeadlineTests(SimpleTestCase):
    """One slow server must not hold the hourly job: a fetch has an overall deadline, not only per-read timeouts."""

    def setUp(self) -> None:
        super().setUp()
        with ExitStack() as stack:
            stack.enter_context(patch("core.mirror_membership_validation._FETCH_DEADLINE_SECONDS", 1.5))
            stack.enter_context(
                patch("core.mirror_membership_validation._resolve_mirror_addresses", return_value=("127.0.0.1",))
            )
            self.enterContext(stack.pop_all())

    def test_header_trickling_fails_at_the_deadline_with_a_timeout(self) -> None:
        with _trickling_server(headers_complete=False) as port:
            started = time.monotonic()
            with self.assertRaises(requests.exceptions.Timeout):
                _bound_http_get(f"http://mirror.example:{port}/")
            elapsed = time.monotonic() - started

        self.assertLess(elapsed, 4)

    def test_a_timeout_is_a_retryable_failure_for_the_validation(self) -> None:
        with patch(
            "core.mirror_membership_validation._bound_http_get", side_effect=requests.exceptions.Timeout("deadline")
        ):
            self.assertEqual(_validate_domain("https://mirror.example.org/")["status"], "retryable_failure")

    def test_body_trickling_fails_at_the_deadline_too(self) -> None:
        with _trickling_server(headers_complete=True) as port:
            response = _bound_http_get(f"http://mirror.example:{port}/")
            started = time.monotonic()
            with self.assertRaises(requests.exceptions.RequestException):
                response.read(100000)
            elapsed = time.monotonic() - started
            response.close()

        self.assertLess(elapsed, 4)
