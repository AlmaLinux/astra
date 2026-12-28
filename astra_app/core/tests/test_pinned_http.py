import json
import socket
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import override
from unittest.mock import patch

import requests
from django.test import SimpleTestCase

from core.pinned_http import pinned_post_json, pinned_request
from core.public_address import MalformedHostError


@contextmanager
def _server(status: int, reply: bytes) -> Iterator[tuple[int, list[dict[str, object]]]]:
    """A loopback server that records each request and answers with `status` and `reply`."""
    received: list[dict[str, object]] = []

    class Handler(BaseHTTPRequestHandler):
        @override
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            received.append(
                {"host": self.headers["Host"], "content_type": self.headers["Content-Type"], "body": body}
            )
            self.send_response(status)
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        @override
        def log_message(self, format: str, *args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server.server_port, received
    finally:
        server.shutdown()
        server.server_close()


class PinnedPostJsonTests(SimpleTestCase):
    def test_posts_json_to_the_given_address_under_the_real_host_name(self) -> None:
        with _server(200, b"ok") as (port, received):
            response = pinned_post_json(
                f"http://hooks.example:{port}/hooks/abc",
                addresses=("127.0.0.1",),
                json={"text": "hello"},
                timeout=3,
            )

        self.assertEqual((response.status_code, response.text), (200, "ok"))
        self.assertEqual(len(received), 1)
        self.assertEqual(received[0]["host"], f"hooks.example:{port}")
        self.assertEqual(received[0]["content_type"], "application/json")
        self.assertEqual(json.loads(received[0]["body"]), {"text": "hello"})  # type: ignore[arg-type]

    def test_redirect_is_returned_not_followed(self) -> None:
        with _server(302, b"moved") as (port, received):
            response = pinned_post_json(
                f"http://hooks.example:{port}/hooks/abc",
                addresses=("127.0.0.1",),
                json={},
                timeout=3,
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(received), 1)

    def test_the_host_header_and_path_are_those_of_the_url(self) -> None:
        for url, host, target in (
            ("http://hooks.example:80/a?token=1", "hooks.example", "/a?token=1"),
            ("http://hooks.example", "hooks.example", "/"),
            ("http://[2606:4700::1]:8080/a", "[2606:4700::1]:8080", "/a"),
        ):
            with self.subTest(url=url), patch("urllib3.connectionpool.HTTPConnectionPool.urlopen") as urlopen:
                response = pinned_request("GET", url, addresses=("93.184.216.34",), timeout=3, deadline_seconds=3)
                response.close()

                self.assertEqual(urlopen.call_args.args, ("GET", target))
                self.assertEqual(urlopen.call_args.kwargs["headers"], {"Host": host})

    def test_a_url_without_a_host_is_never_sent(self) -> None:
        for url in ("http:///path", "https:///path"):
            with (
                self.subTest(url=url),
                patch("urllib3.connectionpool.HTTPConnectionPool.urlopen") as urlopen,
                self.assertRaises((MalformedHostError, requests.exceptions.RequestException)),
            ):
                pinned_post_json(url, addresses=("93.184.216.34",), json={}, timeout=3)

            urlopen.assert_not_called()

    def test_a_silent_server_is_a_timeout(self) -> None:
        with socket.create_server(("127.0.0.1", 0)) as listener:
            url = f"http://hooks.example:{listener.getsockname()[1]}/x"

            # The socket times out long before the deadline for the whole exchange.
            with self.assertRaises(requests.exceptions.Timeout):
                pinned_request("GET", url, addresses=("127.0.0.1",), timeout=0.2, deadline_seconds=30)

    def test_every_transport_failure_reaches_the_caller_as_a_requests_error(self) -> None:
        for failure, expected in (
            (OSError("network is down"), requests.exceptions.ConnectionError),
            (ValueError("bad header"), requests.exceptions.RequestException),
        ):
            with (
                self.subTest(failure=failure),
                patch("urllib3.connectionpool.HTTPConnectionPool.urlopen", side_effect=failure),
                self.assertRaises(requests.exceptions.RequestException) as raised,
            ):
                pinned_post_json("http://hooks.example/x", addresses=("93.184.216.34",), json={}, timeout=3)

            self.assertIs(type(raised.exception), expected)

    def test_refused_connection_is_a_connection_error(self) -> None:
        with _server(200, b"") as (port, _received):
            pass

        with self.assertRaises(requests.exceptions.ConnectionError):
            pinned_post_json(f"http://hooks.example:{port}/x", addresses=("127.0.0.1",), json={}, timeout=3)
