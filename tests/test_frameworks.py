"""Real, unmodified apps behind the gate, used through a real browser."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from browser import open_browser
from playwright.sync_api import Browser, Page, expect
from servers import RunningGate, answers, free_block, wait_for

from streamlit_portal.core import sessions, users
from streamlit_portal.watch.fingerprint import identify

pytestmark = pytest.mark.e2e
APPS = Path(__file__).parent / "apps"

COMMANDS = {
    "streamlit": lambda port: [
        "-m", "streamlit", "run", str(APPS / "streamlit_app.py"), "--server.address=127.0.0.1",
        f"--server.port={port}", "--server.headless=true", "--browser.gatherUsageStats=false",
    ],
    "gradio": lambda port: [str(APPS / "gradio_app.py"), str(port)],
    "marimo": lambda port: [
        "-m", "marimo", "run", str(APPS / "marimo_app.py"), "--host=127.0.0.1",
        f"--port={port}", "--headless", "--no-token",
    ],
}


@contextmanager
def running(framework: str) -> Iterator[int]:
    port = free_block(1)
    process = subprocess.Popen(
        [sys.executable, *COMMANDS[framework](port)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        wait_for(lambda: answers(port), 240, f"{framework} to start")
        yield port
    finally:
        process.terminate()
        process.wait(15)


@pytest.fixture(scope="module")
def browser() -> Iterator[Browser]:
    with open_browser() as found:
        yield found


def visit(browser: Browser, gate: RunningGate, port: int, framework: str) -> Page:
    app = gate.app(port, everyone=True, framework=framework)
    context = browser.new_context()
    context.add_cookies([{
        "name": "portal_session", "value": gate.token(gate.member()), "domain": "localhost",
        "path": "/", "httpOnly": True, "sameSite": "Lax",
    }])
    page = context.new_page()
    page.goto(gate.app_url(app))
    return page


def needs(package: str) -> pytest.MarkDecorator:
    return pytest.mark.skipif(
        importlib.util.find_spec(package) is None, reason=f"{package} is not installed"
    )


def test_streamlit(browser: Browser, gate: RunningGate) -> None:
    with running("streamlit") as port:
        assert identify(port) == ("streamlit", "")
        page = visit(browser, gate, port, "streamlit")
        expect(page.get_by_text("Plain Streamlit app")).to_be_visible(timeout=60_000)
        # A widget only answers when the WebSocket works.
        page.get_by_label("Your name").fill("Ana")
        page.get_by_label("Your name").press("Enter")
        expect(page.get_by_text("Hello Ana")).to_be_visible(timeout=20_000)
        # Uploads use HTTP with the app's own XSRF cookie.
        page.locator("input[type=file]").set_input_files(
            {"name": "a.bin", "mimeType": "application/octet-stream", "buffer": b"z" * 300_000}
        )
        expect(page.get_by_text("Received 300000 bytes")).to_be_visible(timeout=20_000)
        with page.expect_download() as download:
            page.get_by_role("button", name="Download").click()
        assert Path(download.value.path()).read_bytes() == b"x" * 5000


def test_streamlit_disconnects_when_access_ends(browser: Browser, gate: RunningGate) -> None:
    with running("streamlit") as port:
        page = visit(browser, gate, port, "streamlit")
        # The field loads after the heading. Without access it could not load any more.
        expect(page.get_by_label("Your name")).to_be_enabled(timeout=60_000)
        assert gate.gate is not None and gate.gate.connections._open
        user = users.by_username(gate.db, "maria")
        assert user is not None
        sessions.end_all(gate.db, gate.admin(), user.id)
        wait_for(lambda: not gate.gate.connections._open, 10, "the connection to close")
        # Streamlit turns its widgets off when the connection is gone.
        expect(page.get_by_label("Your name")).to_be_disabled(timeout=10_000)
        page.reload()
        expect(page.get_by_role("heading", name="Sign in")).to_be_visible()


@pytest.mark.frameworks
@needs("gradio")
def test_gradio(browser: Browser, gate: RunningGate) -> None:
    with running("gradio") as port:
        assert identify(port) == ("gradio", "Plain Gradio app")
        page = visit(browser, gate, port, "gradio")
        page.get_by_label("Your name").fill("Ana")
        page.get_by_role("button", name="Greet").click()
        expect(page.get_by_label("Answer")).to_have_value("Hello Ana, step 3", timeout=20_000)


@pytest.mark.frameworks
@needs("marimo")
def test_marimo(browser: Browser, gate: RunningGate) -> None:
    with running("marimo") as port:
        found = identify(port)
        assert found is not None and found[0] == "marimo"
        page = visit(browser, gate, port, "marimo")
        expect(page.get_by_text("Hello nobody")).to_be_visible(timeout=60_000)
        page.get_by_label("Your name").fill("Ana")
        page.get_by_label("Your name").press("Enter")
        expect(page.get_by_text("Hello Ana")).to_be_visible(timeout=20_000)
