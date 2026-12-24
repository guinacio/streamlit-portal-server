"""Who is looking at this page, as signed by the gate and checked again in the database."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Never

import streamlit as st

from streamlit_portal.core import identity, sessions
from streamlit_portal.core.access import can_open
from streamlit_portal.core.addresses import Address
from streamlit_portal.core.types import Session, User
from streamlit_portal.ui import state

_SEEN = "portal_identity_header"
_WHO = "portal_identity"


@dataclass(frozen=True, slots=True)
class Viewer:
    user: User
    session: Session
    address: Address


def _refuse(message: str) -> Never:
    st.session_state.clear()
    st.html(f'<p class="p-note">{message} <a href="/login" target="_self">Sign in</a></p>')
    st.stop()


def require() -> Viewer:
    """Every run and every refresh starts here.

    The signature is only valid for a minute, but a page stays open for longer. So it is
    checked when a connection brings a new one, and the session behind it every time.
    """
    header = st.context.headers.get(identity.HEADER) or ""
    if header != st.session_state.get(_SEEN) or _WHO not in st.session_state:
        who = identity.verify(state.key(), header) if state.key() else None
        if who is None:
            _refuse("This page has to be opened through the portal.")
        previous = st.session_state.get(_WHO)
        if previous is not None and previous.session_id != who.session_id:
            st.session_state.clear()  # nothing of the last person stays behind
        st.session_state[_SEEN] = header
        st.session_state[_WHO] = who
    who = st.session_state[_WHO]

    found = sessions.resolve_id(state.db(), who.session_id)
    if found is None or not can_open(found[1], None).allowed:
        _refuse("You are signed out.")
    session, user = found
    config = state.config()
    return Viewer(
        user, session, Address(who.scheme, who.hostname, config.port, config.base_domain)
    )


def note_use(viewer: Viewer) -> None:
    """A full run means that a person did something. Timed refreshes do not count."""
    if time.time() - viewer.session.last_seen_at > sessions.TOUCH_EVERY:
        sessions.touch(state.db(), viewer.session)
