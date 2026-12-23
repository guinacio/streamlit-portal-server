"""The gate itself: one ASGI app on the portal port and every app port."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import socket
import sqlite3
import sys
import time
from collections.abc import Iterator
from typing import Any

import h11
import uvicorn
from starlette.types import Receive, Send
from uvicorn.protocols.http.h11_impl import H11Protocol

from ..config import Config
from ..core import activity, apps, sessions, users
from ..core.access import can_open
from ..core.db import Database
from ..core.identity import HEADER, Identity, sign
from ..core.types import App, Session, User
from . import guard, ws
from .connections import Connections
from .headers import RawHeaders, Upstream, Visit, expire_session
from .http import HttpForwarder
from .loopback import Unreachable
from .pages import PATHS, Pages, login_url, notice
from .resolve import Place, Resolver, Scope, header

log = logging.getLogger("streamlit_portal")

OPEN_NOTED_EVERY = 600.0


class Gate:
    def __init__(self, config: Config, db: Database, ui_key: bytes, ui_port: int) -> None:
        self.config = config
        self.db = db
        self.ui_key = ui_key
        self.ui_port = ui_port
        self.setup_done = asyncio.Event()
        self.resolver = Resolver(config, db)
        self.pages = Pages(config, db, self.resolver, self.setup_done.set)
        self.connections = Connections(db)
        self.http = HttpForwarder()
        self._own_ports = {config.port, ui_port, *config.app_ports}
        self._opens: dict[tuple[int, int], float] = {}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            return
        try:
            await self._handle(scope, receive, send)
        except sqlite3.Error as error:
            # If access cannot be checked, nobody passes.
            log.error("Database error, request refused: %s", error)
            if scope["type"] == "websocket":
                await receive()
                await ws.deny(scope, send, 503)
            else:
                await send({"type": "http.response.start", "status": 503,
                            "headers": [(b"content-type", b"text/plain; charset=utf-8")]})
                await send({"type": "http.response.body",
                            "body": b"The portal cannot check your access right now."})

    async def _handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        place = self.resolver.resolve(scope)
        is_http = scope["type"] == "http"

        async def refuse(status: int, *page: Any, headers: RawHeaders | None = None) -> None:
            if not is_http:
                await receive()
                await ws.deny(scope, send, status, headers)
            else:
                answer = notice(place, status, *page)
                answer.raw_headers += headers or []
                await answer(scope, receive, send)

        if place.kind == "unknown_host":
            return await refuse(
                421, "Unknown address",
                "The portal does not answer to this name. An administrator can add it to "
                "hostnames in portal.toml.",
            )
        if is_http and scope["method"] in ("TRACE", "CONNECT"):
            return await refuse(405, "Not supported", "This method is not supported.")

        if is_http and {b"content-length", b"transfer-encoding"} <= {
            name for name, _ in scope["headers"]
        }:
            # Two lengths for one body. Nobody sends this by accident.
            return await refuse(400, "Bad request", "The request gives its length twice.")

        if is_http and place.kind == "portal" and self._is_page(scope["path"]):
            scope["portal.place"] = place
            return await self.pages(scope, receive, send)
        if not users.any_exist(self.db):
            if is_http and place.kind == "portal" and guard.is_navigation(scope):
                return await self._redirect(scope, receive, send, "/setup")
            return await refuse(503, "Not set up yet", "An administrator has to set up the portal.")

        admission = guard.admit(self.db, scope, place)
        reason = admission.decision.reason
        if place.kind == "empty" and reason not in ("bad_origin", "no_session"):
            return await refuse(404, "No app here", "No app uses this address.",
                                ("See your apps", place.address.portal + "/"))
        if reason == "bad_origin":
            return await refuse(403, "Request refused", "It came from another address.")
        if reason in ("no_session", "password_change"):
            path = scope["raw_path"].decode("latin-1")
            # Otherwise a planted cookie would come back after every new sign-in.
            clean = expire_session(place.address, path) if admission.conflict else []
            if not guard.is_navigation(scope):
                return await refuse(401, "Signed out", "Sign in to continue.", headers=clean)
            if scope["query_string"]:
                path += "?" + scope["query_string"].decode("latin-1")
            # For a page the user has to pass first, sign-in redirects on to it.
            return await self._redirect(scope, receive, send, login_url(place, path), clean)
        home = ("See your apps", place.address.portal + "/")
        if reason == "disabled":
            return await refuse(403, "This app is turned off",
                                "An administrator turned it off.", home)
        if reason != "ok" or admission.session is None or admission.user is None:
            return await refuse(403, "You cannot open this app",
                                "Your groups do not include it. Ask an administrator.", home)

        session, user = admission.session, admission.user
        if time.time() - session.last_seen_at > 60 and is_http:
            await asyncio.to_thread(sessions.touch, self.db, session)
        if place.app is None and scope["path"].startswith("/app/"):
            return await self._short_link(scope, receive, send, place, user)
        await self._forward(scope, receive, send, place, session, user)

    @staticmethod
    def _is_page(path: str) -> bool:
        return path in PATHS or path.startswith("/_gate/fonts/")

    @staticmethod
    async def _redirect(
        scope: Scope, receive: Receive, send: Send, url: str, headers: RawHeaders | None = None
    ) -> None:
        await send({"type": "http.response.start", "status": 303, "headers": [
            (b"location", url.encode("latin-1")),
            (b"cache-control", b"no-store"),
            (b"content-length", b"0"),
            *(headers or []),
        ]})
        await send({"type": "http.response.body", "body": b""})

    async def _short_link(
        self, scope: Scope, receive: Receive, send: Send, place: Place, user: User
    ) -> None:
        """/app/<slug> stays the same when an app moves to another port."""
        app = apps.by_slug(self.db, scope["path"].removeprefix("/app/").strip("/"))
        url = place.address.app(app) if app else None
        if app is None or url is None or not can_open(user, app).allowed:
            page = notice(place, 404, "No app here", "No app you can open has this name.",
                          ("See your apps", "/"))
            return await page(scope, receive, send)
        await self._redirect(scope, receive, send, url + "/")

    async def _forward(
        self, scope: Scope, receive: Receive, send: Send, place: Place, session: Session,
        user: User,
    ) -> None:
        app = place.app
        port = app.target_port if app else self.ui_port
        if app and port in self._own_ports:
            # Registration refuses these. This covers a port that changed hands since.
            page = notice(place, 502, "This app cannot be opened",
                          f"Port {port} belongs to the portal itself.")
            return await (ws.deny(scope, send, 502) if scope["type"] == "websocket"
                          else page(scope, receive, send))
        upstream = Upstream(port, app)
        visit = Visit(self.config.scheme, place.host, scope["client"][0])
        extra: tuple[tuple[str, str], ...] = ()
        if app is None:
            identity = Identity(session.id, visit.scheme, place.address.hostname)
            extra = ((HEADER, sign(self.ui_key, identity)),)

        with self.connections.track(session, app) as connection:
            if scope["type"] == "websocket":
                await ws.forward(scope, receive, send, upstream=upstream, visit=visit,
                                 connection=connection, user=user, extra=extra)
                return
            try:
                await self.http.forward(
                    scope, receive, send, upstream=upstream, visit=visit,
                    connection=connection, user=user, extra=extra,
                    on_response=lambda status, headers: self._note_open(
                        scope, status, headers, session, user, app
                    ),
                )
            except Unreachable:
                page = self._offline(place, app) if guard.is_navigation(scope) else notice(
                    place, 502, "Not answering", "The app is not answering.")
                await page(scope, receive, send)

    @staticmethod
    def _offline(place: Place, app: App | None) -> Any:
        if app is None:
            return notice(place, 503, "Starting", "The portal is starting. This page reloads "
                          "by itself.", refresh=2)
        return notice(place, 502, f"{app.name} is not running",
                      "This page tries again every 10 seconds.",
                      ("See your apps", place.address.portal + "/"), refresh=10)

    def _note_open(
        self, scope: Scope, status: int, headers: RawHeaders, session: Session, user: User,
        app: App | None,
    ) -> None:
        """Log that a person opened an app, once in ten minutes and not for every file."""
        if app is None or status >= 300 or not guard.is_navigation(scope):
            return
        if "text/html" not in (header(headers, b"content-type") or ""):
            return
        now = time.monotonic()
        key = (session.id, app.id)
        if now - self._opens.get(key, float("-inf")) < OPEN_NOTED_EVERY:
            return
        self._opens = {k: v for k, v in self._opens.items() if now - v < OPEN_NOTED_EVERY}
        self._opens[key] = now
        with self.db.write() as conn:
            activity.record(conn, "app_opened", user, app_id=app.id, detail=app.name)


# Listening


def bind(host: str, port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM)
    try:
        if sys.platform == "win32":
            # Without this, Windows lets another program take over the same port.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
        sock.set_inheritable(False)
    except OSError:
        sock.close()
        raise
    return sock


async def bind_patiently(host: str, port: int, seconds: float = 10) -> socket.socket:
    """Moving from loopback to the network, the old socket may need a moment to go."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            return bind(host, port)
        except OSError:
            if time.monotonic() > deadline:
                raise
            await asyncio.sleep(0.2)


class PromptProtocol(H11Protocol):
    """Closes connections that do not finish the header of a request. Uvicorn only
    limits the pause between two requests, so these would stay open for good."""

    HEADER_WITHIN = 10.0
    _late: asyncio.TimerHandle | None = None

    def connection_made(self, transport: asyncio.Transport) -> None:  # type: ignore[override]
        super().connection_made(transport)
        self._watch()

    def data_received(self, data: bytes) -> None:
        super().data_received(data)
        self._watch()

    def connection_lost(self, exc: Exception | None) -> None:
        self._stop_watching()
        super().connection_lost(exc)

    def _watch(self) -> None:
        if self.conn.their_state is not h11.IDLE:
            self._stop_watching()
        elif self._late is None:
            # Not started again with every byte, or one byte at a time would do.
            self._late = self.loop.call_later(self.HEADER_WITHIN, self.transport.abort)

    def _stop_watching(self) -> None:
        if self._late is not None:
            self._late.cancel()
            self._late = None


class GateServer(uvicorn.Server):
    def __init__(self, gate: Gate) -> None:
        config = gate.config
        super().__init__(uvicorn.Config(
            gate,
            lifespan="off",
            log_level="warning",
            access_log=False,
            # The gate is the first hop. Forwarding headers from outside are never believed.
            proxy_headers=False,
            server_header=False,
            date_header=False,
            http=PromptProtocol,
            ws="websockets-sansio",
            ws_max_size=ws.MAX_MESSAGE,
            timeout_graceful_shutdown=3,
            ssl_certfile=config.tls_cert or None,
            ssl_keyfile=config.tls_key or None,
        ))

    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        """Ctrl+C is handled once, by the command, for every part of the portal."""
        yield
