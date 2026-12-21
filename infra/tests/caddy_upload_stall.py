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
from http.client import HTTPSConnection

UPLOAD_PATH = "/api/v1/email-tools/send-mail/attachments"
UPLOAD_BYTES = 10 * 1024 * 1024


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
            if head.startswith(b"POST"):
                conn.sendall(b"HTTP/1.1 302 Found\r\nLocation: /login/\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            else:
                # Reads answer with the X-Forwarded-For they received: the client address the app would trust.
                forwarded = next(
                    (line.split(b":", 1)[1].strip() for line in head.split(b"\r\n") if line.lower().startswith(b"x-forwarded-for:")),
                    b"",
                )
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
    return client_ip_probe()


if __name__ == "__main__":
    if sys.argv[1] == "upstream":
        serve(int(sys.argv[2]))
    sys.exit(probe())
