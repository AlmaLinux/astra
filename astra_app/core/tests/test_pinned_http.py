import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import override

import requests
from django.test import SimpleTestCase

from core.pinned_http import pinned_post_json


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

    def test_refused_connection_is_a_connection_error(self) -> None:
        with _server(200, b"") as (port, _received):
            pass

        with self.assertRaises(requests.exceptions.ConnectionError):
            pinned_post_json(f"http://hooks.example:{port}/x", addresses=("127.0.0.1",), json={}, timeout=3)
