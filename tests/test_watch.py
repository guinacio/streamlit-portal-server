"""Discovery, health and the warning about apps that can be reached around the login."""

from __future__ import annotations

import json
import sys
from typing import Any

import pytest
from servers import Recorder, free_block, serve

from streamlit_portal.core import apps, found, health, settings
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
