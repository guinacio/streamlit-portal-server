"""For admins: limits that apply at once, and how this portal was started."""

from __future__ import annotations

from html import escape

import streamlit as st

from streamlit_portal import __version__
from streamlit_portal.core import apps, settings
from streamlit_portal.core.errors import PortalError
from streamlit_portal.ui import parts, state
from streamlit_portal.ui.identity import require


def show() -> None:
    viewer = require()
    db, config = state.db(), state.config()
    now = settings.load(db)
    parts.heading("Settings", "These apply at once.")

    if not config.tls_cert and not config.loopback_only:
        st.warning(
            "Connections are not encrypted. Someone on the same network could read passwords. "
            "Set tls_cert and tls_key in portal.toml to use HTTPS.",
            icon=":material/lock_open:",
        )
    form, facts = st.columns(2, gap="large")
    with form, st.form("settings", border=False):
        def number(name: str, label: str, help_text: str) -> int:
            low, high = settings.LIMITS[name]
            return int(st.number_input(label, low, high, getattr(now, name), step=1,
                                       help=help_text))

        changed = settings.Settings(
            session_idle_hours=number("session_idle_hours", "Sign out after hours without use",
                                      "Using an open app counts as use."),
            session_max_days=number("session_max_days", "Ask for the password again after days",
                                    "Counts from each sign-in, whatever happens in between. "
                                    "Applies to new sign-ins."),
            slow_ms=number("slow_ms", "Call an app slow above milliseconds",
                           "Measured by asking the app for a small page twice a minute."),
            activity_days=number("activity_days", "Keep activity for days",
                                 "Older events are deleted."),
        )
        if st.form_submit_button("Save", type="primary"):
            try:
                settings.save(db, viewer.user, changed)
                st.toast("Settings were saved.", icon=":material/check:")
            except PortalError as error:
                st.error(str(error))

    with facts:
        pool = settings.app_ports(db)
        used = sum(a.public_port is not None for a in apps.every(db))
        rows = {
            "Portal address": viewer.address.portal,
            "App addresses": f"<app>.{config.base_domain}"
            if config.base_domain else
            f"Ports {pool[0]} to {pool[-1]}, {used} of {len(pool)} used" if pool else "None",
            "Encryption": "On" if config.tls_cert else "Off",
            "Ports searched for apps": config.scan_ports,
            "Data folder": str(config.data_dir),
            "Version": __version__,
        }
        lines = "".join(f"<span>{escape(k)}</span><div>{escape(v)}</div>" for k, v in rows.items())
        st.html('<div class="p-side"><h2>How this portal was started</h2></div>'
                f'<div class="p-log p-facts">{lines}</div>')
        st.caption(f"Change these in {config.data_dir / 'portal.toml'} and restart the portal.")
