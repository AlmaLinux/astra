"""Helper for test_caddy_upload_stall.sh; runs inside the pod next to Caddy.

`upstream <port>` imitates gunicorn answering a refused upload: it replies after the headers without
reading the body and closes, so the unread bytes turn the close into a reset and Caddy's write fails.
`probe` sends two concurrent oversized anonymous uploads, then times the next ordinary request.
"""

import socket
import ssl
import sys
import threading
import time
from collections.abc import Iterator
from http.client import HTTPSConnection

UPLOAD_PATH = "/api/v1/email-tools/send-mail/attachments"
UPLOAD_BYTES = 10 * 1024 * 1024
SLOW_UPLOAD_PATH = "/login/"
SLOW_UPLOAD_SECONDS = 3


def header_value(head: bytes, name: bytes) -> bytes:
    prefix = name + b":"
    return next((line.split(b":", 1)[1].strip() for line in head.split(b"\r\n") if line.lower().startswith(prefix)), b"")


def serve(port: int) -> None:
    server = socket.create_server(("127.0.0.1", port))

    def handle(conn: socket.socket) -> None:
        with conn:
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = conn.recv(65536)
                if not chunk:
                    return
                head += chunk
            if head.startswith(b"POST " + SLOW_UPLOAD_PATH.encode()):
                # Answers with the start time it was told and its own clock when the headers arrived.
                arrived_ms = int(time.time() * 1000)
                reply = b"%s %d" % (header_value(head, b"x-request-start"), arrived_ms)
                length = int(header_value(head, b"content-length"))
                body = head.split(b"\r\n\r\n", 1)[1]
                while len(body) < length:
                    body += conn.recv(65536)
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n%s" % (len(reply), reply))
            elif head.startswith(b"POST"):
                conn.sendall(b"HTTP/1.1 302 Found\r\nLocation: /login/\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            else:
                # Reads answer with the X-Forwarded-For they received: the client address the app would trust.
                forwarded = header_value(head, b"x-forwarded-for")
                conn.sendall(
                    b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n%s" % (len(forwarded), forwarded)
                )

    while True:
        conn, _ = server.accept()
        threading.Thread(target=handle, args=(conn,), daemon=True).start()


def request(
    method: str, path: str, body: bytes | None = None, headers: dict[str, str] | None = None
) -> tuple[int | str, float, str]:
    connection = HTTPSConnection("localhost", 443, context=ssl._create_unverified_context(), timeout=60)
    started = time.monotonic()
    text = ""
    try:
        connection.request(method, path, body=body, headers={"Content-Type": "application/octet-stream", **(headers or {})})
        response = connection.getresponse()
        status: int | str = response.status
        text = response.read().decode()
    except OSError as exc:
        status = type(exc).__name__
    finally:
        connection.close()
    return status, time.monotonic() - started, text


def client_ip_probe() -> int:
    """The test client is a trusted proxy (loopback), as Cloudflare is in production, so it may name the client
    through the headers Caddy reads; a Worker's request carries Cloudflare's own address as CF-Connecting-IP."""
    trusted = "173.245.48.7"
    cases = {
        "a client named by CF-Connecting-IP": ({"CF-Connecting-IP": "198.51.100.4"}, "198.51.100.4"),
        "a forged X-Forwarded-For behind a Cloudflare CF-Connecting-IP": (
            {"CF-Connecting-IP": trusted, "X-Forwarded-For": f"203.0.113.9, {trusted}"},
            None,
        ),
    }
    failed = 0
    for name, (headers, want) in cases.items():
        _, _, seen = request("GET", "/login/", headers=headers)
        ok = seen == want if want else seen != "203.0.113.9"
        print(f"{'ok' if ok else 'FAIL'}: {name}: the app sees {seen!r}")
        failed |= not ok
    return failed


def request_start_probe() -> int:
    """The app drops requests by the age of X-Request-Start, so it must be stamped by Caddy after the body
    has arrived: a slow upload is not time spent waiting for an app thread."""

    def slow_body() -> Iterator[bytes]:
        for _ in range(SLOW_UPLOAD_SECONDS):
            time.sleep(1)
            yield b"x" * 1024

    connection = HTTPSConnection("localhost", 443, context=ssl._create_unverified_context(), timeout=60)
    headers = {"Content-Length": str(SLOW_UPLOAD_SECONDS * 1024), "X-Request-Start": "1"}
    connection.request("POST", SLOW_UPLOAD_PATH, body=slow_body(), headers=headers)
    reply = connection.getresponse().read().decode().split()
    connection.close()
    age = (int(reply[1]) - int(reply[0])) / 1000 if len(reply) == 2 else None
    ok = age is not None and 0 <= age < 1
    print(f"{'ok' if ok else 'FAIL'}: X-Request-Start after a {SLOW_UPLOAD_SECONDS}s upload is {age}s old on arrival")
    return not ok


def probe() -> int:
    body = b"x" * UPLOAD_BYTES
    results: list[tuple[int | str, float, str]] = []
    uploads = [threading.Thread(target=lambda: results.append(request("POST", UPLOAD_PATH, body))) for _ in range(2)]
    for upload in uploads:
        upload.start()
    for upload in uploads:
        upload.join()
    status, waited, _ = request("GET", "/login/")
    print(f"uploads: {[r[:2] for r in results]}; GET /login/ -> {status} in {waited:.2f}s")
    if status != 200 or waited > 1.0:
        print("FAIL: a request after two refused uploads must be served at once")
        return 1
    return client_ip_probe() | request_start_probe()


if __name__ == "__main__":
    if sys.argv[1] == "upstream":
        serve(int(sys.argv[2]))
    sys.exit(probe())
