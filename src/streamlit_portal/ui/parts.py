"""Pieces that several pages share. All text from people is escaped here."""

from __future__ import annotations

import base64
import time
from collections.abc import Sequence
from datetime import datetime, tzinfo
from html import escape
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import streamlit as st

from streamlit_portal.core import images
from streamlit_portal.core.types import (
    App,
    Exposure,
    Framework,
    Health,
    HealthBucket,
    HealthState,
)
from streamlit_portal.ui import art, state

STATE_NAMES: dict[HealthState, str] = {
    "running": "Running", "slow": "Slow", "offline": "Offline", "unknown": "Not checked yet",
}
FRAMEWORK_NAMES: dict[Framework, str] = {
    "streamlit": "Streamlit", "gradio": "Gradio", "marimo": "Marimo", "web": "Web app",
}
_COLORS: dict[HealthState, str] = {
    "running": "#23a06b", "slow": "#e8930c", "offline": "#c73a50", "unknown": "#c6d1df",
}
_FLASH = "portal_flash"


def zone() -> tzinfo | None:
    """The visitor's time zone, or this machine's when the browser does not say."""
    try:
        return ZoneInfo(st.context.timezone or "")
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None


def clock(at: float) -> str:
    """The time for today, the date and time for earlier days."""
    moment, now = datetime.fromtimestamp(at, zone()), datetime.now(zone())
    return moment.strftime("%H:%M" if moment.date() == now.date() else "%d %b %H:%M")


def ago(at: float) -> str:
    seconds = max(0, round(time.time() - at))
    for size, name in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            count = seconds // size
            return f"{count} {name}{'s' if count > 1 else ''} ago"
    return f"{seconds} seconds ago" if seconds != 1 else "1 second ago"


def health_state(app: App, health: dict[int, Health]) -> HealthState:
    found = health.get(app.id)
    return found.state if found else "unknown"


def flash(message: str) -> None:
    """Show a message after the next rerun, which closes the dialog it came from."""
    st.session_state[_FLASH] = message


def show_flash() -> None:
    if message := st.session_state.pop(_FLASH, None):
        st.toast(message, icon=":material/check:")


def heading(title: str, text: str) -> None:
    st.html(f'<div class="p-heading"><h1>{escape(title)}</h1><p>{escape(text)}</p></div>')


def cover(app: App) -> str:
    file = images.path(state.config().images, app.image)
    if file is None:
        return art.cover(app)
    data = base64.b64encode(file.read_bytes()).decode()
    return f'<img class="p-cover" alt="" src="data:image/webp;base64,{data}">'


def card_text(app: App, shown: HealthState) -> str:
    return (
        f'<div class="p-card p-{shown}">{cover(app)}'
        f"<h3>{escape(app.name)}</h3><p>{escape(app.description)}</p></div>"
    )


def status(shown: HealthState) -> str:
    return f'<span class="p-status p-{shown}"><i></i>{STATE_NAMES[shown]}</span>'


def strip(steps: Sequence[HealthBucket]) -> str:
    """The last 24 hours, one bar for each half hour. Taller bars are slower answers."""
    bars = []
    for number, step in enumerate(steps):
        if step.state == "unknown":
            height = 3
        elif step.state == "offline":
            height = 26
        else:
            height = min(26, 9 + round((step.latency_ms or 0) ** 0.5 / 3))
        bars.append(
            f'<rect x="{number * 5}" y="{28 - height}" width="3.5" height="{height}" '
            f'fill="{_COLORS[step.state]}"/>'
        )
    checked = [s for s in steps if s.state != "unknown"]
    fine = sum(s.state == "running" for s in checked)
    label = f"Last 24 hours: {fine} of {len(checked)} checked half hours without a problem"
    return art.picture(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 239 28">' + "".join(bars) + "</svg>",
        "p-strip", label,
    )


def latency(milliseconds: int) -> str:
    return f"{milliseconds} ms" if milliseconds < 1000 else f"{milliseconds / 1000:.1f} s"


def app_row(app: App, health: Health | None, steps: Sequence[HealthBucket]) -> str:
    shown: HealthState = health.state if health else "unknown"
    if not app.enabled:
        now, below = "Off", "turned off"
    elif health is None or shown == "unknown":
        now, below = "Waiting", "not checked yet"
    elif shown == "offline":
        now, below = "Offline", f"since {clock(health.since)}"
    else:
        now = latency(health.latency_ms or 0)
        below = f"slow since {clock(health.since)}" if shown == "slow" else "response"
    return (
        f'<div class="p-row p-{shown if app.enabled else "unknown"}"><div><b>{escape(app.name)}</b>'
        f"<small>{FRAMEWORK_NAMES[app.framework]} on port {app.target_port}</small></div>"
        f"<div>{escape(app.category) or '<small>No category</small>'}</div>"
        f'{strip(steps)}<div class="p-now"><b>{now}</b><small>{below}</small></div></div>'
    )


def fix(framework: Framework, port: int) -> tuple[str, str]:
    """How to make an app listen on this machine only: an explanation and the exact text."""
    if framework == "streamlit":
        return ("Start the app with this command. Use your own file name.",
                f"streamlit run app.py --server.address 127.0.0.1 --server.port {port}")
    if framework == "gradio":
        return ("Change the launch line of the app.",
                f'demo.launch(server_name="127.0.0.1", server_port={port})')
    if framework == "marimo":
        return ("Start the notebook with this command. Use your own file name. "
                "The portal does the sign-in, so marimo's own token is not needed.",
                f"marimo run notebook.py --host 127.0.0.1 --port {port} --no-token")
    return ("Set the listening address of the app to this, then restart it. "
            "Most servers call the option host, bind or listen.", "127.0.0.1")


def exposed(app: App, exposures: dict[int, Exposure]) -> bool:
    return exposures.get(app.target_port) == "network"
