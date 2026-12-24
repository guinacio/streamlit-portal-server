"""Asks every app for a small page and measures how long the answer takes."""

from __future__ import annotations

import http.client
import time
from concurrent.futures import ThreadPoolExecutor

from ..core import apps, health, ports, settings
from ..core.db import Database
from ..core.types import App, HealthState

PATHS = {"streamlit": "/_stcore/health", "marimo": "/health"}


def measure(app: App, slow_ms: int) -> tuple[HealthState, int | None]:
    started = time.perf_counter()
    try:
        # The status is enough. Some pages, such as event streams, never end.
        status, _, _ = ports.get(
            app.target_port, PATHS.get(app.framework, "/"), timeout=10, limit=0
        )
    except (OSError, http.client.HTTPException):
        return "offline", None
    latency = max(1, round((time.perf_counter() - started) * 1000))
    if status >= 500:
        return "offline", latency
    return ("slow" if latency > slow_ms else "running"), latency


def check_all(db: Database) -> None:
    slow_ms = settings.load(db).slow_ms
    targets = [a for a in apps.every(db) if a.enabled]
    if not targets:
        return
    with ThreadPoolExecutor(max_workers=min(8, len(targets))) as pool:
        results = list(pool.map(lambda app: measure(app, slow_ms), targets))
    for app, (state, latency) in zip(targets, results, strict=True):
        health.record(db, app.id, state, latency)
