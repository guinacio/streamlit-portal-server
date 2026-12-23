"""Groups decide which apps their members may open."""

from __future__ import annotations

import sqlite3

from . import activity
from .access import require_admin
from .db import Database
from .errors import Invalid, NotFound
from .types import Group, User

COLORS = ("blue", "green", "orange", "violet", "red", "gray")


def listing(db: Database) -> list[Group]:
    rows = db.connection().execute("SELECT * FROM groups ORDER BY name")
    return [Group(r["id"], r["name"], r["color"]) for r in rows]


def _clean(name: str, color: str) -> tuple[str, str]:
    name = " ".join(name.split())
    if not 1 <= len(name) <= 40 or not name.isprintable():
        raise Invalid("Give the group a name of up to 40 characters.")
    if color not in COLORS:
        raise Invalid("Pick one of the listed colours.")
    return name, color


def create(db: Database, actor: User, name: str, color: str) -> Group:
    name, color = _clean(name, color)
    with db.write() as conn:
        require_admin(conn, actor)
        try:
            cursor = conn.execute(
                "INSERT INTO groups (name, color) VALUES (?, ?)", (name, color)
            )
        except sqlite3.IntegrityError:
            raise Invalid("A group with that name exists.") from None
        activity.record(conn, "group_added", actor, detail=name)
        return Group(int(cursor.lastrowid or 0), name, color)


def update(db: Database, actor: User, group_id: int, name: str, color: str) -> None:
    name, color = _clean(name, color)
    with db.write() as conn:
        require_admin(conn, actor)
        try:
            changed = conn.execute(
                "UPDATE groups SET name = ?, color = ? WHERE id = ?", (name, color, group_id)
            ).rowcount
        except sqlite3.IntegrityError:
            raise Invalid("A group with that name exists.") from None
        if not changed:
            raise NotFound("That group no longer exists.")
        activity.record(conn, "group_changed", actor, detail=name)


def delete(db: Database, actor: User, group_id: int) -> None:
    with db.write() as conn:
        require_admin(conn, actor)
        row = conn.execute("SELECT name FROM groups WHERE id = ?", (group_id,)).fetchone()
        if row is None:
            raise NotFound("That group no longer exists.")
        conn.execute("DELETE FROM groups WHERE id = ?", (group_id,))
        activity.record(conn, "group_removed", actor, detail=row["name"])
