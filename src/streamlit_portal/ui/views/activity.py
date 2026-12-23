"""For admins: what happened, newest first."""

from __future__ import annotations

from datetime import datetime

import streamlit as st

from streamlit_portal.core import activity as log
from streamlit_portal.core import settings
from streamlit_portal.ui import parts, state
from streamlit_portal.ui.identity import require

FILTERS: dict[str, list[str]] = {
    "Sign-ins": ["setup", "sign_in", "sign_out", "sessions_ended", "password_changed"],
    "Failed sign-ins": ["sign_in_failed"],
    "App opens": ["app_opened"],
    "Admin changes": [
        "app_added", "app_changed", "app_removed", "user_added", "user_changed", "user_removed",
        "group_added", "group_changed", "group_removed", "password_reset", "settings_changed",
    ],
}


def show() -> None:
    viewer = require()
    db = state.db()
    days = settings.load(db).activity_days
    parts.heading("Activity", f"Events are kept for {days} days.")
    chosen = st.pills("Show", list(FILTERS), selection_mode="multi",
                      label_visibility="collapsed")
    kinds = [kind for name in chosen for kind in FILTERS[name]] or None
    events = log.listing(db, viewer.user, kinds=kinds, limit=500)
    if not events:
        st.html('<p class="p-note">Nothing of this kind happened yet.</p>')
        return
    st.dataframe(
        [
            {
                "Time": datetime.fromtimestamp(e.at, parts.zone()).strftime("%Y-%m-%d %H:%M:%S"),
                "Who": who or "Nobody signed in",
                "What": log.KINDS[e.kind],
                "Details": e.detail,
            }
            for e, who in events
        ],
        hide_index=True, width="stretch", height="stretch" if len(events) > 15 else "content",
    )
    if len(events) == 500:
        st.caption("The newest 500 events are shown.")
