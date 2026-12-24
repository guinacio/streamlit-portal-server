"""Who may open what. ``can_open`` is the only place app access is decided."""

from __future__ import annotations

import sqlite3

from .errors import NotAllowed
from .types import App, Decision, User

ALLOWED = Decision(True, "ok")


def can_open(user: User | None, app: App | None) -> Decision:
    """Decide for an app, or for the portal itself when ``app`` is None."""
    if user is None or not user.active:
        return Decision(False, "no_session")
    if user.must_change_password:
        return Decision(False, "password_change")
    if app is None:
        return ALLOWED
    if not app.enabled:
        return Decision(False, "disabled")
    if user.is_admin or app.everyone or user.group_ids & app.group_ids:
        return ALLOWED
    return Decision(False, "no_access")


def require_admin(conn: sqlite3.Connection, actor: User) -> None:
    """Read the role again: ``actor`` may have been loaded before it changed."""
    row = conn.execute(
        "SELECT role, active, must_change_password FROM users WHERE id = ?", (actor.id,)
    ).fetchone()
    if (
        row is None
        or not row["active"]
        or row["must_change_password"]
        or row["role"] != "admin"
    ):
        raise NotAllowed("Only an administrator can do this.")
