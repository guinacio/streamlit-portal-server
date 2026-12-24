"""The activity log. It never holds passwords, tokens or unknown usernames."""

from __future__ import annotations

import sqlite3
import time

from .access import require_admin
from .db import Database
from .types import ActivityEvent, User

KINDS: dict[str, str] = {
    "setup": "Created the first administrator",
    "sign_in": "Signed in",
    "sign_in_failed": "Failed sign-in",
    "sign_out": "Signed out",
    "password_changed": "Changed own password",
    "password_reset": "Reset a password",
    "sessions_ended": "Ended sessions",
    "app_opened": "Opened an app",
    "app_added": "Added an app",
    "app_changed": "Changed an app",
    "app_removed": "Removed an app",
    "user_added": "Added a user",
    "user_changed": "Changed a user",
    "user_removed": "Removed a user",
    "group_added": "Added a group",
    "group_changed": "Changed a group",
    "group_removed": "Removed a group",
    "settings_changed": "Changed settings",
}


def record(
    conn: sqlite3.Connection,
    kind: str,
    actor: User | None,
    *,
    app_id: int | None = None,
    detail: str = "",
) -> None:
    if kind not in KINDS:
        raise ValueError(f"Unknown activity kind: {kind}")
    conn.execute(
        "INSERT INTO activity (at, actor_id, actor_name, kind, app_id, detail) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (
            time.time(),
            actor.id if actor else None,
            actor.display_name if actor else "",
            kind,
            app_id,
            detail[:300],
        ),
    )


def listing(
    db: Database, actor: User, *, kinds: list[str] | None = None, limit: int = 200
) -> list[tuple[ActivityEvent, str]]:
    """Newest first, each with the actor's name as it was at the time."""
    conn = db.connection()
    require_admin(conn, actor)
    where = f"WHERE kind IN ({','.join('?' * len(kinds))})" if kinds else ""
    rows = conn.execute(
        f"SELECT * FROM activity {where} ORDER BY id DESC LIMIT ?",  # noqa: S608
        (*(kinds or ()), limit),
    )
    return [
        (
            ActivityEvent(r["at"], r["actor_id"], r["kind"], r["app_id"], r["detail"]),
            r["actor_name"],
        )
        for r in rows
    ]


def prune(db: Database, days: int) -> None:
    with db.write() as conn:
        conn.execute("DELETE FROM activity WHERE at < ?", (time.time() - days * 86400,))


_SENTENCES = {
    "sign_in": "{who} signed in",
    "sign_out": "{who} signed out",
    "sign_in_failed": "Failed sign-in for {detail}",
    "app_opened": "{who} opened {detail}",
    "app_added": "{who} added {detail}",
    "app_changed": "{who} changed {detail}",
    "app_removed": "{who} removed {detail}",
    "user_added": "{who} added the user {detail}",
    "user_changed": "{who} changed the user {detail}",
    "user_removed": "{who} removed the user {detail}",
    "group_added": "{who} added the group {detail}",
    "group_changed": "{who} changed the group {detail}",
    "group_removed": "{who} removed the group {detail}",
    "password_reset": "{who} reset the password of {detail}",
    "password_changed": "{who} changed their password",
    "settings_changed": "{who} changed the settings",
    "setup": "{who} set up the portal",
    "sessions_ended": "{who} ended sessions: {detail}",
}


def sentence(event: ActivityEvent, who: str) -> str:
    return _SENTENCES[event.kind].format(who=who or "The command line", detail=event.detail)
