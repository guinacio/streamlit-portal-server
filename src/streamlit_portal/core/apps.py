"""The apps behind the gate."""

from __future__ import annotations

import re
import sqlite3
import time
import unicodedata
from collections.abc import Iterable

from . import activity, ports, settings
from .access import can_open, require_admin
from .db import Database
from .errors import Invalid, NotFound
from .types import App, Framework, User
from .users import ids

# Slugs that would hide a portal page in hostname mode or in /app/<slug>.
_RESERVED = {"www", "portal", "login", "logout", "setup", "app", "api"}
_SELECT = """
    SELECT a.*, (SELECT group_concat(group_id) FROM app_groups WHERE app_id = a.id) AS gids
    FROM apps a
"""


def _app(row: sqlite3.Row) -> App:
    return App(
        id=row["id"],
        slug=row["slug"],
        name=row["name"],
        description=row["description"],
        category=row["category"],
        image=row["image"],
        framework=row["framework"],
        target_port=row["target_port"],
        public_port=row["public_port"],
        everyone=bool(row["everyone"]),
        group_ids=ids(row["gids"]),
        pass_identity=bool(row["pass_identity"]),
        preserve_host=bool(row["preserve_host"]),
        enabled=bool(row["enabled"]),
    )


def _one(db: Database, column: str, value: int | str) -> App | None:
    row = db.connection().execute(f"{_SELECT} WHERE a.{column} = ?", (value,)).fetchone()
    return _app(row) if row else None


def get(db: Database, app_id: int) -> App | None:
    return _one(db, "id", app_id)


def by_public_port(db: Database, port: int) -> App | None:
    return _one(db, "public_port", port)


def by_slug(db: Database, slug: str) -> App | None:
    return _one(db, "slug", slug)


def every(db: Database) -> list[App]:
    """All apps, for the gate and the background checks. Pages use the two below."""
    rows = db.connection().execute(f"{_SELECT} ORDER BY a.name COLLATE NOCASE")
    return [_app(r) for r in rows]


def listing(db: Database, actor: User) -> list[App]:
    require_admin(db.connection(), actor)
    return every(db)


def openable(db: Database, user: User) -> list[App]:
    return [a for a in every(db) if can_open(user, a).allowed]


def slugify(name: str) -> str:
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", plain).strip("-")[:40].strip("-") or "app"


def _free_slug(conn: sqlite3.Connection, name: str) -> str:
    base, number = slugify(name), 1
    slug = base
    while (
        slug in _RESERVED
        or conn.execute("SELECT 1 FROM apps WHERE slug = ?", (slug,)).fetchone()
    ):
        number += 1
        slug = f"{base}-{number}"
    return slug


def _free_public_port(db: Database, conn: sqlite3.Connection) -> int | None:
    """An open pool port nobody uses. None when there is no pool (hostnames).

    Browsers keep an app's stored data and service workers under its address. The port
    that has been free longest is the least likely to pass them on to another app.
    """
    pool = settings.app_ports(db)
    if not pool:
        return None
    used = {r["public_port"] for r in conn.execute("SELECT public_port FROM apps")}
    released = settings.released_ports(db)
    if free := [port for port in pool if port not in used]:
        return min(free, key=lambda port: released.get(str(port), 0.0))
    raise Invalid(
        f"All {len(pool)} app ports are in use. Raise app_port_count in portal.toml "
        "and restart the portal."
    )


def assign_missing_ports(db: Database) -> None:
    """Give a pool port to apps without a usable one, after the pool or mode changed."""
    with db.write() as conn:
        pool = set(settings.app_ports(db))
        if not pool:
            return
        for app in every(db):
            if app.public_port in pool:
                continue
            conn.execute("UPDATE apps SET public_port = NULL WHERE id = ?", (app.id,))
        for app in every(db):
            if app.public_port is None:
                try:
                    port = _free_public_port(db, conn)
                except Invalid:
                    return
                conn.execute("UPDATE apps SET public_port = ? WHERE id = ?", (port, app.id))


def _clean(name: str, description: str, category: str) -> tuple[str, str, str]:
    name, description, category = (" ".join(t.split()) for t in (name, description, category))
    if not 1 <= len(name) <= 60:
        raise Invalid("Give the app a name of up to 60 characters.")
    if len(description) > 200:
        raise Invalid("Keep the description under 200 characters.")
    if len(category) > 30:
        raise Invalid("Keep the category under 30 characters.")
    return name, description, category


def _check_new_target(db: Database, port: int) -> None:
    ports.check_target(port, settings.own_ports(db))
    if ports.listening(port) and not ports.speaks_http(port):
        raise Invalid(f"Something listens on port {port}, but it does not answer like a web app.")


def create(
    db: Database, actor: User, *, name: str, target_port: int, framework: Framework = "web",
    description: str = "", category: str = "", image: str = "", everyone: bool = False,
    group_ids: Iterable[int] = (), pass_identity: bool = False, preserve_host: bool = False,
) -> App:
    require_admin(db.connection(), actor)
    name, description, category = _clean(name, description, category)
    _check_new_target(db, target_port)
    with db.write() as conn:
        require_admin(conn, actor)
        try:
            cursor = conn.execute(
                "INSERT INTO apps (slug, name, description, category, image, framework, "
                "target_port, public_port, everyone, pass_identity, preserve_host, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (_free_slug(conn, name), name, description, category, image, framework,
                 target_port, _free_public_port(db, conn), everyone, pass_identity,
                 preserve_host, time.time()),
            )
        except sqlite3.IntegrityError:
            raise Invalid(f"Port {target_port} is already in the portal.") from None
        app_id = int(cursor.lastrowid or 0)
        _set_groups(conn, app_id, group_ids)
        activity.record(
            conn, "app_added", actor, app_id=app_id, detail=f"{name} on port {target_port}"
        )
        return _must_get(db, app_id)


def update(
    db: Database, actor: User, app_id: int, *, name: str, target_port: int,
    framework: Framework, description: str, category: str, image: str, everyone: bool,
    group_ids: Iterable[int], pass_identity: bool, preserve_host: bool, enabled: bool,
) -> App:
    require_admin(db.connection(), actor)
    name, description, category = _clean(name, description, category)
    before = _must_get(db, app_id)
    if target_port != before.target_port:
        _check_new_target(db, target_port)
    with db.write() as conn:
        require_admin(conn, actor)
        try:
            conn.execute(
                "UPDATE apps SET name = ?, target_port = ?, framework = ?, description = ?, "
                "category = ?, image = ?, everyone = ?, pass_identity = ?, preserve_host = ?, "
                "enabled = ? WHERE id = ?",
                (name, target_port, framework, description, category, image, everyone,
                 pass_identity, preserve_host, enabled, app_id),
            )
        except sqlite3.IntegrityError:
            raise Invalid(f"Port {target_port} is already in the portal.") from None
        _set_groups(conn, app_id, group_ids)
        moved = "" if target_port == before.target_port else f", now on port {target_port}"
        activity.record(conn, "app_changed", actor, app_id=app_id, detail=name + moved)
        return _must_get(db, app_id)


def delete(db: Database, actor: User, app_id: int) -> None:
    with db.write() as conn:
        require_admin(conn, actor)
        app = _must_get(db, app_id)
        conn.execute("DELETE FROM apps WHERE id = ?", (app_id,))
        if app.public_port is not None:
            settings.note_released_port(db, app.public_port)
        activity.record(conn, "app_removed", actor, detail=app.name)


def _set_groups(conn: sqlite3.Connection, app_id: int, group_ids: Iterable[int]) -> None:
    conn.execute("DELETE FROM app_groups WHERE app_id = ?", (app_id,))
    conn.executemany(
        "INSERT INTO app_groups VALUES (?, ?)", [(app_id, g) for g in set(group_ids)]
    )


def _must_get(db: Database, app_id: int) -> App:
    app = get(db, app_id)
    if app is None:
        raise NotFound("That app no longer exists.")
    return app
