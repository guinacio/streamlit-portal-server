"""Reads which ports are open and whether other computers can reach them."""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable
from dataclasses import dataclass

import psutil

from ..core.types import Exposure


@dataclass(frozen=True, slots=True)
class Listener:
    port: int
    pid: int | None
    exposure: Exposure


def exposure_of(addresses: Iterable[str]) -> Exposure:
    """``network`` as soon as one listening address is not loopback."""
    found = [ipaddress.ip_address(a.partition("%")[0]) for a in addresses]
    if not found:
        return "unknown"
    return "local_only" if all(a.is_loopback for a in found) else "network"


def _connections() -> list[tuple[str, int, int | None]]:
    try:
        return [
            (c.laddr.ip, c.laddr.port, c.pid)
            for c in psutil.net_connections(kind="tcp")
            if c.status == psutil.CONN_LISTEN and c.laddr
        ]
    except psutil.AccessDenied:
        # macOS shows other processes only to root. Our own user's are enough here.
        found: list[tuple[str, int, int | None]] = []
        for process in psutil.process_iter():
            try:
                found += [
                    (c.laddr.ip, c.laddr.port, process.pid)
                    for c in process.net_connections(kind="tcp")
                    if c.status == psutil.CONN_LISTEN and c.laddr
                ]
            except psutil.Error:
                continue
        return found


def listeners() -> dict[int, Listener]:
    by_port: dict[int, list[tuple[str, int | None]]] = {}
    for ip, port, pid in _connections():
        by_port.setdefault(port, []).append((ip, pid))
    return {
        port: Listener(port, next((p for _, p in rows if p), None),
                       exposure_of(ip for ip, _ in rows))
        for port, rows in by_port.items()
    }


def process_name(pid: int | None) -> str:
    try:
        return psutil.Process(pid).name() if pid else ""
    except psutil.Error:
        return ""
