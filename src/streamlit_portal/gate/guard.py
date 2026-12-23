"""Decides whether a request may pass: origin first, then session, then access."""

from __future__ import annotations

from dataclasses import dataclass

from ..core import apps, sessions
from ..core.access import can_open
from ..core.db import Database
from ..core.types import Decision, Session, User
from .headers import SESSION_COOKIE, cookie_pairs
from .resolve import Place, Scope, header

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


@dataclass(frozen=True, slots=True)
class Admission:
    decision: Decision
    session: Session | None = None
    user: User | None = None


def origin_ok(scope: Scope, place: Place) -> bool:
    """Ports on one host count as the same site, so SameSite cookies do not stop one
    app from calling another. The Origin header does: when a browser sends it, it must
    be this very address, and requests that change things must have it."""
    sent = [v for k, v in scope["headers"] if k == b"origin"]
    if sent:
        return len(sent) == 1 and sent[0].decode("latin-1").lower() == place.origin
    return scope["type"] == "http" and scope["method"] in SAFE_METHODS


def session_of(db: Database, scope: Scope) -> tuple[Session, User] | None:
    """The live session of a request. Two different live ones mean that someone planted
    a cookie, so neither is used."""
    tokens = {v for k, v in cookie_pairs(scope["headers"]) if k == SESSION_COOKIE}
    if len(tokens) > 5:
        return None
    live = [found for t in tokens if (found := sessions.resolve(db, t))]
    return live[0] if len(live) == 1 else None


def admit(db: Database, scope: Scope, place: Place) -> Admission:
    if not origin_ok(scope, place):
        return Admission(Decision(False, "bad_origin"))
    found = session_of(db, scope)
    if found is None:
        return Admission(Decision(False, "no_session"))
    session, user = found
    return Admission(can_open(user, place.app), session, user)


def still_admitted(db: Database, session_id: int, app_id: int | None) -> bool:
    """The same question later, for a connection that is still open."""
    found = sessions.resolve_id(db, session_id)
    if found is None:
        return False
    app = apps.get(db, app_id) if app_id is not None else None
    if app_id is not None and app is None:
        return False
    return can_open(found[1], app).allowed


def is_navigation(scope: Scope) -> bool:
    """A person opening a page, who should see a page and not a bare status code."""
    if scope["type"] != "http" or scope["method"] not in ("GET", "HEAD"):
        return False
    if (dest := header(scope["headers"], b"sec-fetch-dest")) is not None:
        return dest in ("document", "iframe")
    return "text/html" in (header(scope["headers"], b"accept") or "")
