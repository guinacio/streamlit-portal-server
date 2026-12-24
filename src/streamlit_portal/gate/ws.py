"""Forwards WebSockets: text, binary, subprotocols and close codes."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Any

from starlette.types import Receive, Send
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import (
    ConnectionClosed,
    InvalidHandshake,
    InvalidStatus,
    InvalidURI,
)
from websockets.typing import Origin, Subprotocol

from . import loopback
from .connections import Connection
from .headers import RawHeaders, Upstream, Visit, request_headers
from .loopback import Unreachable
from .resolve import Scope

# Streamlit sends whole uploads and data frames as single messages of up to 200 MB.
MAX_MESSAGE = 256 * 1024 * 1024
REVOKED = 1008  # "policy violation"

_HANDSHAKE = {
    "sec-websocket-key", "sec-websocket-version", "sec-websocket-extensions",
    "sec-websocket-protocol", "sec-websocket-accept",
}


class _Connect(connect):
    """Redirects are not followed, as with HTTP."""

    def process_redirect(self, exc: Exception) -> Exception | str:
        return exc


async def deny(
    scope: Scope, send: Send, status: int, headers: RawHeaders | None = None
) -> None:
    """Refuse a WebSocket before it opens, with a status where the server supports it."""
    if "websocket.http.response" in scope.get("extensions", {}):
        await send({
            "type": "websocket.http.response.start",
            "status": status,
            "headers": [(b"content-length", b"0"), *(headers or [])],
        })
        await send({"type": "websocket.http.response.body", "body": b""})
    else:
        await send({"type": "websocket.close", "code": REVOKED})


def _sendable(code: int | None) -> int:
    """1005 and 1006 only describe a missing code and may not be sent."""
    if code is None or code == 1005:
        return 1000
    if code == 1006 or code == 1015 or not 1000 <= code <= 4999:
        return 1011
    return code


async def _connect(
    scope: Scope, upstream: Upstream, visit: Visit, user: Any, extra: tuple[tuple[str, str], ...]
) -> ClientConnection:
    headers, host, origin = request_headers(scope["headers"], upstream, visit, user, extra)
    path = (scope["raw_path"] or b"/").decode("latin-1")
    if scope["query_string"]:
        path += "?" + scope["query_string"].decode("latin-1")
    address = await loopback.find(upstream.port)
    try:
        return await _Connect(
            f"ws://{host}{path}",
            host=address,
            port=upstream.port,
            origin=Origin(origin) if origin else None,
            subprotocols=[Subprotocol(p) for p in scope["subprotocols"]] or None,
            additional_headers=[
                (k.decode("latin-1"), v.decode("latin-1"))
                for k, v in headers
                if k.decode("latin-1") not in _HANDSHAKE
            ],
            user_agent_header=None,
            compression=None,
            proxy=None,
            max_size=MAX_MESSAGE,
            open_timeout=10,
            close_timeout=2,
            ping_interval=None,
        )
    except InvalidStatus:
        raise
    except (OSError, TimeoutError, InvalidHandshake) as failed:
        loopback.forget(upstream.port)
        raise Unreachable from failed


async def forward(
    scope: Scope,
    receive: Receive,
    send: Send,
    *,
    upstream: Upstream,
    visit: Visit,
    connection: Connection,
    user: Any = None,
    extra: tuple[tuple[str, str], ...] = (),
) -> None:
    await receive()  # websocket.connect
    if not (scope["raw_path"] or b"/").startswith(b"/"):
        # Joined to the host, "@other/x" would turn the host into a username.
        return await deny(scope, send, 400)
    try:
        app = await _connect(scope, upstream, visit, user, extra)
    except InvalidStatus as refused:
        status = refused.response.status_code
        return await deny(scope, send, status if status >= 400 else 502)
    except InvalidURI:
        return await deny(scope, send, 400)
    except Unreachable:
        return await deny(scope, send, 502)

    async def from_browser() -> tuple[int, str]:
        while True:
            message = await receive()
            if message["type"] == "websocket.disconnect":
                return _sendable(message.get("code")), message.get("reason") or ""
            connection.used()
            text = message.get("text")
            await app.send(text if text is not None else message["bytes"])

    async def from_app() -> None:
        async for message in app:
            if isinstance(message, str):
                await send({"type": "websocket.send", "text": message})
            else:
                await send({"type": "websocket.send", "bytes": message})

    async def close_browser(code: int, reason: str) -> None:
        # The browser may have gone in the meantime.
        with suppress(RuntimeError, OSError):
            await send({"type": "websocket.close", "code": code, "reason": reason})

    try:
        await send({"type": "websocket.accept", "subprotocol": app.subprotocol})
        inward = asyncio.create_task(from_browser())
        outward = asyncio.create_task(from_app())
        revoked = asyncio.create_task(connection.revoked.wait())
        tasks = (inward, outward, revoked)
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

        if connection.revoked.is_set():
            await close_browser(REVOKED, "Access ended")
            await app.close(1001)
        elif not inward.cancelled() and inward.exception() is None:
            code, reason = inward.result()
            await app.close(code, reason)
        else:
            failure = None if outward.cancelled() else outward.exception()
            closed = failure if isinstance(failure, ConnectionClosed) else None
            frame = closed.rcvd if closed else app.protocol.close_rcvd
            await close_browser(_sendable(frame.code if frame else 1006),
                                frame.reason if frame else "")
    finally:
        await app.close()
