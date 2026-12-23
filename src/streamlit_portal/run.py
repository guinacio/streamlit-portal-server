"""Puts the parts together: gate, UI process and background checks."""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import socket
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import fields
from typing import Any

from .config import PREFIX, Config
from .core import activity, apps, settings, users
from .core.db import Database
from .core.errors import Invalid
from .gate.server import Gate, GateServer, bind, bind_patiently
from .watch.discovery import Discovery
from .watch.health import check_all

log = logging.getLogger("streamlit_portal")

HEALTH_EVERY = 30.0
DISCOVERY_EVERY = 15.0

type Say = Callable[[str], None]


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


class UiProcess:
    """The Streamlit UI on a private loopback port, started again if it stops."""

    def __init__(self, config: Config, key: bytes, port: int) -> None:
        self.port = port
        self._environment = {
            k: v for k, v in os.environ.items() if not k.startswith("STREAMLIT_")
        }
        for field in fields(Config):
            self._environment[PREFIX + field.name.upper()] = str(getattr(config, field.name))
        # Only programs of the same user can read this, and they could read the database too.
        self._environment[PREFIX + "UI_KEY"] = key.hex()
        self._process: subprocess.Popen[bytes] | None = None

    def start(self) -> None:
        self._process = subprocess.Popen(
            [sys.executable, "-m", "streamlit_portal.ui", str(self.port), str(os.getpid())],
            env=self._environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
        )

    async def watch(self) -> None:
        wait = 1.0
        while True:
            started = time.monotonic()
            while self._process is not None and self._process.poll() is None:
                await asyncio.sleep(1)
            wait = 1.0 if time.monotonic() - started > 60 else min(wait * 2, 30)
            log.warning("The portal UI stopped. Starting it again.")
            await asyncio.sleep(wait)
            self.start()

    def stop(self) -> None:
        if self._process is None or self._process.poll() is not None:
            return
        self._process.terminate()
        try:
            self._process.wait(5)
        except subprocess.TimeoutExpired:
            self._process.kill()


async def _background(db: Database, config: Config) -> None:
    """Every job runs on its own clock. One that fails is logged and tried again next
    time, and never stops the others: the exposure warning depends on them."""
    discovery = Discovery(db, config.scan_range())
    jobs: list[tuple[Callable[[], None], float]] = [
        (discovery.run, DISCOVERY_EVERY),
        (lambda: check_all(db), HEALTH_EVERY),
        (lambda: activity.prune(db, settings.load(db).activity_days), 3600.0),
    ]
    due = [0.0] * len(jobs)
    answered = 0.0
    while True:
        try:
            asked = settings.check_requested_at(db)
        except sqlite3.Error:
            asked = answered
        if asked > answered:
            answered, due[0], due[1] = asked, 0.0, 0.0
        for number, (job, every) in enumerate(jobs):
            if time.monotonic() < due[number]:
                continue
            try:
                await asyncio.to_thread(job)
            except Exception as error:
                log.warning("Background check failed: %s: %s", type(error).__name__, error)
            due[number] = time.monotonic() + every
        await asyncio.sleep(1)


def _bind_pool(host: str, ports: list[int], say: Say) -> list[socket.socket]:
    sockets = []
    for port in ports:
        try:
            sockets.append(bind(host, port))
        except OSError:
            say(f"Port {port} is used by another program, so no app will get it.")
    if ports and not sockets:
        raise Invalid("None of the app ports is free. Change first_app_port in portal.toml.")
    return sockets


def _quiet_resets(loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
    """Browsers drop connections all the time. On Windows asyncio reports each one."""
    if not isinstance(context.get("exception"), ConnectionResetError):
        loop.default_exception_handler(context)


async def run(config: Config, say: Say) -> None:
    asyncio.get_running_loop().set_exception_handler(_quiet_resets)
    db = Database(config.database)
    db.migrate()
    config.images.mkdir(exist_ok=True)
    key = secrets.token_bytes(32)
    ui_port = free_port()
    settings.set_own_ports(db, {config.port, ui_port, *config.app_ports}, [])
    gate = Gate(config, db, key, ui_port)
    ui = UiProcess(config, key, ui_port)
    tasks: list[asyncio.Task[None]] = []
    try:
        if not users.any_exist(db):
            await _run_setup(gate, config, say)
        try:
            sockets = [await bind_patiently(config.listen, config.port)]
        except OSError as error:
            raise Invalid(
                f"Cannot listen on {config.listen}:{config.port}. Is another program using "
                f"it? ({error.strerror})"
            ) from None
        pool = _bind_pool(config.listen, config.app_ports, say)
        settings.set_own_ports(
            db, {config.port, ui_port, *config.app_ports}, [s.getsockname()[1] for s in pool]
        )
        apps.assign_missing_ports(db)
        ui.start()
        tasks = [
            asyncio.create_task(ui.watch()),
            asyncio.create_task(gate.connections.run()),
            asyncio.create_task(_background(db, config)),
        ]
        _announce(config, say)
        await GateServer(gate).serve(sockets=[*sockets, *pool])
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await gate.http.close()
        ui.stop()
        db.close()


async def _run_setup(gate: Gate, config: Config, say: Say) -> None:
    """Loopback only, and only the setup page, until the first administrator exists."""
    try:
        sock = bind("127.0.0.1", config.port)
    except OSError as error:
        raise Invalid(
            f"Port {config.port} is used by another program. Choose another with --port. "
            f"({error.strerror})"
        ) from None
    say(f"Open {config.scheme}://localhost:{config.port} on this computer to set up the portal.")
    say(f"Setup code: {gate.pages.setup_code}")
    server = GateServer(gate)
    serving = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        await gate.setup_done.wait()
        await asyncio.sleep(0.3)  # let the confirmation page reach the browser
    finally:
        server.should_exit = True
        await serving


def own_address() -> str:
    """This machine's address on the network. Connecting a UDP socket sends nothing."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            sock.connect(("192.0.2.1", 9))
            address: str = sock.getsockname()[0]
            return address
        except OSError:
            return "localhost"


def _announce(config: Config, say: Say) -> None:
    host = config.base_domain or ("localhost" if config.loopback_only else own_address())
    say(f"The portal is at {config.scheme}://{host}:{config.port}")
    if not config.loopback_only:
        if config.app_ports:
            say(f"Apps use ports {config.app_ports[0]} to {config.app_ports[-1]}.")
        if not config.tls_cert:
            say("Warning: no TLS certificate is set, so passwords cross the network unencrypted.")
