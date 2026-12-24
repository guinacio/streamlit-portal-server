"""Signed-in sessions. Only the SHA-256 of a token is stored."""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
import time

from . import activity, users
from .access import require_admin
from .db import Database
from .settings import load as load_settings
from .types import Session, User

TOUCH_EVERY = 60.0


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _session(row: sqlite3.Row) -> Session:
    return Session(
        row["id"], row["user_id"], row["created_at"], row["last_seen_at"],
        row["expires_at"], row["client_ip"],
    )


def start(db: Database, checked: users.Checked, client_ip: str) -> str:
    """Create a session and return its token. This is the only time it is readable.
    Refused when the password changed since it was checked."""
    user = checked.user
    token = secrets.token_urlsafe(32)
    now = time.time()
    lifetime = load_settings(db).session_max_days * 86400
    with db.write() as conn:
        users.require_unchanged(conn, checked)
        conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
        conn.execute(
            "INSERT INTO sessions (token_hash, user_id, created_at, last_seen_at, "
            "expires_at, client_ip) VALUES (?, ?, ?, ?, ?, ?)",
            (_hash(token), user.id, now, now, now + lifetime, client_ip),
        )
        conn.execute(
            "INSERT INTO known_addresses VALUES (?, ?, ?) ON CONFLICT DO UPDATE "
            "SET last_at = excluded.last_at",
            (user.id, client_ip, now),
        )
        activity.record(conn, "sign_in", user, detail=f"from {client_ip}")
    return token


def _live(db: Database, column: str, value: str | int) -> tuple[Session, User] | None:
    row = db.connection().execute(
        f"SELECT * FROM sessions WHERE {column} = ?", (value,)  # noqa: S608
    ).fetchone()
    if row is None:
        return None
    now = time.time()
    idle = load_settings(db).session_idle_hours * 3600
    if now >= row["expires_at"] or now - row["last_seen_at"] >= idle:
        return None
    user = users.get(db, row["user_id"])
    if user is None or not user.active:
        return None
    return _session(row), user


def resolve(db: Database, token: str, client_ip: str) -> tuple[Session, User] | None:
    """The live session for a token, or None. Database errors are raised, never hidden.

    A token only works from the address it was given to. Browsers send cookies to every
    port of a host, so another program on this machine may be handed the token.
    """
    if not 20 <= len(token) <= 100:
        return None
    found = _live(db, "token_hash", _hash(token))
    return found if found and found[0].client_ip == client_ip else None


def resolve_id(db: Database, session_id: int) -> tuple[Session, User] | None:
    return _live(db, "id", session_id)


def touch(db: Database, session: Session) -> None:
    """Note that the session is in use. Call when the last note is over a minute old."""
    with db.write() as conn:
        conn.execute(
            "UPDATE sessions SET last_seen_at = ? WHERE id = ?", (time.time(), session.id)
        )


def end(db: Database, session: Session, user: User) -> None:
    with db.write() as conn:
        if conn.execute("DELETE FROM sessions WHERE id = ?", (session.id,)).rowcount:
            activity.record(conn, "sign_out", user)


def end_all(db: Database, actor: User, user_id: int, *, keep: int | None = None) -> int:
    """Sign a user out everywhere. People may do this to themselves, admins to anyone."""
    with db.write() as conn:
        if actor.id != user_id:
            require_admin(conn, actor)
        count = conn.execute(
            "DELETE FROM sessions WHERE user_id = ? AND id IS NOT ?", (user_id, keep)
        ).rowcount
        if count:
            target = conn.execute(
                "SELECT username FROM users WHERE id = ?", (user_id,)
            ).fetchone()
            activity.record(
                conn, "sessions_ended", actor, detail=f"{count} for {target['username']}"
            )
    return count


def of_user(db: Database, actor: User, user_id: int) -> list[Session]:
    conn = db.connection()
    if actor.id != user_id:
        require_admin(conn, actor)
    oldest = time.time() - load_settings(db).session_idle_hours * 3600
    rows = conn.execute(
        "SELECT * FROM sessions WHERE user_id = ? AND expires_at > ? AND last_seen_at > ? "
        "ORDER BY last_seen_at DESC",
        (user_id, time.time(), oldest),
    )
    return [_session(r) for r in rows]
