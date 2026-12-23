"""What the background checks saw listening on this machine."""

from __future__ import annotations

import time
from dataclasses import dataclass

from .access import require_admin
from .db import Database
from .types import Exposure, FoundApp, Framework, User


@dataclass(frozen=True, slots=True)
class Row:
    port: int
    framework: Framework | None
    title: str
    process_name: str
    exposure: Exposure


def replace(db: Database, rows: list[Row]) -> None:
    now = time.time()
    with db.write() as conn:
        conn.execute("DELETE FROM listeners")
        conn.executemany(
            "INSERT INTO listeners VALUES (?, ?, ?, ?, ?, ?)",
            [(r.port, r.framework, r.title, r.process_name, r.exposure, now) for r in rows],
        )


def new_apps(db: Database, actor: User) -> list[FoundApp]:
    """Web apps that are running but not in the portal, known frameworks first."""
    conn = db.connection()
    require_admin(conn, actor)
    rows = conn.execute(
        "SELECT * FROM listeners WHERE framework IS NOT NULL "
        "AND port NOT IN (SELECT target_port FROM apps) ORDER BY framework = 'web', port"
    )
    return [
        FoundApp(r["port"], r["framework"], r["title"], r["process_name"], r["exposure"])
        for r in rows
    ]


def exposures(db: Database, actor: User) -> dict[int, Exposure]:
    """Exposure by port, for every port seen in the last round."""
    conn = db.connection()
    require_admin(conn, actor)
    return {r["port"]: r["exposure"] for r in conn.execute("SELECT port, exposure FROM listeners")}
