"""Forwards HTTP. Bodies are streamed both ways and never held in memory."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import Any

import httpx
from starlette.types import Receive, Send

from . import loopback
from .connections import Connection
from .headers import RawHeaders, Upstream, Visit, request_headers, response_headers
from .loopback import Unreachable
from .resolve import Scope


class _Incoming:
    """The browser's side: its body, then the moment it goes away."""

    def __init__(self, scope: Scope, receive: Receive) -> None:
        names = {k for k, _ in scope["headers"]}
        self.has_body = b"content-length" in names or b"transfer-encoding" in names
        self._receive = receive
        self._finished = asyncio.Event()
        if not self.has_body:
            self._finished.set()

    async def body(self) -> AsyncIterator[bytes]:
        while True:
            message = await self._receive()
            if message["type"] == "http.disconnect":
                raise ConnectionResetError("The browser went away.")
            if message.get("body"):
                yield message["body"]
            if not message.get("more_body"):
                self._finished.set()
                return

    async def gone(self) -> None:
        await self._finished.wait()
        while (await self._receive())["type"] != "http.disconnect":
            pass


class HttpForwarder:
    def __init__(self) -> None:
        self._client = httpx.AsyncClient(
            trust_env=False,  # never send local traffic to a proxy named in the environment
            follow_redirects=False,
            # Cookies belong to the browser. The client would keep every one it sees.
            cookies=CookieJar(DefaultCookiePolicy(allowed_domains=[])),
            timeout=httpx.Timeout(None, connect=5),
            limits=httpx.Limits(
                max_connections=None, max_keepalive_connections=20, keepalive_expiry=2
            ),
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def _open(
        self, scope: Scope, headers: RawHeaders, incoming: _Incoming, port: int
    ) -> httpx.Response:
        target: bytes = scope["raw_path"] or b"/"
        if scope["query_string"]:
            target += b"?" + scope["query_string"]
        # A refused connection has not used the body yet, so trying again is safe. So is
        # repeating a read when a kept connection had closed in the meantime.
        repeatable = not incoming.has_body and scope["method"] in ("GET", "HEAD")
        error: Exception | None = None
        for _ in range(2):
            host = await loopback.find(port)
            request = httpx.Request(
                scope["method"],
                httpx.URL(scheme="http", host=host, port=port),
                headers=headers,
                content=incoming.body() if incoming.has_body else None,
                extensions={"target": target, "timeout": self._client.timeout.as_dict()},
            )
            try:
                return await self._client.send(request, stream=True)
            except (httpx.ConnectError, httpx.ConnectTimeout) as failed:
                loopback.forget(port)
                error = failed
            except httpx.TransportError as failed:
                error = failed
                if not repeatable:
                    break
        raise Unreachable from error

    async def forward(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
        *,
        upstream: Upstream,
        visit: Visit,
        connection: Connection,
        user: Any = None,
        extra: tuple[tuple[str, str], ...] = (),
        on_response: Callable[[int, RawHeaders], None] = lambda status, headers: None,
    ) -> None:
        """Raises ``Unreachable`` when nothing was sent to the browser yet."""
        incoming = _Incoming(scope, receive)
        headers, host, origin = request_headers(scope["headers"], upstream, visit, user, extra)
        headers.append((b"host", host.encode("latin-1")))
        if origin:
            headers.append((b"origin", origin.encode("latin-1")))

        async def exchange() -> None:
            response = await self._open(scope, headers, incoming, upstream.port)
            try:
                answer = response_headers(response.headers.raw, upstream, visit)
                on_response(response.status_code, answer)
                await send({
                    "type": "http.response.start",
                    "status": response.status_code,
                    "headers": answer,
                })
                try:
                    async for chunk in response.aiter_raw():
                        await send(
                            {"type": "http.response.body", "body": chunk, "more_body": True}
                        )
                except httpx.TransportError:
                    # The app broke off. Leaving the response unfinished makes the server
                    # close the connection, so the browser can tell it is incomplete.
                    return
                await send({"type": "http.response.body", "body": b"", "more_body": False})
            finally:
                await response.aclose()

        work = asyncio.create_task(exchange())
        stops = [
            asyncio.create_task(incoming.gone()),
            asyncio.create_task(connection.revoked.wait()),
        ]
        try:
            await asyncio.wait([work, *stops], return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in (work, *stops):
                if not task.done():
                    task.cancel()
            results = await asyncio.gather(work, *stops, return_exceptions=True)
        failure = results[0]
        if isinstance(failure, Exception) and not isinstance(failure, ConnectionResetError):
            raise failure
