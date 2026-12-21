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
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")

    while True:
        conn, _ = server.accept()
        threading.Thread(target=handle, args=(conn,), daemon=True).start()


def request(method: str, path: str, body: bytes | None = None) -> tuple[int | str, float]:
    connection = HTTPSConnection("localhost", 443, context=ssl._create_unverified_context(), timeout=60)
    started = time.monotonic()
    try:
        connection.request(method, path, body=body, headers={"Content-Type": "application/octet-stream"})
        status: int | str = connection.getresponse().status
    except OSError as exc:
        status = type(exc).__name__
    finally:
        connection.close()
    return status, time.monotonic() - started


def probe() -> int:
    body = b"x" * UPLOAD_BYTES
    results: list[tuple[int | str, float]] = []
    uploads = [threading.Thread(target=lambda: results.append(request("POST", UPLOAD_PATH, body))) for _ in range(2)]
    for upload in uploads:
        upload.start()
    for upload in uploads:
        upload.join()
    status, waited = request("GET", "/login/")
    print(f"uploads: {results}; GET /login/ -> {status} in {waited:.2f}s")
    if status != 200 or waited > 1.0:
        print("FAIL: a request after two refused uploads must be served at once")
        return 1
    return 0


if __name__ == "__main__":
    if sys.argv[1] == "upstream":
        serve(int(sys.argv[2]))
    sys.exit(probe())
