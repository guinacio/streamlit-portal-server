"""Accounts."""

from __future__ import annotations

import re
import secrets
import sqlite3
import time
from collections.abc import Iterable
from dataclasses import dataclass, field

from . import activity, passwords, throttle
from .access import require_admin
from .db import Database
from .errors import Invalid, NotAllowed, NotFound
from .types import Role, User

_USERNAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@-]{1,63}")
_SELECT = """
    SELECT u.*, (SELECT group_concat(group_id) FROM user_groups WHERE user_id = u.id) AS gids
    FROM users u
"""


def _user(row: sqlite3.Row) -> User:
    return User(
        id=row["id"],
        username=row["username"],
        full_name=row["full_name"],
        email=row["email"],
        role=row["role"],
        active=bool(row["active"]),
        must_change_password=bool(row["must_change_password"]),
        group_ids=ids(row["gids"]),
    )


def ids(joined: str | None) -> frozenset[int]:
    return frozenset(int(i) for i in joined.split(",")) if joined else frozenset()


def get(db: Database, user_id: int) -> User | None:
    row = db.connection().execute(f"{_SELECT} WHERE u.id = ?", (user_id,)).fetchone()
    return _user(row) if row else None


def listing(db: Database, actor: User) -> list[User]:
    conn = db.connection()
    require_admin(conn, actor)
    return [_user(r) for r in conn.execute(f"{_SELECT} ORDER BY u.active DESC, u.username")]


def any_exist(db: Database) -> bool:
    return db.connection().execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None


# Signing in


class SignInFailed(NotAllowed):
    def __init__(self, wait: float = 0) -> None:
        self.wait = wait
        super().__init__(
            f"Too many attempts. Try again in {max(1, round(wait))} seconds."
            if wait
            else "The username or password is wrong."
        )


@dataclass(frozen=True, slots=True)
class Checked:
    """A user whose password was just checked, and the stored hash it matched. Hashing
    takes a while, so the hash shows later whether the password changed meanwhile."""

    user: User
    password_hash: str = field(repr=False)


def require_unchanged(conn: sqlite3.Connection, checked: Checked) -> None:
    """Call inside the write that relies on the check."""
    row = conn.execute(
        "SELECT password_hash, active FROM users WHERE id = ?", (checked.user.id,)
    ).fetchone()
    if row is None or not row["active"] or row["password_hash"] != checked.password_hash:
        raise SignInFailed


def sign_in(db: Database, username: str, password: str, client_ip: str) -> Checked:
    row = db.connection().execute(
        f"{_SELECT} WHERE u.username = ?", (username.strip(),)
    ).fetchone()
    keys = [throttle.address_key(client_ip)]
    known = row is not None and db.connection().execute(
        "SELECT 1 FROM known_addresses WHERE user_id = ? AND client_ip = ?",
        (row["id"], client_ip),
    ).fetchone()
    if not known:
        keys.append(throttle.account_key(username))
    wait = throttle.attempt(db, keys)
    if wait > 0:
        raise SignInFailed(wait)
    matches = passwords.verify(row["password_hash"] if row else None, password)
    if row is None or not matches or not row["active"]:
        with db.write() as conn:
            # The typed name is left out when unknown: people type passwords there.
            name = row["username"] if row else "an unknown username"
            activity.record(conn, "sign_in_failed", None, detail=f"{name} from {client_ip}")
        raise SignInFailed
    throttle.succeeded(db, keys)
    return Checked(_user(row), row["password_hash"])


# Changes


def _insert(
    conn: sqlite3.Connection, username: str, full_name: str, email: str, password: str,
    role: Role, must_change: bool,
) -> int:
    username = username.strip()
    if not _USERNAME.fullmatch(username):
        raise Invalid(
            "Use 2 to 64 letters, digits, dots, dashes, underscores or @ for the username."
        )
    passwords.check_rules(password, username)
    try:
        cursor = conn.execute(
            "INSERT INTO users (username, full_name, email, password_hash, role, "
            "must_change_password, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (username, _line(full_name, 100), _line(email, 200),
             passwords.hash_password(password), role, must_change, time.time()),
        )
    except sqlite3.IntegrityError:
        raise Invalid("That username is taken.") from None
    return int(cursor.lastrowid or 0)


def _line(text: str, limit: int) -> str:
    """One line of plain text. Names travel in headers, so control characters go."""
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())[:limit]


def create_first_admin(db: Database, username: str, full_name: str, password: str) -> User:
    with db.write() as conn:
        if any_exist(db):
            raise NotAllowed("The first administrator already exists.")
        user_id = _insert(conn, username, full_name, "", password, "admin", False)
        user = _must_get(db, user_id)
        activity.record(conn, "setup", user)
    return user


def create(
    db: Database, actor: User, *, username: str, full_name: str = "", email: str = "",
    role: Role = "member", group_ids: Iterable[int] = (),
) -> tuple[User, str]:
    """Add a user. Returns the one-time password they must replace at first sign-in."""
    password = temporary_password()
    with db.write() as conn:
        require_admin(conn, actor)
        user_id = _insert(conn, username, full_name, email, password, role, True)
        _set_groups(conn, user_id, group_ids)
        activity.record(conn, "user_added", actor, detail=username.strip())
        return _must_get(db, user_id), password


def update(
    db: Database, actor: User, user_id: int, *, full_name: str, email: str, role: Role,
    active: bool, group_ids: Iterable[int],
) -> User:
    with db.write() as conn:
        require_admin(conn, actor)
        before = _must_get(db, user_id)
        if before.is_admin and before.active and not (active and role == "admin"):
            _keep_one_admin(conn, user_id)
        conn.execute(
            "UPDATE users SET full_name = ?, email = ?, role = ?, active = ? WHERE id = ?",
            (_line(full_name, 100), _line(email, 200), role, active, user_id),
        )
        _set_groups(conn, user_id, group_ids)
        if not active:
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        activity.record(conn, "user_changed", actor, detail=before.username)
        return _must_get(db, user_id)


def delete(db: Database, actor: User, user_id: int) -> None:
    with db.write() as conn:
        require_admin(conn, actor)
        user = _must_get(db, user_id)
        if user.id == actor.id:
            raise Invalid("You cannot remove your own account.")
        if user.is_admin and user.active:
            _keep_one_admin(conn, user_id)
        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        activity.record(conn, "user_removed", actor, detail=user.username)


def change_own_password(
    db: Database, user: User, current: str, new: str, client_ip: str
) -> Checked:
    """Change it and end every session, the caller's too. The caller starts a new one."""
    checked = sign_in(db, user.username, current, client_ip)
    if new == current:
        raise Invalid("Choose a password you are not using now.")
    passwords.check_rules(new, user.username)
    hashed = passwords.hash_password(new)
    with db.write() as conn:
        require_unchanged(conn, checked)
        _store_password(conn, user.id, hashed, must_change=False)
        activity.record(conn, "password_changed", user)
        return Checked(_must_get(db, user.id), hashed)


def reset_password(db: Database, actor: User | None, user_id: int) -> str:
    """Set a one-time password and end every session. ``actor`` is None only for the
    command line, where whoever runs it already controls the database file."""
    password = temporary_password()
    hashed = passwords.hash_password(password)
    with db.write() as conn:
        if actor is not None:
            require_admin(conn, actor)
        user = _must_get(db, user_id)
        _store_password(conn, user_id, hashed, must_change=True)
        if actor is None:
            conn.execute("UPDATE users SET active = 1 WHERE id = ?", (user_id,))
            conn.execute(
                "DELETE FROM throttle WHERE key = ?", (throttle.account_key(user.username),)
            )
        activity.record(
            conn, "password_reset", actor,
            detail=user.username + ("" if actor else " from the command line"),
        )
    return password


def by_username(db: Database, username: str) -> User | None:
    row = db.connection().execute(
        f"{_SELECT} WHERE u.username = ?", (username.strip(),)
    ).fetchone()
    return _user(row) if row else None


def temporary_password() -> str:
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    return "-".join("".join(secrets.choice(alphabet) for _ in range(5)) for _ in range(4))


def _store_password(
    conn: sqlite3.Connection, user_id: int, hashed: str, *, must_change: bool
) -> None:
    conn.execute(
        "UPDATE users SET password_hash = ?, must_change_password = ? WHERE id = ?",
        (hashed, must_change, user_id),
    )
    conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))


def _set_groups(conn: sqlite3.Connection, user_id: int, group_ids: Iterable[int]) -> None:
    conn.execute("DELETE FROM user_groups WHERE user_id = ?", (user_id,))
    conn.executemany(
        "INSERT INTO user_groups VALUES (?, ?)", [(user_id, g) for g in set(group_ids)]
    )


def _keep_one_admin(conn: sqlite3.Connection, leaving: int) -> None:
    others = conn.execute(
        "SELECT COUNT(*) FROM users WHERE role = 'admin' AND active = 1 AND id != ?",
        (leaving,),
    ).fetchone()[0]
    if not others:
        raise Invalid("This is the only active administrator. Make someone else one first.")


def _must_get(db: Database, user_id: int) -> User:
    user = get(db, user_id)
    if user is None:
        raise NotFound("That user no longer exists.")
    return user
