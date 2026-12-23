"""Which local ports may be put behind the gate.

An admin enters a port, never a host or a URL. The gate only ever connects to
loopback, and the checks here keep it away from itself and from services that do
not speak HTTP.
"""

from __future__ import annotations

import http.client
import socket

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
    speaks HTTP.
    """
    error: OSError | None = None
    for host in LOOPBACK:
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
        try:
            headers = {"Accept": "text/html,*/*", "User-Agent": CHECK_AGENT}
            conn.request("GET", path, headers=headers)
            response = conn.getresponse()
            kind = response.headers.get("Content-Type", "").lower()
            return response.status, kind, response.read(limit)
        except ConnectionRefusedError as refused:
            error = refused
        finally:
            conn.close()
    raise error or ConnectionRefusedError()


def speaks_http(port: int) -> bool:
    try:
        get(port, "/")
    except (OSError, http.client.HTTPException):
        return False
    return True
