"""Pictures for apps without an uploaded one: eight drawings in eight colours."""

from __future__ import annotations

import base64
from collections.abc import Callable
from html import escape

from streamlit_portal.core.types import App

PREFIX = "art:"
_PALETTES = (  # background, light, strong
    ("#dfe9ff", "#9db8f5", "#2456d6"),
    ("#e3f3ec", "#9bd0b9", "#1c7c56"),
    ("#fdeadf", "#f2b795", "#c8551b"),
    ("#e2f1f6", "#9cc9d8", "#17708c"),
    ("#eee9fb", "#bdb0e8", "#6247b8"),
    ("#fde8ee", "#efa9be", "#b8325b"),
    ("#e6eef0", "#a3bfc7", "#2f5d6b"),
    ("#f6f0dc", "#dcc88a", "#8a6a10"),
)


def picture(svg: str, css_class: str, alt: str = "") -> str:
    """``st.html`` removes inline SVG, so drawings travel as images."""
    data = base64.b64encode(svg.encode()).decode()
    return (
        f'<img class="{css_class}" alt="{escape(alt)}" src="data:image/svg+xml;base64,{data}">'
    )


def icon(paths: str, color: str, size: int = 24) -> str:
    return picture(
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" '
        f'viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="1.9" '
        f'stroke-linecap="round" stroke-linejoin="round"><path d="{paths}"/></svg>',
        "p-icon",
    )


DOOR = icon("M6 21V3h12v18M3 21h18M14 12v.2", "#1d4fd7")
WARNING = icon("M12 4l9 16H3zM12 10v4M12 17v.2", "#7a4300", 18)


def _rect(x: int, y: int, w: int, h: int, fill: str, opacity: float = 1) -> str:
    return f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{fill}" opacity="{opacity}"/>'


def _side(light: str, strong: str) -> str:
    lines = ((16, 36, 5), (30, 28, 4), (41, 33, 4), (52, 24, 4))
    return _rect(0, 0, 58, 132, light, 0.45) + "".join(
        _rect(10, y, w, h, strong, 0.5) for y, w, h in lines
    )


def _trend(light: str, strong: str) -> str:
    line = "M74 104l28-18 26 8 30-30 28 6 32-32 30 6"
    return (
        _side(light, strong) + _rect(74, 16, 70, 7, strong)
        + f'<path d="{line}V114H74z" fill="{light}" opacity=".6"/>'
        + f'<path d="{line}" fill="none" stroke="{strong}" stroke-width="3"/>'
    )


def _checklist(light: str, strong: str) -> str:
    page = _rect(26, 16, 86, 116, "#fff") + _rect(36, 28, 40, 6, light)
    page += "".join(_rect(36, y, w, 4, light) for y, w in ((46, 64), (58, 64), (70, 50)))
    ticks = "".join(f"M138 {y}l6 6 11-12" for y in (40, 70, 100))
    return (
        page + _rect(36, 86, 64, 14, strong, 0.22)
        + f'<path d="{ticks}" fill="none" stroke="{strong}" stroke-width="3"/>'
        + "".join(_rect(168, y, w, 6, light) for y, w in ((38, 68), (68, 52), (98, 62)))
    )


def _sliders(light: str, strong: str) -> str:
    rows = "".join(
        f'<path d="M76 {y}h164" stroke="{light}" stroke-width="4"/>'
        f'<path d="M76 {y}h{w}" stroke="{strong}" stroke-width="4"/>'
        f'<circle cx="{76 + w}" cy="{y}" r="7" fill="{strong}"/>'
        for y, w in ((30, 92), (54, 48), (78, 122))
    )
    return _side(light, strong) + rows + _rect(76, 98, 72, 18, strong)


def _heatmap(light: str, strong: str) -> str:
    shades = (0.15, 0.35, 0.6, 0.9, 0.9, 0.35, 0.9, 0.35, 0.6, 0.35, 0.15, 0.9)
    return "".join(
        _rect(22 + 31 * c, 16 + 26 * r, 26, 21, strong, shades[(c * 4 + r) % len(shades)])
        for c in range(7) for r in range(4)
    )


def _plan(light: str, strong: str) -> str:
    bars = (
        (68, 16, 62, strong), (138, 16, 40, light), (92, 40, 84, light), (184, 40, 52, strong),
        (68, 64, 44, light), (120, 64, 74, strong), (110, 88, 60, light), (178, 88, 58, light),
    )
    return "".join(_rect(20, y, 34, 8, strong, 0.45) for y in (20, 44, 68, 92)) + "".join(
        _rect(x, y, w, 16, fill) for x, y, w, fill in bars
    )


def _messages(light: str, strong: str) -> str:
    return (
        _rect(24, 18, 128, 26, "#fff") + _rect(110, 54, 126, 26, strong)
        + _rect(24, 90, 150, 26, "#fff") + _rect(34, 28, 90, 6, light)
        + _rect(34, 100, 112, 6, light) + _rect(122, 64, 84, 6, "#fff", 0.7)
    )


def _scatter(light: str, strong: str) -> str:
    dots = "".join(
        f'<circle cx="{34 + (i * 37) % 207}" cy="{64 + (i * 23) % 58}" r="{3 + i % 4}" '
        f'fill="{strong}" opacity="{0.35 + (i % 6) / 10:.2f}"/>'
        for i in range(24)
    )
    return (
        _rect(24, 14, 212, 34, "#fff") + _rect(34, 23, 70, 5, light)
        + _rect(34, 34, 110, 5, light) + dots
    )


def _table(light: str, strong: str) -> str:
    return "".join(
        _rect(24, y, 212, 13, "#fff") + _rect(30, y + 4, w, 5, light)
        + _rect(206, y + 3, 22, 7, strong, 0.5)
        for y, w in ((18, 60), (38, 91), (58, 72), (78, 103), (98, 84))
    )


DRAWINGS: dict[str, Callable[[str, str], str]] = {
    "Trend": _trend,
    "Checklist": _checklist,
    "Sliders": _sliders,
    "Heat map": _heatmap,
    "Plan": _plan,
    "Messages": _messages,
    "Scatter": _scatter,
    "Table": _table,
}


def cover(app: App) -> str:
    """The chosen drawing, or one picked by the app's number so neighbours differ."""
    names = list(DRAWINGS)
    chosen = app.image.removeprefix(PREFIX) if app.image.startswith(PREFIX) else ""
    name = chosen if chosen in DRAWINGS else names[(app.id - 1) % len(names)]
    background, light, strong = _PALETTES[(app.id - 1) % len(_PALETTES)]
    return picture(
        '<svg xmlns="http://www.w3.org/2000/svg" width="520" height="264" '
        f'viewBox="0 0 260 132"><rect width="260" height="132" fill="{background}"/>'
        f"{DRAWINGS[name](light, strong)}</svg>",
        "p-cover",
    )
