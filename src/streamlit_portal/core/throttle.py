"""Growing delays for failed sign-ins, kept in SQLite so a restart does not clear them.

A failure is counted before the password is checked and taken back when it was
right. Parallel guesses therefore cannot slip past the count.

Nothing is locked for good. An account waits at most a minute, and an address
that has signed in to that account before skips the account delay, so a stranger
cannot keep an admin out by guessing.
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass

from .db import Database


@dataclass(frozen=True, slots=True)
class Rule:
    free_failures: int
    max_delay: float
    forget_after: float


ACCOUNT = Rule(free_failures=4, max_delay=60, forget_after=3600)
ADDRESS = Rule(free_failures=10, max_delay=900, forget_after=3600)


def account_key(username: str) -> str:
    return f"account:{username.strip().lower()[:64]}"


def address_key(client_ip: str) -> str:
    return f"address:{client_ip}"


def _rule(key: str) -> Rule:
    return ADDRESS if key.startswith("address:") else ACCOUNT


def attempt(db: Database, keys: list[str], now: float | None = None) -> float:
    """Count one attempt against every key. Returns the seconds to wait, or 0 to go on."""
    now = time.time() if now is None else now
    with db.write() as conn:
        conn.execute("DELETE FROM throttle WHERE last_failure_at < ?", (now - 86400,))
        rows = {key: _row(conn, key) for key in keys}
        wait = max((r["blocked_until"] - now for r in rows.values() if r), default=0.0)
        if wait > 0:
            return wait
        for key, row in rows.items():
            rule = _rule(key)
            old = row["failures"] if row and now - row["last_failure_at"] < rule.forget_after else 0
            failures = old + 1
            over = failures - rule.free_failures
            delay = min(2.0 ** min(over, 20), rule.max_delay) if over > 0 else 0.0
            conn.execute(
                "INSERT INTO throttle VALUES (?, ?, ?, ?) ON CONFLICT (key) DO UPDATE SET "
                "failures = excluded.failures, last_failure_at = excluded.last_failure_at, "
                "blocked_until = excluded.blocked_until",
                (key, failures, now, now + delay),
            )
    return 0.0


def succeeded(db: Database, keys: list[str]) -> None:
    """Clear the account's count. An address only gets this one attempt back, so
    signing in to one account does not buy more guesses at another."""
    with db.write() as conn:
        for key in keys:
            if key.startswith("address:"):
                conn.execute(
                    "UPDATE throttle SET failures = failures - 1, blocked_until = 0 "
                    "WHERE key = ? AND failures > 0",
                    (key,),
                )
            else:
                conn.execute("DELETE FROM throttle WHERE key = ?", (key,))


def _row(conn: sqlite3.Connection, key: str) -> sqlite3.Row | None:
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM throttle WHERE key = ?", (key,)
    ).fetchone()
    return row
