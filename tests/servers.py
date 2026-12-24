"""Helpers the tests share: free ports, a recording app, and the gate in a thread."""

from __future__ import annotations

import asyncio
import json
import random
import socket
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import uvicorn

from streamlit_portal.config import Config
from streamlit_portal.core import apps, sessions, settings, users
from streamlit_portal.core.db import Database
from streamlit_portal.core.ports import CHECK_AGENT
from streamlit_portal.core.types import App, User
from streamlit_portal.gate.server import Gate, GateServer, bind

PASSWORD = "plum tractor violin 42"


def free_block(size: int) -> int:
    """The first of ``size`` free ports in a row."""
    for _ in range(200):
        first = random.randint(20000, 45000)
        held = []
        try:
            for port in range(first, first + size):
                held.append(bind("127.0.0.1", port))
            return first
        except OSError:
            continue
        finally:
            for sock in held:
                sock.close()
    raise RuntimeError("No free ports")


def wait_for(check: Callable[[], Any], seconds: float = 30, what: str = "") -> Any:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if result := check():
            return result
        time.sleep(0.05)
    raise AssertionError(f"Timed out waiting for {what or check}")


def answers(port: int, path: str = "/") -> bool:
    try:
        httpx.get(f"http://127.0.0.1:{port}{path}", timeout=5, trust_env=False)
    except httpx.TransportError:
        return False
    return True


class Recorder:
    """A small web app that remembers everything that reached it."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.checks: list[dict[str, Any]] = []
        self.closed: list[int] = []
        self.port = 0

    @property
    def last(self) -> dict[str, Any]:
        return self.requests[-1]

    def headers(self, name: str) -> list[str]:
        return [v for k, v in self.last["headers"] if k == name]

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "lifespan":
            return
        is_check = (b"user-agent", CHECK_AGENT.encode()) in scope["headers"]
        (self.checks if is_check else self.requests).append({
            "type": scope["type"],
            "method": scope.get("method"),
            "path": scope["raw_path"].decode(),
            "query": scope["query_string"].decode(),
            "headers": [(k.decode("latin-1"), v.decode("latin-1")) for k, v in scope["headers"]],
        })
        if scope["type"] == "websocket":
            await self._websocket(scope, receive, send)
        else:
            await self._http(scope, receive, send)

    async def _http(self, scope: Any, receive: Any, send: Any) -> None:
        path = scope["path"]
        status, headers, chunks = 200, [(b"content-type", b"text/html")], [b"<p>hello</p>"]
        if path == "/upload":
            size, biggest, more = 0, 0, True
            while more:
                message = await receive()
                size += len(message.get("body", b""))
                biggest = max(biggest, len(message.get("body", b"")))
                more = message.get("more_body", False)
            chunks = [json.dumps({"size": size, "biggest": biggest}).encode()]
        elif path == "/events":
            await send({"type": "http.response.start", "status": 200,
                        "headers": [(b"content-type", b"text/event-stream")]})
            for number in range(10_000):
                await send({"type": "http.response.body", "body": b"data: %d\n\n" % number,
                            "more_body": True})
                await asyncio.sleep(0.05)
            return
        elif path == "/breaks":
            await send({"type": "http.response.start", "status": 200,
                        "headers": [(b"content-length", b"1000")]})
            await send({"type": "http.response.body", "body": b"part", "more_body": True})
            await asyncio.sleep(0.1)
            return
        elif path == "/cookies":
            headers += [
                (b"set-cookie", b"sid=abc; HttpOnly; Path=/; Domain=example.com"),
                (b"set-cookie", b"theme=dark; Path=/"),
                (b"set-cookie", b"portal_session=stolen; Path=/"),
                (b"set-cookie", b"=portal_session=stolen; Path=/"),
                (b"set-cookie", b"app99_sid=planted; Path=/"),
                (b"clear-site-data", b'"cookies"'),
            ]
        elif path == "/many-cookies":
            headers += [(b"set-cookie", b"n%d=1; Path=/" % n) for n in range(200)]
        elif path == "/redirect":
            status = 302
            headers.append((b"location", b"http://localhost:%d/there?a=1" % self.port))
        elif path == "/elsewhere":
            status = 302
            headers.append((b"location", b"http://169.254.169.254/latest/"))
        elif path == "/error":
            status = 500
        await send({"type": "http.response.start", "status": status, "headers": headers})
        for chunk in chunks:
            await send({"type": "http.response.body", "body": chunk, "more_body": True})
        await send({"type": "http.response.body", "body": b""})

    async def _websocket(self, scope: Any, receive: Any, send: Any) -> None:
        await receive()
        if scope["path"] == "/moved":
            await send({"type": "websocket.http.response.start", "status": 302,
                        "headers": [(b"location", b"/ws")]})
            await send({"type": "websocket.http.response.body", "body": b""})
            return
        if scope["path"] == "/refuse":
            await send({"type": "websocket.close"})
            return
        chosen = scope["subprotocols"][-1] if scope["subprotocols"] else None
        await send({"type": "websocket.accept", "subprotocol": chosen})
        if scope["path"].startswith("/close/"):
            code = int(scope["path"].removeprefix("/close/"))
            await send({"type": "websocket.close", "code": code, "reason": "done"})
            return
        while True:
            message = await receive()
            if message["type"] == "websocket.disconnect":
                self.closed.append(message["code"])
                return
            await send({k: v for k, v in message.items() if v is not None}
                       | {"type": "websocket.send"})


@contextmanager
def serve(app: Any, port: int | None = None) -> Iterator[int]:
    port = port or free_block(1)
    server = uvicorn.Server(uvicorn.Config(
        app, port=port, log_level="error", lifespan="off", ws="websockets-sansio",
        ws_max_size=2**26, timeout_graceful_shutdown=1,
    ))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    wait_for(lambda: server.started, what="test server")
    try:
        yield port
    finally:
        server.should_exit = True
        thread.join(10)


class RunningGate:
    """The real gate on real sockets, with short cuts to set up people and apps."""

    def __init__(self, data_dir: Path, ui_port: int, **options: Any) -> None:
        first = free_block(7)
        self.config = Config(
            data_dir, listen="127.0.0.1", port=first, first_app_port=first + 1,
            app_port_count=6, **options,
        )
        self.db = Database(self.config.database)
        self.db.migrate()
        own = {self.config.port, ui_port, *self.config.app_ports}
        settings.set_own_ports(self.db, own, self.config.app_ports)
        self.key = b"k" * 32
        self.ui_port = ui_port
        self.gate: Gate | None = None
        self._ready = threading.Event()
        self._thread = threading.Thread(target=lambda: asyncio.run(self._run()), daemon=True)

    async def _run(self) -> None:
        self.gate = Gate(self.config, self.db, self.key, self.ui_port)
        self._server = GateServer(self.gate)
        checking = asyncio.create_task(self.gate.connections.run())
        ports = [self.config.port, *self.config.app_ports]
        serving = asyncio.create_task(
            self._server.serve(sockets=[bind("127.0.0.1", p) for p in ports])
        )
        while not self._server.started:
            await asyncio.sleep(0.01)
        self._ready.set()
        await serving
        checking.cancel()
        await self.gate.http.close()

    def start(self) -> None:
        self._thread.start()
        assert self._ready.wait(20)

    def stop(self) -> None:
        self._server.should_exit = True
        self._thread.join(15)
        self.db.close()

    # People and apps

    def admin(self) -> User:
        found = users.by_username(self.db, "root-admin")
        return found or users.create_first_admin(self.db, "root-admin", "Ada Admin", PASSWORD)

    def member(self, username: str = "maria", groups: tuple[int, ...] = ()) -> User:
        user, _ = users.create(self.db, self.admin(), username=username, full_name="Maria Souza",
                               email="maria@example.com", group_ids=groups)
        with self.db.write() as conn:
            conn.execute("UPDATE users SET must_change_password = 0 WHERE id = ?", (user.id,))
        return users.get(self.db, user.id)  # type: ignore[return-value]

    def app(self, port: int, name: str = "Sales", **options: Any) -> App:
        return apps.create(self.db, self.admin(), name=name, target_port=port, **options)

    def change(self, app: App, **changes: Any) -> App:
        values = {
            n: getattr(app, n) for n in (
                "name", "target_port", "framework", "description", "category", "image",
                "everyone", "group_ids", "pass_identity", "preserve_host", "enabled",
            )
        }
        return apps.update(self.db, self.admin(), app.id, **(values | changes))

    def token(self, user: User) -> str:
        return sessions.start(self.db, checked(self.db, user), "127.0.0.1")

    # Requests

    @property
    def url(self) -> str:
        return f"http://localhost:{self.config.port}"

    def app_url(self, app: App) -> str:
        return f"http://localhost:{app.public_port}"

    def client(self, token: str | None = None, **options: Any) -> httpx.Client:
        headers = {"cookie": f"portal_session={token}"} if token else {}
        return httpx.Client(headers=headers, trust_env=False, timeout=15, **options)


def checked(db: Database, user: User) -> users.Checked:
    """As if this user had just typed the right password."""
    row = db.connection().execute(
        "SELECT password_hash FROM users WHERE id = ?", (user.id,)
    ).fetchone()
    return users.Checked(user, row["password_hash"])


def is_open(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket() as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((host, port)) == 0
