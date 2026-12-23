"""Finds which loopback address an app listens on, 127.0.0.1 or ::1.

Windows takes two seconds to refuse a connection, so both are tried at once and the
answer is remembered until it stops working.
"""

from __future__ import annotations

import asyncio

from ..core.ports import LOOPBACK

_known: dict[int, str] = {}


class Unreachable(Exception):
    """The app did not accept the connection, or broke off before answering."""


async def _try(host: str, port: int) -> str:
    async with asyncio.timeout(5):
        _, writer = await asyncio.open_connection(host, port)
    writer.close()
    return host


async def find(port: int) -> str:
    if host := _known.get(port):
        return host
    tries = [asyncio.create_task(_try(host, port)) for host in LOOPBACK]
    try:
        for finished in asyncio.as_completed(tries):
            try:
                _known[port] = await finished
                return _known[port]
            except (OSError, TimeoutError):
                continue
    finally:
        for task in tries:
            task.cancel()
        await asyncio.gather(*tries, return_exceptions=True)
    raise Unreachable


def forget(port: int) -> None:
    _known.pop(port, None)
