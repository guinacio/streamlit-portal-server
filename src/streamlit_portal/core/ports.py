"""Which local ports may be put behind the gate.

An admin enters a port, never a host or a URL. The gate only ever connects to
loopback, and the checks here keep it away from itself and from services that do
not speak HTTP.
"""

from __future__ import annotations

import http.client
import socket
import threading
import time
from contextlib import suppress

from .errors import Invalid

LOOPBACK = ("127.0.0.1", "::1")
CHECK_AGENT = "streamlit-portal-check"  # so an app's own log can tell checks from people

# Well-known services that would do harm, or nothing useful, behind a web login.
REFUSED: dict[int, str] = {
    1433: "SQL Server",
    1521: "Oracle",
    2049: "NFS",
    2375: "Docker",
    2376: "Docker",
    2379: "etcd",
    3306: "MySQL",
    3389: "Remote Desktop",
    5432: "PostgreSQL",
    5672: "RabbitMQ",
    5900: "VNC",
    5985: "Windows Remote Management",
    5986: "Windows Remote Management",
    6379: "Redis",
    6443: "Kubernetes",
    8086: "InfluxDB",
    9042: "Cassandra",
    9092: "Kafka",
    9200: "Elasticsearch",
    10250: "Kubernetes",
    11211: "Memcached",
    27017: "MongoDB",
}


def check_target(port: int, own: set[int]) -> None:
    """Raise if this port may never be a target, whatever listens on it."""
    if not 1024 <= port <= 65535:
        raise Invalid("Use a port from 1024 to 65535.")
    if port in own:
        raise Invalid(f"Port {port} belongs to the portal itself.")
    if port in REFUSED:
        raise Invalid(f"Port {port} is normally {REFUSED[port]}, which is not a web app.")


def listening(port: int) -> bool:
    for host in LOOPBACK:
        try:
            with socket.create_connection((host, port), timeout=1):
                return True
        except OSError:
            continue
    return False


def get(port: int, path: str, *, timeout: float = 3, limit: int = 65536) -> tuple[int, str, bytes]:
    """One GET to a loopback port: status, content type and the start of the body.

    Redirects are not followed. Raises OSError or HTTPException when nothing there
    speaks HTTP. ``timeout`` covers the whole request, so a page that sends one byte
    at a time cannot hold a check. A body that is still coming then is cut short.
    """
    error: OSError | None = None
    for host in LOOPBACK:
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
        deadline = time.monotonic() + timeout
        stop: threading.Timer | None = None
        try:
            conn.connect()
            stop = threading.Timer(
                max(0.0, deadline - time.monotonic()), _hang_up, [conn.sock]
            )
            stop.daemon = True
            stop.start()
            headers = {"Accept": "text/html,*/*", "User-Agent": CHECK_AGENT}
            conn.request("GET", path, headers=headers)
            response = conn.getresponse()
            kind = response.headers.get("Content-Type", "").lower()
            return response.status, kind, _start_of(response, limit, deadline)
        except ConnectionRefusedError as refused:
            error = refused
        finally:
            if stop is not None:
                stop.cancel()
            conn.close()
    raise error or ConnectionRefusedError()


def _hang_up(sock: socket.socket) -> None:
    """Closing both directions wakes a read that is waiting in another thread."""
    with suppress(OSError):
        sock.shutdown(socket.SHUT_RDWR)


def _start_of(response: http.client.HTTPResponse, limit: int, deadline: float) -> bytes:
    body = b""
    while len(body) < limit:
        try:
            part = response.read1(limit - len(body))
        except (OSError, http.client.HTTPException):
            if time.monotonic() < deadline:
                raise
            break
        if not part:
            break
        body += part
    return body


def speaks_http(port: int) -> bool:
    try:
        get(port, "/", limit=0)
    except (OSError, http.client.HTTPException):
        return False
    return True
