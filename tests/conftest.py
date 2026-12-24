from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from servers import Recorder, RunningGate, serve

from streamlit_portal.core import users
from streamlit_portal.core.db import Database
from streamlit_portal.core.types import User


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "portal.db")
    database.migrate()
    yield database
    database.close()


@pytest.fixture
def admin(db: Database) -> User:
    return users.create_first_admin(db, "root-admin", "Ada Admin", "plum tractor violin 42")


@pytest.fixture
def recorder() -> Iterator[Recorder]:
    app = Recorder()
    with serve(app) as port:
        app.port = port
        yield app


@pytest.fixture
def ui() -> Iterator[Recorder]:
    """Stands in for the portal UI process."""
    app = Recorder()
    with serve(app) as port:
        app.port = port
        yield app


@pytest.fixture
def gate(tmp_path: Path, ui: Recorder) -> Iterator[RunningGate]:
    running = RunningGate(tmp_path / "data", ui.port)
    running.start()
    yield running
    running.stop()
