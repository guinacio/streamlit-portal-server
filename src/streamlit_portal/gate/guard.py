"""Decides whether a request may pass: origin first, then session, then access."""

from __future__ import annotations

from dataclasses import dataclass

from ..core import apps, sessions
from ..core.access import can_open
from ..core.db import Database
from ..core.types import Decision, Session, User
from .headers import cookie_pairs, session_cookie
from .resolve import Place, Scope, header

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


@dataclass(frozen=True, slots=True)
class Admission:
    decision: Decision
    session: Session | None = None
    user: User | None = None
    # Two live sessions came along, so one of the cookies was planted.
    conflict: bool = False


def origin_ok(scope: Scope, place: Place) -> bool:
    """Ports on one host count as the same site, so SameSite cookies do not stop one
    app from calling another. The Origin header does: when a browser sends it, it must
    be this very address, and requests that change things must have it.

    Images, scripts and frames are fetched without an Origin. Over HTTPS and on
    localhost, browsers say in Sec-Fetch-Site where those come from."""
    sent = [v for k, v in scope["headers"] if k == b"origin"]
    if sent:
        return len(sent) == 1 and sent[0].decode("latin-1").lower() == place.origin
    if scope["type"] != "http" or scope["method"] not in SAFE_METHODS:
        return False
    if header(scope["headers"], b"sec-fetch-site") in ("same-site", "cross-site"):
        # Only following a link, which opens the page by itself in a tab.
        return (header(scope["headers"], b"sec-fetch-mode") == "navigate"
                and header(scope["headers"], b"sec-fetch-dest") == "document")
    return True


def live_sessions(db: Database, scope: Scope, place: Place) -> list[tuple[Session, User]]:
    """Every live session a request carries. Normally there is one at most."""
    name = session_cookie(place.address)
    tokens = dict.fromkeys(v for k, v in cookie_pairs(scope["headers"]) if k == name)
    client_ip = scope["client"][0]
    # Browsers keep fewer cookies than this for one host.
    return [found for t in list(tokens)[:200]
            if (found := sessions.resolve(db, t, client_ip))]


def session_of(db: Database, scope: Scope, place: Place) -> tuple[Session, User] | None:
    """The live session of a request. Two different live ones mean that someone planted
    a cookie, so neither is used."""
    live = live_sessions(db, scope, place)
    return live[0] if len(live) == 1 else None


def admit(db: Database, scope: Scope, place: Place) -> Admission:
    if not origin_ok(scope, place):
        return Admission(Decision(False, "bad_origin"))
    live = live_sessions(db, scope, place)
    if len(live) != 1:
        return Admission(Decision(False, "no_session"), conflict=len(live) > 1)
    session, user = live[0]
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
