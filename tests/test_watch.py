"""Discovery, health and the warning about apps that can be reached around the login."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from socket import create_server
from typing import Any

import pytest
from servers import Recorder, free_block, serve

from streamlit_portal import run
from streamlit_portal.config import Config
from streamlit_portal.core import apps, found, health, ports, settings
from streamlit_portal.core.db import Database
from streamlit_portal.core.types import User
from streamlit_portal.ui import parts
from streamlit_portal.watch import discovery, exposure
from streamlit_portal.watch.fingerprint import identify
from streamlit_portal.watch.health import check_all


def site(pages: dict[str, tuple[str, str]], seen: list[str] | None = None) -> Any:
    """An app that serves fixed pages: path -> (content type, body)."""
    async def app(scope: Any, receive: Any, send: Any) -> None:
        if seen is not None:
            seen.append(scope["path"])
        kind, body = pages.get(scope["path"], ("text/plain", ""))
        status = 200 if scope["path"] in pages else 404
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", kind.encode())]})
        await send({"type": "http.response.body", "body": body.encode()})

    return app


@pytest.mark.parametrize(("pages", "expected"), [
    ({"/": ("text/html", "<title>Streamlit</title>"), "/_stcore/health": ("text/plain", "ok")},
     ("streamlit", "")),
    ({"/": ("text/html", "<title>x</title>"),
      "/config": ("application/json", json.dumps({"version": "6", "components": [],
                                                  "title": "Triage"}))},
     ("gradio", "Triage")),
    ({"/": ("text/html", "<marimo-app>"),
      "/health": ("application/json", '{"status":"healthy"}')}, ("marimo", "")),
    ({"/": ("text/html", "<TITLE>\n Tom &amp; Ana\u0007 </TITLE>")}, ("web", "Tom & Ana")),
    ({"/": ("application/json", "{}")}, None),
])
def test_identify(pages: dict[str, tuple[str, str]], expected: object) -> None:
    with serve(site(pages)) as port:
        assert identify(port) == expected


def test_identify_nothing() -> None:
    assert identify(free_block(1)) is None


@pytest.mark.parametrize(("addresses", "expected"), [
    (["127.0.0.1"], "local_only"), (["127.0.0.1", "::1"], "local_only"),
    (["127.0.0.5"], "local_only"), (["0.0.0.0"], "network"), (["::"], "network"),
    (["127.0.0.1", "192.168.1.50"], "network"), (["fe80::1%12"], "network"), ([], "unknown"),
])
def test_exposure_of(addresses: list[str], expected: str) -> None:
    assert exposure.exposure_of(addresses) == expected


def test_exposure_is_read_from_the_system(recorder: Recorder) -> None:
    seen = exposure.listeners()[recorder.port]
    assert seen.exposure == "local_only"
    assert "python" in exposure.process_name(seen.pid).lower()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows may ask about the firewall")
def test_a_port_open_to_the_network_is_noticed() -> None:
    from streamlit_portal.gate.server import bind

    with bind("0.0.0.0", 0) as sock:
        sock.listen()
        assert exposure.listeners()[sock.getsockname()[1]].exposure == "network"


def test_discovery_and_the_warning(
    db: Database, admin: User, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []
    with serve(site({"/": ("text/html", "<title>New one</title>")}, seen)) as port:
        app = apps.create(db, admin, name="Known", target_port=recorder.port)
        monkeypatch.setattr(exposure, "_connections", lambda: [
            ("0.0.0.0", recorder.port, 1), ("127.0.0.1", port, 2),
            ("127.0.0.1", 5432, 3), ("127.0.0.1", 8500, 4), ("127.0.0.1", 40404, 5),
        ])
        settings.set_own_ports(db, {8500}, [])
        looking = discovery.Discovery(db, {port, 5432, 8500})
        looking.run()
        asked = len(seen)
        looking.run()

        [new] = found.new_apps(db, admin)
        assert (new.port, new.framework, new.title) == (port, "web", "New one")
        assert len(seen) == asked  # each program is asked once
        exposures = found.exposures(db, admin)
        # Refused, own and out-of-range ports are not even looked at.
        assert exposures == {recorder.port: "network", port: "local_only"}
        assert parts.exposed(app, exposures)


def test_the_fix_names_loopback_and_the_port() -> None:
    for framework in ("streamlit", "gradio", "marimo"):
        text = parts.fix(framework, 7861)[1]  # type: ignore[arg-type]
        assert "127.0.0.1" in text and "7861" in text


def test_health_states(db: Database, admin: User, recorder: Recorder) -> None:
    apps.create(db, admin, name="Fine", target_port=recorder.port)
    apps.create(db, admin, name="Gone", target_port=free_block(1))
    check_all(db)
    states = {a.name: health.current(db)[a.id].state for a in apps.every(db)}
    assert states == {"Fine": "running", "Gone": "offline"}


@contextmanager
def dripping(start: bytes) -> Iterator[int]:
    """Sends ``start``, then one byte every tenth of a second, and never ends."""
    done = threading.Event()

    def drip(conn: Any) -> None:
        with conn:
            try:
                conn.sendall(start)
                while not done.wait(0.1):
                    conn.sendall(b"x")
            except OSError:
                pass

    def accept(server: Any) -> None:
        while not done.is_set():
            try:
                conn, _ = server.accept()
            except OSError:
                return
            threading.Thread(target=drip, args=(conn,), daemon=True).start()

    with create_server(("127.0.0.1", 0)) as server:
        threading.Thread(target=accept, args=(server,), daemon=True).start()
        try:
            yield server.getsockname()[1]
        finally:
            done.set()


def test_a_check_ends_although_the_page_does_not() -> None:
    with dripping(b"HTTP/1.1 200 OK\r\nX-Slow: ") as port:
        started = time.monotonic()
        with pytest.raises((OSError, ports.http.client.HTTPException)):
            ports.get(port, "/", timeout=1)
        assert time.monotonic() - started < 3
    with dripping(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\nabc") as port:
        started = time.monotonic()
        status, kind, body = ports.get(port, "/", timeout=1)
        assert time.monotonic() - started < 3
        assert (status, kind) == (200, "text/event-stream") and body.startswith(b"abc")
        # An endless page still counts as a running web app.
        assert ports.speaks_http(port)


def test_a_page_of_opening_tags_does_not_hold_the_gate() -> None:
    for page in ("<title>" * 9000, "<title" * 10000, "<title " * 9000):
        with serve(site({"/": ("text/html", page)})) as port:
            started = time.monotonic()
            assert identify(port) == ("web", "")
            assert time.monotonic() - started < 1.5


def test_a_hostile_page_does_not_stop_the_checks(
    db: Database, admin: User, recorder: Recorder, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    nested = {"/": ("text/html", ""), "/config": ("application/json", "[" * 200_000)}
    with serve(site(nested)) as hostile, dripping(b"HTTP/1.1 200 OK\r\nX: ") as slow:
        for name, port in (("Hostile", hostile), ("Fine", recorder.port)):
            apps.create(db, admin, name=name, target_port=port)
        with db.write() as conn:  # it answered when it was added
            conn.execute("UPDATE apps SET target_port = ? WHERE name = 'Hostile'", (slow,))
        monkeypatch.setattr(exposure, "_connections", lambda: [
            ("127.0.0.1", hostile, 1), ("0.0.0.0", recorder.port, 2),
        ])
        broken: list[int] = []

        def prune(*args: object) -> None:
            broken.append(1)
            raise RecursionError("a job may fail in any way")

        monkeypatch.setattr(run.activity, "prune", prune)
        config = Config(tmp_path, scan_ports=str(hostile))

        async def watch() -> None:
            task = asyncio.create_task(run._background(db, config))
            fine = next(a for a in apps.every(db) if a.name == "Fine")
            try:
                async with asyncio.timeout(40):
                    while not broken or fine.id not in health.current(db):
                        await asyncio.sleep(0.1)
                await asyncio.sleep(1.5)
                assert not task.done()
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            assert health.current(db)[fine.id].state == "running"

        asyncio.run(watch())
        assert found.exposures(db, admin)[recorder.port] == "network"


def test_history_keeps_the_worst_of_each_half_hour(db: Database, admin: User) -> None:
    app = apps.create(db, admin, name="A", target_port=2001)
    now = 1_000_000 * health.BUCKET + 10.0
    health.record(db, app.id, "running", 100, now - health.BUCKET)
    health.record(db, app.id, "running", 100, now)
    health.record(db, app.id, "offline", None, now + 60)
    health.record(db, app.id, "running", 300, now + 120)
    steps = health.history(db, now)[app.id]
    assert len(steps) == 48
    assert [(s.state, s.latency_ms) for s in steps[-3:]] == [
        ("unknown", None), ("running", 100), ("offline", 200),
    ]
    current = health.current(db)[app.id]
    assert (current.state, current.since) == ("running", now + 120)
    # A day later the old steps are gone.
    health.record(db, app.id, "running", 100, now + 49 * health.BUCKET)
    rows = db.connection().execute("SELECT COUNT(*) FROM health_history").fetchone()[0]
    assert rows == 2 or rows == 1


def test_text_from_people_is_escaped(db: Database, admin: User) -> None:
    app = apps.create(db, admin, name="<img src=x onerror=1>", target_port=2001,
                      description="<script>", category="<b>")
    for text in (parts.card_text(app, "running"), parts.app_row(app, None, [])):
        assert "<script>" not in text and "<img src=x" not in text and "<b>&lt;b" not in text
