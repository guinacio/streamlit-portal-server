"""Finds out which framework answers on a local port."""

from __future__ import annotations

import html
import http.client
import json
import re

from ..core import ports
from ..core.types import Framework


def _get(port: int, path: str) -> tuple[int, str, bytes]:
    try:
        return ports.get(port, path, limit=2_000_000)
    except (OSError, http.client.HTTPException):
        return 0, "", b""


def _json(port: int, path: str) -> object:
    status, kind, body = _get(port, path)
    if status != 200 or "json" not in kind:
        return None
    try:
        return json.loads(body)
    except (ValueError, RecursionError):  # deeply nested JSON raises the second
        return None


def _title(page: bytes) -> str:
    """Every step looks at each byte once. One pattern for the whole element would take
    seconds on a page made of opening tags, and the gate waits for it."""
    opening = re.search(rb"<title(?:\s[^<>]{0,200})?>", page, re.IGNORECASE)
    if opening is None:
        return ""
    end = page.lower().find(b"</title", opening.end())
    if end < 0:
        return ""
    return _clean(html.unescape(page[opening.end():end].decode("utf-8", "replace")))


def _clean(title: str) -> str:
    return "".join(c for c in " ".join(title.split()) if c.isprintable())[:60]


def identify(port: int) -> tuple[Framework, str] | None:
    """The framework and page title, or None when nothing there serves web pages."""
    try:
        status, kind, page = ports.get(port, "/")
    except (OSError, http.client.HTTPException):
        return None
    title = _title(page)

    code, _, body = _get(port, "/_stcore/health")
    if code == 200 and body.strip() == b"ok":
        return "streamlit", "" if title == "Streamlit" else title
    config = _json(port, "/config")
    if isinstance(config, dict) and "components" in config and "version" in config:
        name = config.get("title")
        return "gradio", _clean(name) if isinstance(name, str) and name != "Gradio" else ""
    if _json(port, "/health") == {"status": "healthy"} and (
        b"marimo" in page.lower() or 300 <= status < 400
    ):
        return "marimo", "" if title == "marimo" else title
    if "text/html" in kind or 300 <= status < 400:
        return "web", title
    return None
