"""HTTP requests that connect to an address the caller has already checked.

A hostname resolved once to vet it and again to connect can answer differently the second time
(DNS rebinding). Here the connection goes to the vetted address, while TLS (SNI, certificate
hostname) and the Host header keep using the real hostname. Redirects are never followed.
"""

import contextlib
import json as jsonlib
import socket
import threading
from urllib.parse import SplitResult, urlsplit

import requests
import urllib3

from core.public_address import MalformedHostError

# A webhook receiver's answer is only quoted in short excerpts, so the rest is not read.
_MAX_POST_RESPONSE_BYTES = 65536


def read_bounded_text(response: requests.Response, limit: int) -> str:
    """Read at most `limit` bytes of a streamed response so a huge body cannot exhaust memory."""
    chunks: list[bytes] = []
    size = 0
    for chunk in response.iter_content(chunk_size=64 * 1024):
        chunks.append(chunk)
        size += len(chunk)
        if size >= limit:
            break
    return b"".join(chunks)[:limit].decode("utf-8", errors="replace")


class FetchDeadline:
    """Bounds one fetch (connect, headers and body) in wall-clock time.

    urllib3's timeout limits each socket operation, so a server sending one byte every few seconds
    never trips it. When the deadline passes, the fetch's sockets are shut down, which makes the
    blocked read fail as a connection error.
    """

    def __init__(self, seconds: float) -> None:
        self.expired = False
        self._connections: list[urllib3.connection.HTTPConnection] = []
        self._timer = threading.Timer(seconds, self._expire)
        self._timer.daemon = True
        self._timer.start()

    def track(self, pool: urllib3.connectionpool.HTTPConnectionPool) -> None:
        """Remember the connections `pool` opens, so expiry can reach their sockets."""
        open_connection = pool._new_conn

        def tracked_new_conn() -> urllib3.connection.HTTPConnection:
            connection = open_connection()
            self._connections.append(connection)
            return connection

        pool._new_conn = tracked_new_conn  # type: ignore[method-assign]  # urllib3 has no hook for this

    def _expire(self) -> None:
        self.expired = True
        for connection in self._connections:
            if connection.sock is not None:
                with contextlib.suppress(OSError):
                    connection.sock.shutdown(socket.SHUT_RDWR)

    def cancel(self) -> None:
        self._timer.cancel()

    def timeout_error(self, exc: Exception) -> requests.exceptions.RequestException:
        """`exc` as the retryable error it is when the deadline caused it."""
        if self.expired:
            return requests.exceptions.Timeout("fetch deadline exceeded")
        return coerce_transport_exception(exc)


class BoundHTTPResponse:
    def __init__(
        self,
        *,
        response: urllib3.response.BaseHTTPResponse,
        pool: urllib3.connectionpool.HTTPConnectionPool,
        deadline: FetchDeadline | None = None,
    ) -> None:
        self._response = response
        self._pool = pool
        self._deadline = deadline
        self.status_code = int(response.status)

    def close(self) -> None:
        if self._deadline is not None:
            self._deadline.cancel()
        try:
            self._response.close()
        finally:
            self._pool.close()

    def read(self, amt: int | None = None, decode_content: bool = False) -> bytes:
        try:
            data = self._response.read(amt, decode_content=decode_content)
            if self._deadline is not None and self._deadline.expired:
                # A shut-down socket can end the body early without an error; the data is partial.
                raise self._deadline.timeout_error(OSError("fetch deadline exceeded"))
            return data
        except (urllib3.exceptions.HTTPError, OSError) as exc:
            # The server controls the body, so a bogus Content-Encoding or a stalled read
            # must surface as a retryable request error, not escape the caller.
            if self._deadline is not None:
                raise self._deadline.timeout_error(exc) from exc
            raise coerce_transport_exception(exc) from exc


class PostResponse:
    """The status and the start of the body of a POST."""

    def __init__(self, *, status_code: int, text: str) -> None:
        self.status_code = status_code
        self.text = text


def pinned_request(
    method: str,
    url: str,
    *,
    addresses: tuple[str, ...],
    timeout: float,
    deadline_seconds: float,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> BoundHTTPResponse:
    """Send the request to `addresses[0]`, which the caller has already checked; the body is not read yet."""
    split = urlsplit(url)
    pool = _build_bound_connection_pool(split=split, connect_host=addresses[0])
    deadline = FetchDeadline(deadline_seconds)
    deadline.track(pool)
    try:
        response = pool.urlopen(
            method,
            _request_target(split),
            body=body,
            headers={"Host": _host_header(split), **(headers or {})},
            redirect=False,
            preload_content=False,
            timeout=timeout,
            retries=False,
        )
    except Exception as exc:
        deadline.cancel()
        pool.close()
        if isinstance(exc, requests.exceptions.RequestException) and not deadline.expired:
            raise
        raise deadline.timeout_error(exc) from exc
    return BoundHTTPResponse(response=response, pool=pool, deadline=deadline)


def pinned_post_json(
    url: str,
    *,
    addresses: tuple[str, ...],
    json: dict[str, object],
    timeout: float,
) -> PostResponse:
    """POST `json` to `url` at a checked address; `timeout` bounds each socket operation and the whole exchange."""
    response = pinned_request(
        "POST",
        url,
        addresses=addresses,
        timeout=timeout,
        deadline_seconds=timeout,
        body=jsonlib.dumps(json).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        text = response.read(_MAX_POST_RESPONSE_BYTES, decode_content=True).decode(errors="replace")
        return PostResponse(status_code=response.status_code, text=text)
    finally:
        response.close()


def _build_bound_connection_pool(
    *,
    split: SplitResult,
    connect_host: str,
) -> urllib3.connectionpool.HTTPConnectionPool:
    port = split.port or (443 if split.scheme == "https" else 80)
    if split.scheme == "https":
        hostname = split.hostname
        if hostname is None:
            raise MalformedHostError(category="missing_hostname")
        return urllib3.connectionpool.HTTPSConnectionPool(
            host=connect_host,
            port=port,
            cert_reqs="CERT_REQUIRED",
            ca_certs=requests.certs.where(),
            assert_hostname=hostname,
            server_hostname=hostname,
        )
    return urllib3.connectionpool.HTTPConnectionPool(host=connect_host, port=port)


def _host_header(split: SplitResult) -> str:
    hostname = split.hostname
    if hostname is None:
        raise MalformedHostError(category="missing_hostname")
    if split.port is None:
        return hostname
    default_port = 443 if split.scheme == "https" else 80
    if split.port == default_port:
        return hostname
    if ":" in hostname:
        return f"[{hostname}]:{split.port}"
    return f"{hostname}:{split.port}"


def _request_target(split: SplitResult) -> str:
    path = split.path or "/"
    if split.query:
        return f"{path}?{split.query}"
    return path


def coerce_transport_exception(exc: Exception) -> requests.exceptions.RequestException:
    if isinstance(exc, requests.exceptions.RequestException):
        return exc
    # urllib3 makes a refused or unreachable connection a subclass of its connect timeout.
    if isinstance(exc, urllib3.exceptions.NewConnectionError):
        return requests.exceptions.ConnectionError(str(exc))
    if isinstance(exc, urllib3.exceptions.TimeoutError):
        return requests.exceptions.Timeout(str(exc))
    if isinstance(exc, urllib3.exceptions.HTTPError):
        return requests.exceptions.ConnectionError(str(exc))
    if isinstance(exc, OSError):
        return requests.exceptions.ConnectionError(str(exc))
    return requests.exceptions.RequestException(str(exc))
