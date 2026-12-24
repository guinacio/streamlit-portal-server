"""Everything that is open right now, so access can be taken away while it runs."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

from ..core import sessions
from ..core.db import Database
from ..core.types import App, Session
from .guard import still_admitted

log = logging.getLogger("streamlit_portal")

CHECK_EVERY = 1.0


@dataclass(eq=False, slots=True)
class Connection:
    session_id: int
    app_id: int | None
    # The portal UI refreshes itself, which is not a person using it.
    counts_as_use: bool
    revoked: asyncio.Event = field(default_factory=asyncio.Event)
    used_at: float = 0.0

    def used(self) -> None:
        """Note traffic from the browser, which keeps the session from going idle."""
        if self.counts_as_use:
            self.used_at = time.time()


class Connections:
    def __init__(self, db: Database) -> None:
        self.db = db
        self._open: set[Connection] = set()

    @contextmanager
    def track(self, session: Session, app: App | None) -> Iterator[Connection]:
        connection = Connection(session.id, app.id if app else None, app is not None)
        self._open.add(connection)
        try:
            yield connection
        finally:
            self._open.discard(connection)

    def check(self) -> None:
        """Ask the access question again for every open connection."""
        answers: dict[tuple[int, int | None], bool] = {}
        for connection in list(self._open):
            key = (connection.session_id, connection.app_id)
            if key not in answers:
                try:
                    answers[key] = still_admitted(self.db, *key)
                except sqlite3.Error:
                    answers[key] = False
            if not answers[key]:
                connection.revoked.set()

    def touch(self) -> None:
        """Pass recent traffic on to the sessions it belongs to."""
        used: dict[int, float] = {}
        for connection in list(self._open):
            used[connection.session_id] = max(
                used.get(connection.session_id, 0.0), connection.used_at
            )
        for session_id, at in used.items():
            found = sessions.resolve_id(self.db, session_id)
            if found and at - found[0].last_seen_at > sessions.TOUCH_EVERY:
                sessions.touch(self.db, found[0])

    async def run(self) -> None:
        while True:
            await asyncio.sleep(CHECK_EVERY)
            self.check()
            try:
                await asyncio.to_thread(self.touch)
            except sqlite3.Error as error:
                log.warning("Could not note session use: %s", error)
