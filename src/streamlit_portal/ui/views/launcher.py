"""The page everyone sees: a card for every app they may open."""

from __future__ import annotations

from html import escape

import streamlit as st

from streamlit_portal.core import apps, found, health
from streamlit_portal.core.types import App, HealthState
from streamlit_portal.ui import art, parts, state
from streamlit_portal.ui.identity import Viewer, require


def show() -> None:
    _launcher()


def _summary(count: int, states: list[HealthState], checked_at: float | None) -> str:
    if not count:
        return "Nothing here yet."
    text = f"{count} app{'s' if count != 1 else ''}, {states.count('running')} running well."
    return f"{text} Checked {parts.ago(checked_at)}." if checked_at else text


@st.fragment(run_every=10)
def _launcher() -> None:
    viewer = require()
    db = state.db()
    mine = apps.openable(db, viewer.user)
    current = health.current(db)
    checked = [current[a.id].checked_at for a in mine if a.id in current]

    title, search = st.columns([3, 1], vertical_alignment="bottom")
    with title:
        parts.heading("Your apps", _summary(
            len(mine), [parts.health_state(a, current) for a in mine],
            max(checked) if checked else None,
        ))
    if not mine:
        return _empty(viewer)
    wanted = search.text_input(
        "Search apps", placeholder="Search apps", label_visibility="collapsed",
        icon=":material/search:", key="launcher_search",
    ).strip().casefold()

    categories = sorted({a.category for a in mine if a.category}, key=str.casefold)
    filters, warning = st.columns([3, 2], vertical_alignment="center")
    category = "All"
    if categories:
        category = filters.segmented_control(
            "Category", ["All", *categories], default="All", label_visibility="collapsed",
            key="launcher_category",
        ) or "All"
    if viewer.user.is_admin:
        _exposure_note(viewer, mine, warning)

    shown = [
        a for a in mine
        if category in ("All", a.category)
        and wanted in f"{a.name} {a.description} {a.category}".casefold()
    ]
    if not shown:
        st.html('<p class="p-note">No app matches. Try another word or category.</p>')
        return
    grid = st.grid("auto", min_column_width=240, gap=20)
    for app in shown:
        with grid.cell():
            _card(viewer, app, parts.health_state(app, current))


def _card(viewer: Viewer, app: App, shown: HealthState) -> None:
    with st.container(border=True, key=f"card-{app.id}"):
        st.html(parts.card_text(app, shown))
        with st.container(
            horizontal=True, horizontal_alignment="distribute", vertical_alignment="center",
            key=f"foot-{app.id}",
        ):
            st.html(parts.status(shown), width="content")
            url = viewer.address.app(app)
            if shown == "offline" or url is None:
                st.button("Not running" if url else "No free port", disabled=True,
                          key=f"off-{app.id}")
            else:
                st.link_button("Open", url, type="primary", key=f"open-{app.id}")


def _exposure_note(viewer: Viewer, mine: list[App], place: st.delta_generator.DeltaGenerator
                   ) -> None:
    exposures = found.exposures(state.db(), viewer.user)
    exposed = [a for a in mine if parts.exposed(a, exposures)]
    if exposed:
        who = escape(exposed[0].name) if len(exposed) == 1 else f"{len(exposed)} apps"
        place.html(
            f'<div class="p-warning">{art.WARNING}<span>{who} can be reached without signing in. '
            '<a href="/manage" target="_self">Fix it</a></span></div>'
        )


def _empty(viewer: Viewer) -> None:
    if viewer.user.is_admin:
        st.html('<p class="p-note">Add an app that runs on this machine to get started.</p>')
        if st.button("Add an app", type="primary", icon=":material/add:"):
            st.switch_page("manage")
    else:
        st.html('<p class="p-note">You cannot open any app yet. Ask an administrator to add you '
                "to a group.</p>")
