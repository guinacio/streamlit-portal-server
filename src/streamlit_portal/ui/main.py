"""Entry script of the portal UI: checks who is here, then draws navigation and page."""

from __future__ import annotations

from html import escape
from pathlib import Path

import streamlit as st

from streamlit_portal.core import apps, found, health
from streamlit_portal.ui import art, identity, parts, state
from streamlit_portal.ui.views import activity, launcher, manage_apps, people, settings

BRAND = f'<div class="p-brand">{art.DOOR}Streamlit Portal</div>'


def initials(name: str) -> str:
    words = name.split()
    return (words[0][:1] + (words[-1][:1] if len(words) > 1 else words[0][1:2])).upper()


def problems(viewer: identity.Viewer) -> int:
    """Apps that need an admin: not answering, or reachable around the login."""
    db = state.db()
    states = health.current(db)
    exposures = found.exposures(db, viewer.user)
    return sum(
        a.enabled and (parts.health_state(a, states) == "offline" or parts.exposed(a, exposures))
        for a in apps.every(db)
    )


def sidebar(viewer: identity.Viewer, pages: list[st.Page], current: st.Page) -> None:
    user = viewer.user

    def link(number: int, label: str, icon: str) -> None:
        on = pages[number].url_path == current.url_path
        with st.container(key="nav-on" if on else f"nav-{number}"):
            st.page_link(pages[number], label=label, icon=f":material/{icon}:")

    with st.sidebar:
        st.html(BRAND)
        link(0, "Apps", "grid_view")
        if user.is_admin:
            st.html('<div class="p-caption">Admin</div>')
            count = problems(viewer)
            badge = f" :orange-badge[{count}]" if count else ""
            link(1, f"Manage apps{badge}", "monitoring")
            link(2, "Users and groups", "group")
            link(3, "Activity", "notes")
            link(4, "Settings", "settings")
        with st.container(key="account"), st.popover(
            user.display_name, icon=":material/account_circle:", type="tertiary"
        ):
            role = "Administrator" if user.is_admin else "Member"
            st.html(
                f'<div class="p-person" style="grid-template-columns:36px 1fr">'
                f'<span class="p-avatar">{escape(initials(user.display_name))}</span>'
                f"<div><b>{escape(user.username)}</b><small>{role}</small></div></div>"
                '<a class="p-link" href="/password" target="_self">Change password</a>'
                '<a class="p-link" href="/logout" target="_self">Sign out</a>'
            )


def main() -> None:
    st.set_page_config(page_title="Streamlit Portal", page_icon=":material/door_front:",
                       layout="wide")
    st.html(Path(__file__).with_name("theme.css"))
    viewer = identity.require()
    identity.note_use(viewer)
    pages = [st.Page(launcher.show, title="Apps", url_path="apps", default=True)]
    if viewer.user.is_admin:
        pages += [
            st.Page(manage_apps.show, title="Manage apps", url_path="manage"),
            st.Page(people.show, title="Users and groups", url_path="people"),
            st.Page(activity.show, title="Activity", url_path="activity"),
            st.Page(settings.show, title="Settings", url_path="settings"),
        ]
    page = st.navigation(pages, position="hidden")
    sidebar(viewer, pages, page)
    parts.show_flash()
    page.run()


main()
