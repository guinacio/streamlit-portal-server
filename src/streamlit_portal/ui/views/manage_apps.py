"""For admins: every app as a dense row, what needs attention, and what was found."""

from __future__ import annotations

from html import escape
from typing import Any

import streamlit as st

from streamlit_portal.core import activity as log
from streamlit_portal.core import apps, found, groups, health, images, settings
from streamlit_portal.core.errors import PortalError
from streamlit_portal.core.types import App, Exposure, FoundApp, Framework, Health, HealthBucket
from streamlit_portal.ui import art, parts, state
from streamlit_portal.ui.identity import Viewer, require

FRAMEWORKS: list[Framework] = ["streamlit", "gradio", "marimo", "web"]
AUTOMATIC, UPLOAD, KEEP = "Automatic", "Upload a picture", "Keep the current picture"


def show() -> None:
    _board()


def _headline(shown: list[App], current: dict[int, Health]) -> tuple[str, str]:
    on = [a for a in shown if a.enabled]
    states = {a.id: parts.health_state(a, current) for a in on}
    fine = sum(s == "running" for s in states.values())
    title = f"{fine} of {len(on)} apps are healthy" if on else "Manage apps"
    trouble = []
    for kind in ("offline", "slow"):
        names = [a.name for a in on if states[a.id] == kind]
        if names:
            who = names[0] if len(names) == 1 else f"{len(names)} apps"
            trouble.append(f"{who} {'is' if len(names) == 1 else 'are'} {kind}")
    if not on:
        return title, "Add an app that runs on this machine."
    return title, " and ".join(trouble) + "." if trouble else "Every app answers in time."


@st.fragment(run_every=10)
def _board() -> None:
    viewer = require()
    db = state.db()
    every = apps.listing(db, viewer.user)
    current = health.current(db)
    history = health.history(db)
    exposures = found.exposures(db, viewer.user)

    title, search, add = st.columns([3.1, 1.3, 0.7], vertical_alignment="bottom")
    with title:
        parts.heading(*_headline(every, current))
    wanted = search.text_input(
        "Find an app", placeholder="Find an app", label_visibility="collapsed",
        icon=":material/search:", key="manage_search",
    ).strip().casefold()
    if add.button("Add app", type="primary", icon=":material/add:", width="stretch"):
        _edit(None, None)

    main, side = st.columns([3.1, 1], gap="medium")
    with main, st.container(gap="xsmall"):
        if every:
            st.html('<div class="p-columns"><span>App</span><span>Category</span>'
                    "<span>Last 24 hours</span><span>Now</span></div>")
        order = {"offline": 0, "slow": 1, "unknown": 2, "running": 3}
        rows = [a for a in every
                if wanted in f"{a.name} {a.category} {a.target_port}".casefold()]
        rows.sort(key=lambda a: (not a.enabled, order[parts.health_state(a, current)]))
        for app in rows:
            _row(viewer, app, current.get(app.id), history.get(app.id, []))
        if every and not rows:
            st.html('<p class="p-note">No app matches.</p>')
    with side:
        _attention(every, current, exposures)
        _found(viewer)
        _latest(viewer)


def _row(viewer: Viewer, app: App, now: Health | None, steps: list[HealthBucket]) -> None:
    shown = parts.health_state(app, {app.id: now} if now else {}) if app.enabled else "unknown"
    with st.container(horizontal=True, vertical_alignment="center", key=f"row-{shown}-{app.id}"):
        st.html(parts.app_row(app, now, steps), width="stretch")
        url = viewer.address.app(app)
        with st.container(horizontal=True, width=150, gap="xsmall",
                          horizontal_alignment="right"):
            if url and app.enabled and shown != "offline":
                st.link_button("Open", url, key=f"manage-open-{app.id}")
            if st.button("Edit", key=f"edit-{app.id}"):
                _edit(app, None)


def _attention(every: list[App], current: dict[int, Health], exposures: dict[int, Exposure]
               ) -> None:
    on = [a for a in every if a.enabled]
    exposed = [a for a in on if parts.exposed(a, exposures)]
    offline = [a for a in on if parts.health_state(a, current) == "offline"]
    if not exposed and not offline:
        return
    st.html('<div class="p-side"><h2>Needs an admin</h2></div>')
    for app in exposed:
        st.html(
            f'<div class="p-side"><b>{escape(app.name)} is open to the network</b><p>Port '
            f"{app.target_port} accepts connections from other computers, so people can skip the "
            "login.</p></div>"
        )
        if st.button("Show the fix", key=f"fix-{app.id}", type="secondary"):
            _fix(app)
    for app in offline:
        st.html(
            f'<div class="p-side"><b>{escape(app.name)} is not answering</b><p>Nothing usable '
            f"answers on port {app.target_port} since {parts.clock(current[app.id].since)}."
            "</p></div>"
        )
    if offline and st.button("Check again", icon=":material/refresh:"):
        settings.request_check(state.db())
        st.toast("Checking all apps now.")


def _found(viewer: Viewer) -> None:
    new = found.new_apps(state.db(), viewer.user)
    if not new:
        return
    st.html('<div class="p-side"><h2>Found on this machine</h2></div>')

    def listing(some: list[FoundApp]) -> None:
        for one in some:
            name = one.title or parts.FRAMEWORK_NAMES[one.framework]
            seen = ("Other computers can reach it."
                    if one.exposure == "network" else "Only this machine can reach it.")
            process = f" ({escape(one.process_name)})" if one.process_name else ""
            st.html(f'<div class="p-side"><b>{escape(name)}</b><p>'
                    f"{parts.FRAMEWORK_NAMES[one.framework]} on port {one.port}{process}. {seen}"
                    "</p></div>")
            if st.button("Add to the portal", key=f"add-{one.port}"):
                _edit(None, one)

    known = [f for f in new if f.framework != "web"]
    other = [f for f in new if f.framework == "web"]
    listing(known)
    if other:
        with st.expander(f"Other web pages ({len(other)})"):
            listing(other)


def _latest(viewer: Viewer) -> None:
    events = log.listing(state.db(), viewer.user, limit=6)
    lines = "".join(
        f"<span>{parts.clock(e.at)}</span><div>{escape(log.sentence(e, who))}</div>"
        for e, who in events
    )
    st.html(f'<div class="p-side"><h2>Latest activity</h2></div><div class="p-log">{lines}</div>')


@st.dialog("Keep people from skipping the login")
def _fix(app: App) -> None:
    require()
    text, code = parts.fix(app.framework, app.target_port)
    st.write("The app listens on every network address. It should only listen on this machine, "
             "so that the portal is the only way in.")
    st.write(text)
    st.code(code, language=None, wrap_lines=True)
    st.write("The warning goes away within a minute after the app restarts.")


def _edit(app: App | None, seed: FoundApp | None) -> None:
    st.dialog("Edit app" if app else "Add an app", width="large")(_form)(app, seed)


def _form(app: App | None, seed: FoundApp | None) -> None:
    viewer = require()
    db = state.db()
    all_groups = {g.id: g.name for g in groups.listing(db)}
    categories = sorted({a.category for a in apps.every(db) if a.category}, key=str.casefold)
    tag = f"{app.id if app else 'new'}-{seed.port if seed else ''}"

    left, right = st.columns([2, 1])
    name = left.text_input("Name", app.name if app else seed.title if seed else "",
                           max_chars=60, key=f"name-{tag}")
    port = right.number_input(
        "Port on this machine", 1024, 65535,
        app.target_port if app else seed.port if seed else 8501, step=1, key=f"port-{tag}",
    )
    description = st.text_input("Description", app.description if app else "", max_chars=200,
                                key=f"description-{tag}")
    left, right = st.columns(2)
    default = app.framework if app else seed.framework if seed else "streamlit"
    framework = left.selectbox("Made with", FRAMEWORKS, FRAMEWORKS.index(default),
                               format_func=parts.FRAMEWORK_NAMES.__getitem__,
                               key=f"framework-{tag}")
    category = right.selectbox(
        "Category", categories,
        categories.index(app.category) if app and app.category in categories else None,
        accept_new_options=True, placeholder="Choose or type a new one", key=f"category-{tag}",
    )

    access = st.radio(
        "Who can open it", ["Chosen groups", "Everyone signed in"],
        1 if app and app.everyone else 0, horizontal=True, key=f"access-{tag}",
        help="Administrators can open every app.",
    )
    chosen: list[int] = []
    if access == "Chosen groups":
        chosen = st.multiselect(
            "Groups", list(all_groups), sorted(app.group_ids) if app else [],
            format_func=all_groups.__getitem__, key=f"groups-{tag}",
            placeholder="Choose groups" if all_groups else "Add groups under Users and groups",
        )

    has_upload = bool(app and app.image and not app.image.startswith(art.PREFIX))
    options = [*([KEEP] if has_upload else []), AUTOMATIC, *art.DRAWINGS, UPLOAD]
    drawn = app.image.removeprefix(art.PREFIX) if app and not has_upload else ""
    picture = st.selectbox(
        "Picture", options, options.index(drawn) if drawn in options else 0, key=f"picture-{tag}"
    )
    upload = None
    if picture == UPLOAD:
        upload = st.file_uploader("PNG, JPEG or WebP, up to 5 MB", ["png", "jpg", "jpeg", "webp"],
                                  key=f"upload-{tag}")

    with st.expander("Advanced"):
        pass_identity = st.checkbox(
            "Tell the app who is signed in", bool(app and app.pass_identity),
            key=f"identity-{tag}",
            help="Adds the headers X-Portal-User, X-Portal-Name and X-Portal-Email. The app must "
            "only listen on this machine, or others could send these headers themselves.",
        )
        preserve_host = st.checkbox(
            "Send the public address to the app", bool(app and app.preserve_host),
            key=f"host-{tag}",
            help="Turn this on if the app builds wrong links. Streamlit may refuse connections "
            "when it is on.",
        )
    enabled = st.toggle("Turned on", app.enabled, key=f"enabled-{tag}") if app else True
    if app and (url := viewer.address.app(app)):
        st.caption(f"Address: {url}  \nLink that stays the same if the port changes: "
                   f"{viewer.address.portal}/app/{app.slug}")

    save, remove = st.columns([3, 1])
    if save.button("Save" if app else "Add app", type="primary", key=f"save-{tag}"):
        try:
            if picture == KEEP and app:
                image = app.image
            elif picture == UPLOAD:
                if upload is None:
                    st.error("Choose a picture to upload.")
                    return
                image = images.save(state.config().images, upload.getvalue())
            else:
                image = "" if picture == AUTOMATIC else art.PREFIX + picture
            values: dict[str, Any] = {
                "name": name, "target_port": int(port), "framework": framework,
                "description": description, "category": category or "", "image": image,
                "everyone": access != "Chosen groups", "group_ids": chosen,
                "pass_identity": pass_identity, "preserve_host": preserve_host,
            }
            if app:
                apps.update(db, viewer.user, app.id, enabled=enabled, **values)
            else:
                apps.create(db, viewer.user, **values)
        except PortalError as error:
            st.error(str(error))
            return
        images.prune(state.config().images, {a.image for a in apps.every(db)})
        settings.request_check(db)
        parts.flash(f"{name} was saved.")
        st.rerun()
    if app:
        with remove.popover("Remove", width="stretch"):
            st.write(f"Remove {app.name} from the portal? The app itself keeps running.")
            if st.button("Remove", type="primary", key=f"remove-{tag}"):
                try:
                    apps.delete(db, viewer.user, app.id)
                except PortalError as error:
                    st.error(str(error))
                    return
                images.prune(state.config().images, {a.image for a in apps.every(db)})
                parts.flash(f"{app.name} was removed.")
                st.rerun()
