"""Finds web apps on this machine. Each program is asked once, not on every round."""

from __future__ import annotations

from ..core import apps, found, settings
from ..core.db import Database
from ..core.ports import REFUSED
from ..core.types import Framework
from .exposure import listeners, process_name
from .fingerprint import identify

TRIES = 4  # a program that is still starting may not answer the first time


class Discovery:
    def __init__(self, db: Database, scan: set[int]) -> None:
        self.db = db
        self.scan = scan
        self._known: dict[tuple[int, int | None], tuple[Framework, str] | None] = {}
        self._tries: dict[tuple[int, int | None], int] = {}

    def run(self) -> None:
        own = settings.own_ports(self.db)
        registered = {a.target_port for a in apps.every(self.db)}
        current = listeners()
        rows: list[found.Row] = []
        seen: set[tuple[int, int | None]] = set()
        for port, listener in current.items():
            wanted = port in registered or (
                port in self.scan and port not in own and port not in REFUSED
            )
            if not wanted:
                continue
            key = (port, listener.pid)
            seen.add(key)
            if self._known.get(key) is None and self._tries.get(key, 0) < TRIES:
                self._tries[key] = self._tries.get(key, 0) + 1
                self._known[key] = identify(port)
            framework, title = self._known.get(key) or (None, "")
            rows.append(found.Row(
                port, framework, title, process_name(listener.pid), listener.exposure
            ))
        self._known = {k: v for k, v in self._known.items() if k in seen}
        self._tries = {k: v for k, v in self._tries.items() if k in seen}
        found.replace(self.db, rows)
