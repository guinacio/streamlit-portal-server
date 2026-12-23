"""The browser the end to end tests use: Edge or Chrome if installed, else Chromium."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from playwright.sync_api import Browser, Error, sync_playwright


@contextmanager
def open_browser() -> Iterator[Browser]:
    # Playwright gives every launch its own temporary profile.
    with sync_playwright() as playwright:
        for channel in ("msedge", "chrome", None):
            try:
                browser = playwright.chromium.launch(channel=channel)
            except Error:
                if channel is None:
                    raise
                continue
            yield browser
            browser.close()
            return
