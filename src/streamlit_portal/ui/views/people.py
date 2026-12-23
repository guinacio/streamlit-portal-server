"""For admins: accounts and groups."""

from __future__ import annotations

from html import escape

import streamlit as st

from streamlit_portal.core import apps, groups, sessions, users
from streamlit_portal.core.errors import PortalError
from streamlit_portal.core.types import Group, Role, User
from streamlit_portal.ui import parts, state
from streamlit_portal.ui.identity import require

ROLES: dict[Role, str] = {"member": "Member", "admin": "Administrator"}


def show() -> None:
    viewer = require()
    db = state.db()
    people = users.listing(db, viewer.user)
    all_groups = groups.listing(db)
    active = sum(u.active for u in people)

    title, buttons = st.columns([2, 1], vertical_alignment="bottom")
    with title:
        parts.heading("Users and groups", f"{active} active user{'s' if active != 1 else ''}, "
                      f"{len(all_groups)} group{'s' if len(all_groups) != 1 else ''}.")
    with buttons, st.container(horizontal=True, horizontal_alignment="right"):
        if st.button("Add group", icon=":material/add:"):
            _group(None)
        if st.button("Add user", type="primary", icon=":material/person_add:"):
            _add_user(all_groups)

    first, second = st.tabs(["Users", "Groups"])
    with first, st.container(gap="xsmall"):
        for user in people:
            _user_row(user, all_groups)
    with second, st.container(gap="xsmall"):
        if not all_groups:
            st.html('<p class="p-note">No groups yet. A group lets several people open the same '
                    "apps.</p>")
        every_app = apps.listing(db, viewer.user)
        for group in all_groups:
            members = sum(group.id in u.group_ids for u in people)
            names = ", ".join(a.name for a in every_app if group.id in a.group_ids)
            with st.container(horizontal=True, vertical_alignment="center",
                              key=f"group-{group.id}"):
                st.html(
                    '<div class="p-person" style="grid-template-columns:minmax(110px,1fr) '
                    f'110px 2fr"><div>{_tag(group)}</div><div>{members} '
                    f"member{'s' if members != 1 else ''}</div>"
                    f"<small>{escape(names) or 'No apps yet'}</small></div>",
                    width="stretch",
                )
                if st.button("Edit", key=f"edit-group-{group.id}"):
                    _group(group)


def _tag(group: Group) -> str:
    return f'<span class="p-tag {group.color}">{escape(group.name)}</span>'


def _user_row(user: User, all_groups: list[Group]) -> None:
    tags = "".join(_tag(g) for g in all_groups if g.id in user.group_ids)
    if user.is_admin:
        tags = '<span class="p-tag">All apps</span>' + tags
    if not user.active:
        note = "Turned off"
    elif user.must_change_password:
        note = "Has a one-time password"
    else:
        note = ROLES[user.role]
    words = user.display_name.split()
    letters = (words[0][:1] + (words[-1][:1] if len(words) > 1 else "")).upper()
    with st.container(horizontal=True, vertical_alignment="center", key=f"person-{user.id}"):
        st.html(
            f'<div class="p-person{"" if user.active else " p-off"}">'
            f'<span class="p-avatar">{escape(letters)}</span>'
            f"<div><b>{escape(user.display_name)}</b><small>{escape(user.username)}</small></div>"
            f"<div>{tags or '<small>No groups</small>'}</div><small>{note}</small></div>",
            width="stretch",
        )
        if st.button("Edit", key=f"edit-user-{user.id}"):
            _edit_user(user, all_groups)


def _one_time(username: str, password: str) -> None:
    st.write(f"Give this one-time password to {username}. It is shown only now, and they choose "
             "their own at the first sign-in.")
    st.code(password, language=None)


@st.dialog("Add user")
def _add_user(all_groups: list[Group]) -> None:
    viewer = require()
    names = {g.id: g.name for g in all_groups}
    with st.form("add_user", border=False):
        username = st.text_input("Username", max_chars=64)
        full_name = st.text_input("Full name", max_chars=100)
        email = st.text_input("Email (optional)", max_chars=200)
        role = st.selectbox("Role", list(ROLES), format_func=ROLES.__getitem__)
        chosen = st.multiselect("Groups", list(names), format_func=names.__getitem__,
                                placeholder="Choose groups")
        sent = st.form_submit_button("Add user", type="primary")
    if sent:
        try:
            user, password = users.create(
                state.db(), viewer.user, username=username, full_name=full_name, email=email,
                role=role, group_ids=chosen,
            )
        except PortalError as error:
            st.error(str(error))
            return
        _one_time(user.username, password)
        st.button("Done", key="added_user", on_click=lambda: None)


@st.dialog("Edit user")
def _edit_user(user: User, all_groups: list[Group]) -> None:
    viewer = require()
    db = state.db()
    names = {g.id: g.name for g in all_groups}
    with st.form(f"user-{user.id}", border=False):
        full_name = st.text_input("Full name", user.full_name, max_chars=100)
        email = st.text_input("Email (optional)", user.email, max_chars=200)
        roles = list(ROLES)
        role = st.selectbox("Role", roles, roles.index(user.role),
                            format_func=ROLES.__getitem__)
        chosen = st.multiselect("Groups", list(names), sorted(user.group_ids),
                                format_func=names.__getitem__, placeholder="Choose groups")
        active = st.toggle("Can sign in", user.active)
        sent = st.form_submit_button("Save", type="primary")
    try:
        if sent:
            users.update(db, viewer.user, user.id, full_name=full_name, email=email, role=role,
                         active=active, group_ids=chosen)
            parts.flash(f"{user.username} was saved.")
            st.rerun()

        open_sessions = sessions.of_user(db, viewer.user, user.id)
        if open_sessions:
            count = len(open_sessions)
            st.caption(f"Signed in on {count} device{'s' if count != 1 else ''}. Last seen "
                       f"{parts.ago(open_sessions[0].last_seen_at)} from "
                       f"{open_sessions[0].client_ip}.")
        with st.container(horizontal=True):
            if open_sessions and st.button("Sign out everywhere"):
                sessions.end_all(db, viewer.user, user.id)
                parts.flash(f"{user.username} was signed out everywhere.")
                st.rerun()
            if user.id != viewer.user.id:
                reset = st.button("Reset password")
                with st.popover("Remove"):
                    st.write(f"Remove {user.username}? This cannot be undone.")
                    if st.button("Remove", type="primary", key="remove_user"):
                        users.delete(db, viewer.user, user.id)
                        parts.flash(f"{user.username} was removed.")
                        st.rerun()
            else:
                reset = False
        if reset:
            _one_time(user.username, users.reset_password(db, viewer.user, user.id))
    except PortalError as error:
        st.error(str(error))


@st.dialog("Group")
def _group(group: Group | None) -> None:
    viewer = require()
    db = state.db()
    with st.form("group", border=False):
        name = st.text_input("Name", group.name if group else "", max_chars=40)
        colors = list(groups.COLORS)
        color = st.selectbox("Colour", colors, colors.index(group.color) if group else 0,
                             format_func=str.capitalize)
        sent = st.form_submit_button("Save", type="primary")
    try:
        if sent:
            if group:
                groups.update(db, viewer.user, group.id, name, color)
            else:
                groups.create(db, viewer.user, name, color)
            parts.flash(f"{name} was saved.")
            st.rerun()
        if group:
            with st.popover("Remove"):
                st.write(f"Remove {group.name}? Its members lose the apps they could open "
                         "through it.")
                if st.button("Remove", type="primary", key="remove_group"):
                    groups.delete(db, viewer.user, group.id)
                    parts.flash(f"{group.name} was removed.")
                    st.rerun()
    except PortalError as error:
        st.error(str(error))
