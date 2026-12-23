"""The real command, a real Streamlit app and a real browser, from first start to restart."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from browser import open_browser
from playwright.sync_api import Browser, Page, expect
from servers import answers, free_block, is_open, wait_for
from test_frameworks import running

pytestmark = pytest.mark.e2e
ADMIN_PASSWORD = "plum tractor violin 42"
USER_PASSWORD = "copper lantern moss 77"


class Portal:
    def __init__(self, data: Path, port: int, scan: int) -> None:
        self.port = port
        self.url = f"http://localhost:{port}"
        self.log = data.parent / "portal.log"
        self._command = [sys.executable, "-u", "-m", "streamlit_portal", "--data-dir", str(data),
                         "--port", str(port), "--listen", "127.0.0.1"]
        self._env = os.environ | {
            "STREAMLIT_PORTAL_FIRST_APP_PORT": str(port + 1),
            "STREAMLIT_PORTAL_APP_PORT_COUNT": "3",
            "STREAMLIT_PORTAL_SCAN_PORTS": str(scan),
        }

    @contextmanager
    def running(self) -> Iterator[None]:
        with self.log.open("w") as log:
            process = subprocess.Popen(self._command, env=self._env, stdout=log,
                                       stderr=subprocess.STDOUT)
        try:
            wait_for(lambda: process.poll() is not None or answers(self.port), 60, "the portal")
            assert process.poll() is None, self.log.read_text()
            yield
        finally:
            process.terminate()
            process.wait(20)


def settle(page: Page) -> None:
    page.wait_for_timeout(800)


def sign_in(page: Page, username: str, password: str) -> None:
    page.get_by_label("Username").fill(username)
    page.get_by_label("Password").fill(password)
    page.get_by_role("button", name="Sign in").click()


@pytest.fixture(scope="module")
def browser() -> Iterator[Browser]:
    with open_browser() as found:
        yield found


def test_from_setup_to_restart(tmp_path: Path, browser: Browser) -> None:
    with running("streamlit") as app_port:
        portal = Portal(tmp_path / "data", free_block(4), app_port)
        admin_browser = browser.new_context(viewport={"width": 1440, "height": 1000})
        user_browser = browser.new_context(viewport={"width": 1440, "height": 1000})
        admin, user = admin_browser.new_page(), user_browser.new_page()
        for page in (admin, user):
            page.set_default_timeout(60_000)
        expect.set_options(timeout=60_000)

        with portal.running():
            # Until there is an administrator, only the portal port is open.
            assert not is_open(portal.port + 1)
            log = portal.log.read_text()
            code = re.search(r"Setup code: (\S+)", log)
            assert code is not None
            admin.goto(portal.url)
            admin.locator("[name=code]").fill(code[1])
            admin.get_by_label("Your name").fill("Ada Admin")
            admin.get_by_label("Username").fill("ada")
            admin.locator("[name=password]").fill(ADMIN_PASSWORD)
            admin.locator("[name=repeat]").fill(ADMIN_PASSWORD)
            admin.get_by_role("button", name="Create administrator").click()
            expect(admin.get_by_role("heading", name="The portal is ready")).to_be_visible()
            wait_for(lambda: is_open(portal.port + 1), 30, "the app ports")

            # A group and a user.
            admin.goto(f"{portal.url}/people")
            sign_in(admin, "ada", ADMIN_PASSWORD)
            admin.get_by_role("button", name="Add group").click()
            admin.get_by_role("dialog").get_by_label("Name").fill("Finance")
            admin.get_by_role("dialog").get_by_role("button", name="Save").click()
            expect(admin.get_by_text("1 group.")).to_be_visible()
            admin.get_by_role("button", name="Add user").click()
            dialog = admin.get_by_role("dialog")
            dialog.get_by_label("Username").fill("maria")
            dialog.get_by_label("Full name").fill("Maria Souza")
            dialog.get_by_role("combobox", name="Groups").click()
            admin.get_by_role("option", name="Finance").click()
            admin.keyboard.press("Escape")
            dialog.get_by_role("button", name="Add user").click()
            once = dialog.locator("code").inner_text().strip()

            # The running app was found. Add it for the group.
            admin.goto(f"{portal.url}/manage")
            admin.get_by_role("button", name="Add to the portal").click()
            dialog = admin.get_by_role("dialog")
            dialog.get_by_label("Name", exact=True).fill("Plain app")
            dialog.get_by_role("combobox", name="Groups").click()
            admin.get_by_role("option", name="Finance").click()
            admin.keyboard.press("Escape")
            dialog.get_by_role("button", name="Add app").click()
            expect(admin.get_by_text("1 of 1 apps are healthy")).to_be_visible()

            # The user replaces the one-time password and opens the app from the launcher.
            user.goto(portal.url)
            sign_in(user, "maria", once)
            user.locator("[name=current]").fill(once)
            user.locator("[name=password]").fill(USER_PASSWORD)
            user.locator("[name=repeat]").fill(USER_PASSWORD)
            user.get_by_role("button", name="Save password").click()
            expect(user.get_by_role("heading", name="Your apps")).to_be_visible()
            assert user.get_by_text("Manage apps").count() == 0
            with user_browser.expect_page() as opened:
                user.get_by_role("link", name="Open").click()
            app = opened.value
            assert app.url.startswith(f"http://localhost:{portal.port + 1}")
            app.get_by_label("Your name").fill("Maria")
            app.get_by_label("Your name").press("Enter")
            expect(app.get_by_text("Hello Maria")).to_be_visible()

            # A member who types an admin address gets no admin page.
            user.goto(f"{portal.url}/people")
            settle(user)
            assert user.get_by_text("Add user").count() == 0

        # A restart keeps people signed in.
        with portal.running():
            user.goto(portal.url)
            expect(user.get_by_role("heading", name="Your apps")).to_be_visible()
            app.reload()
            expect(app.get_by_label("Your name")).to_be_enabled()

            # Taking the group away closes the open app and hides the card.
            admin.goto(f"{portal.url}/people")
            admin.locator("[class*=st-key-person-]", has_text="maria").get_by_role(
                "button", name="Edit"
            ).click()
            dialog = admin.get_by_role("dialog")
            dialog.get_by_role("combobox", name="Groups").press("Backspace")
            dialog.get_by_role("button", name="Save").click()
            expect(app.get_by_label("Your name")).to_be_disabled()
            app.reload()
            expect(app.get_by_role("heading", name="You cannot open this app")).to_be_visible()
            user.reload()
            expect(user.get_by_text("You cannot open any app yet")).to_be_visible()

            user.goto(f"{portal.url}/logout")
            user.get_by_role("button", name="Sign out", exact=True).click()
            user.goto(portal.url)
            expect(user.get_by_role("heading", name="Sign in")).to_be_visible()

            admin.goto(f"{portal.url}/activity")
            expect(admin.get_by_text("Events are kept")).to_be_visible()
        assert "Traceback" not in portal.log.read_text()
