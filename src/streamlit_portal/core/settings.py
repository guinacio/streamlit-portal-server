"""Settings an admin can change while the portal runs, and small notes the two
processes leave for each other."""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, fields

from . import activity
from .access import require_admin
from .db import Database
from .errors import Invalid
from .types import User


@dataclass(frozen=True, slots=True)
class Settings:
    session_idle_hours: int = 12
    session_max_days: int = 7
    slow_ms: int = 1000
    activity_days: int = 90


LIMITS: dict[str, tuple[int, int]] = {
    "session_idle_hours": (1, 168),
    "session_max_days": (1, 90),
    "slow_ms": (100, 10_000),
    "activity_days": (1, 3650),
}


def _get(db: Database, name: str) -> object | None:
    row = db.connection().execute(
        "SELECT value FROM settings WHERE name = ?", (name,)
    ).fetchone()
    return json.loads(row["value"]) if row else None


def _put(db: Database, name: str, value: object) -> None:
    with db.write() as conn:
        conn.execute(
            "INSERT INTO settings (name, value) VALUES (?, ?) "
            "ON CONFLICT (name) DO UPDATE SET value = excluded.value",
            (name, json.dumps(value)),
        )


def load(db: Database) -> Settings:
    stored = _get(db, "admin")
    if not isinstance(stored, dict):
        return Settings()
    known = {f.name for f in fields(Settings)}
    return Settings(**{k: int(v) for k, v in stored.items() if k in known})


def save(db: Database, actor: User, settings: Settings) -> None:
    for name, (low, high) in LIMITS.items():
        if not low <= getattr(settings, name) <= high:
            raise Invalid(f"{name.replace('_', ' ')} must be between {low} and {high}.")
    with db.write() as conn:
        require_admin(conn, actor)
        _put(db, "admin", asdict(settings))
        activity.record(conn, "settings_changed", actor)


# Notes from the gate to the UI and core: the ports this portal itself uses.


def set_own_ports(db: Database, own: set[int], app_ports: list[int]) -> None:
    """``own`` may never be a target. ``app_ports`` are the public ones that opened."""
    _put(db, "own_ports", sorted(own))
    _put(db, "app_ports", app_ports)


def _ports(db: Database, name: str) -> list[int]:
    stored = _get(db, name)
    return [int(p) for p in stored] if isinstance(stored, list) else []


def own_ports(db: Database) -> set[int]:
    return set(_ports(db, "own_ports"))


def app_ports(db: Database) -> list[int]:
    return _ports(db, "app_ports")


def note_released_port(db: Database, port: int) -> None:
    """Remember when an app gave its public port back, so it is not reused at once."""
    _put(db, "released_ports", released_ports(db) | {str(port): time.time()})


def released_ports(db: Database) -> dict[str, float]:
    stored = _get(db, "released_ports")
    return stored if isinstance(stored, dict) else {}


# A note from the UI to the background checks: look again now.


def request_check(db: Database) -> None:
    _put(db, "check_requested_at", time.time())


def check_requested_at(db: Database) -> float:
    stored = _get(db, "check_requested_at")
    return float(stored) if isinstance(stored, int | float) else 0.0
