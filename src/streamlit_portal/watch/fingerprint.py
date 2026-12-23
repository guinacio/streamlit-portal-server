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
        return ports.get(port, path)
    except (OSError, http.client.HTTPException):
        return 0, "", b""


def identify(port: int) -> tuple[Framework, str] | None:
    """The framework and page title, or None when nothing there serves web pages."""
    try:
        status, kind, page = ports.get(port, "/")
    except (OSError, http.client.HTTPException):
        return None
    found = re.search(rb"<title[^>]*>(.*?)</title>", page, re.IGNORECASE | re.DOTALL)
    title = " ".join(html.unescape(found[1].decode("utf-8", "replace")).split()) if found else ""
    title = "".join(c for c in title if c.isprintable())[:60]

    code, _, body = _get(port, "/_stcore/health")
    if code == 200 and body.strip() == b"ok":
        return "streamlit", "" if title == "Streamlit" else title
    code, content, body = _get(port, "/config")
    if code == 200 and "json" in content and b'"components"' in body and b'"version"' in body:
        return "gradio", "" if title == "Gradio" else title
    code, content, body = _get(port, "/health")
    if code == 200 and "json" in content:
        try:
            healthy = json.loads(body) == {"status": "healthy"}
        except ValueError:
            healthy = False
        if healthy and (b"marimo" in page.lower() or 300 <= status < 400):
            return "marimo", "" if title == "marimo" else title
    if "text/html" in kind or 300 <= status < 400:
        return "web", title
    return None
