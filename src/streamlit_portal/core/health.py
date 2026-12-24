"""Health results: the current state, and 24 hours in half-hour steps."""

from __future__ import annotations

import time

from .db import Database
from .types import Health, HealthBucket, HealthState

BUCKET = 1800
BUCKETS = 48
_WORSE = {"unknown": 0, "running": 1, "slow": 2, "offline": 3}


def record(
    db: Database, app_id: int, state: HealthState, latency_ms: int | None,
    now: float | None = None,
) -> None:
    now = time.time() if now is None else now
    bucket = int(now // BUCKET)
    with db.write() as conn:
        if conn.execute("SELECT 1 FROM apps WHERE id = ?", (app_id,)).fetchone() is None:
            return
        conn.execute(
            "INSERT INTO health VALUES (?, ?, ?, ?, ?) ON CONFLICT (app_id) DO UPDATE SET "
            "since = CASE WHEN state = excluded.state THEN since ELSE excluded.since END, "
            "state = excluded.state, latency_ms = excluded.latency_ms, "
            "checked_at = excluded.checked_at",
            (app_id, state, latency_ms, now, now),
        )
        old = conn.execute(
            "SELECT state FROM health_history WHERE app_id = ? AND bucket = ?", (app_id, bucket)
        ).fetchone()
        worst = max(old["state"] if old else "unknown", state, key=_WORSE.__getitem__)
        conn.execute(
            "INSERT INTO health_history VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT (app_id, bucket) DO UPDATE SET state = excluded.state, "
            "latency_total = latency_total + excluded.latency_total, "
            "latency_count = latency_count + excluded.latency_count",
            (app_id, bucket, worst, latency_ms or 0, latency_ms is not None),
        )
        conn.execute("DELETE FROM health_history WHERE bucket < ?", (bucket - BUCKETS,))


def current(db: Database) -> dict[int, Health]:
    rows = db.connection().execute("SELECT * FROM health")
    return {
        r["app_id"]: Health(
            r["app_id"], r["state"], r["latency_ms"], r["checked_at"], r["since"]
        )
        for r in rows
    }


def history(db: Database, now: float | None = None) -> dict[int, list[HealthBucket]]:
    """For each app 48 steps, oldest first. Steps without checks are ``unknown``."""
    last = int((time.time() if now is None else now) // BUCKET)
    first = last - BUCKETS + 1
    found: dict[int, dict[int, HealthBucket]] = {}
    for r in db.connection().execute(
        "SELECT * FROM health_history WHERE bucket >= ?", (first,)
    ):
        average = r["latency_total"] // r["latency_count"] if r["latency_count"] else None
        found.setdefault(r["app_id"], {})[r["bucket"]] = HealthBucket(
            r["bucket"] * BUCKET, r["state"], average
        )
    return {
        app_id: [
            steps.get(b, HealthBucket(b * BUCKET, "unknown", None))
            for b in range(first, last + 1)
        ]
        for app_id, steps in found.items()
    }
