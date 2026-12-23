"""Takes the README screenshots from a running ``tests/demo.py``.

    python tests/screenshots.py <portal url> <folder>
"""

from __future__ import annotations

import sys
from pathlib import Path

from browser import open_browser
from demo import PASSWORD
from playwright.sync_api import Page


def settle(page: Page, text: str) -> None:
    page.get_by_text(text).first.wait_for(timeout=60_000)
    page.wait_for_function(
        "() => !document.querySelector('[data-testid=stStatusWidget]')", timeout=30_000
    )
    page.evaluate("document.fonts.ready")
    page.wait_for_timeout(2500)


def main() -> None:
    url, folder = sys.argv[1], Path(sys.argv[2])
    folder.mkdir(parents=True, exist_ok=True)
    with open_browser() as browser:
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.goto(url)
        page.wait_for_selector("text=Sign in")
        page.screenshot(path=folder / "sign-in.png")
        page.get_by_label("Username").fill("marina")
        page.get_by_label("Password").fill(PASSWORD)
        page.get_by_role("button", name="Sign in").click()
        settle(page, "Sales forecast")
        page.screenshot(path=folder / "apps.png")
        for name, link, text in (
            ("manage", "manage", "Last 24 hours"), ("people", "people", "Helena Prado"),
            ("activity", "activity", "Events are kept"), ("settings", "settings", "How this"),
        ):
            page.goto(f"{url}/{link}")
            settle(page, text)
            if name == "activity":
                page.locator("[data-testid=stDataFrame] canvas").first.wait_for(timeout=60_000)
                page.wait_for_timeout(1500)
            page.screenshot(path=folder / f"{name}.png")
        page.goto(f"{url}/manage")
        settle(page, "Last 24 hours")
        page.get_by_role("button", name="Edit").nth(2).click()
        settle(page, "Who can open it")
        page.screenshot(path=folder / "edit-app.png")

        phone = browser.new_context(
            viewport={"width": 390, "height": 844}, storage_state=page.context.storage_state()
        ).new_page()
        for name, link, text in (("phone", "", "Sales forecast"),
                                 ("phone-manage", "manage", "apps are healthy")):
            phone.goto(f"{url}/{link}")
            settle(phone, text)
            phone.screenshot(path=folder / f"{name}.png")


if __name__ == "__main__":
    main()
