"""The few pages the gate draws itself: setup, sign-in, password, sign-out and notices."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import secrets
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import FastAPI, Form, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from jinja2 import Environment, FileSystemLoader
from starlette.types import Message, Receive, Send

from ..config import Config
from ..core import passwords, sessions, throttle, users
from ..core.access import can_open
from ..core.db import Database
from ..core.errors import PortalError
from ..core.settings import load as load_settings
from ..core.types import Session, User
from .guard import live_sessions, origin_ok, session_of
from .headers import FORM_COOKIE, expire_session, session_cookie
from .resolve import Place, Resolver, Scope

ASSETS = Path(__file__).parent.parent / "assets"
FONTS = ((400, "selawk.ttf"), (600, "selawksb.ttf"), (700, "selawkb.ttf"))
PATHS = {"/login", "/logout", "/setup", "/password", "/_gate/health"}
# The forms are a few short fields. Anyone may send one, so little is read, and not for long.
MAX_FORM = 64 * 1024
FORM_WITHIN = 15.0

_templates = Environment(
    loader=FileSystemLoader(Path(__file__).parent / "templates"), autoescape=True
)


def render(place: Place, template: str, status: int = 200, **values: Any) -> HTMLResponse:
    nonce = secrets.token_urlsafe(16)
    address = place.address
    known = place.kind != "unknown_host"
    portal = address.portal if known else ""
    # Signing in ends with a redirect to an app's own address, which form-action covers.
    targets = f"{address.scheme}://{address.hostname}:*" if known else ""
    if known and address.base_domain:
        targets += f" {address.scheme}://*.{address.base_domain}:*"
    html = _templates.get_template(template).render(
        nonce=nonce, portal=portal, fonts=FONTS if known else (), **values
    )
    return HTMLResponse(html, status, headers={
        "Content-Security-Policy": (
            f"default-src 'none'; style-src 'nonce-{nonce}'; img-src data:; "
            f"font-src {portal or chr(39) + 'none' + chr(39)}; "
            f"form-action 'self' {targets}; frame-ancestors 'none'; base-uri 'none'"
        ),
        "Cache-Control": "no-store",
        "Referrer-Policy": "same-origin",
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
    })


def notice(
    place: Place, status: int, heading: str, message: str,
    action: tuple[str, str] | None = None, refresh: int | None = None,
) -> HTMLResponse:
    return render(place, "notice.html", status, heading=heading, message=message,
                  action=action, refresh=refresh)


def login_url(place: Place, path: str) -> str:
    """The sign-in page, with where to go afterwards: ``/page``, or ``9101/path`` for an
    app. Visitors see this before they sign in, so it does not name the app."""
    return f"{place.address.portal}/login?{urlencode({'next': place.label + path})}"


async def _small_body(receive: Receive) -> bytes | None:
    """The whole body, or None when it is too long or the browser went away."""
    body = b""
    while True:
        message = await receive()
        part: bytes = message.get("body", b"")
        body += part
        if message["type"] != "http.request" or len(body) > MAX_FORM:
            return None
        if not message.get("more_body"):
            return body


class Pages:
    def __init__(
        self, config: Config, db: Database, resolver: Resolver, on_setup: Callable[[], None]
    ) -> None:
        self.config = config
        self.db = db
        self.resolver = resolver
        self.on_setup = on_setup
        self.setup_code = "-".join(
            "".join(secrets.choice("ABCDEFGHJKMNPQRSTUVWXYZ23456789") for _ in range(4))
            for _ in range(3)
        )
        self._form_key = secrets.token_bytes(32)
        # Each check uses 64 MB. Two at a time keeps a burst of sign-ins from filling memory.
        self._checks = asyncio.Semaphore(2)
        self.api = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
        self._routes()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Check where a form comes from and how long it is before anything parses it."""
        if scope["method"] != "POST":
            return await self.api(scope, receive, send)
        place: Place = scope["portal.place"]

        async def refuse(status: int, message: str) -> None:
            await notice(place, status, "Request refused", message)(scope, receive, send)

        if not origin_ok(scope, place):
            return await refuse(403, "This form was sent from another address.")
        try:
            async with asyncio.timeout(FORM_WITHIN):
                body = await _small_body(receive)
        except TimeoutError:
            return await refuse(408, "The form took too long to arrive.")
        if body is None:
            return await refuse(413, "The form is too long.")
        whole: list[Message] = [{"type": "http.request", "body": body, "more_body": False}]

        async def replay() -> Message:
            return whole.pop() if whole else await receive()

        await self.api(scope, replay, send)

    # Form tokens: a random cookie, and its signature inside the form.

    def _signed(self, cookie: str) -> str:
        return hmac.new(self._form_key, cookie.encode(), hashlib.sha256).hexdigest()

    def _form(
        self, request: Request, template: str, status: int = 200, **values: Any
    ) -> HTMLResponse:
        place: Place = request.scope["portal.place"]
        cookie = request.cookies.get(FORM_COOKIE) or secrets.token_urlsafe(32)
        page = render(place, template, status, form_token=self._signed(cookie), **values)
        page.set_cookie(FORM_COOKIE, cookie, httponly=True, samesite="strict",
                        secure=self.config.scheme == "https")
        return page

    def _form_error(self, request: Request, token: str) -> str | None:
        cookie = request.cookies.get(FORM_COOKIE, "")
        if not cookie:
            return "Your browser did not send a cookie. Allow cookies for this site and try again."
        if not hmac.compare_digest(self._signed(cookie).encode(), token.encode()):
            return "This page was out of date. Try again."
        return None

    # Session cookie

    def _with_session(self, response: Response, place: Place, token: str) -> Response:
        response.set_cookie(
            session_cookie(place.address), token, httponly=True, samesite="lax",
            secure=self.config.scheme == "https",
            max_age=load_settings(self.db).session_max_days * 86400,
            domain=self._cookie_domain(place),
        )
        return response

    def _cookie_domain(self, place: Place) -> str | None:
        base = self.config.base_domain
        return base if base and place.address.portal.split("://")[1].startswith(base) else None

    def _next_url(self, place: Place, user: User, target: str) -> str:
        """Always an address of ours: the origin is built here, only the path is taken over."""
        label, _, path = target.partition("/")
        path = "/" + "".join(c for c in path if c.isprintable() and c not in "\\ ")
        if user.must_change_password:
            return f"{place.address.portal}/password?{urlencode({'next': target})}"
        if label:
            app = self.resolver.app_at(label)
            origin = place.address.app(app) if app and can_open(user, app).allowed else None
            return f"{origin}{path}" if origin else f"{place.address.portal}/"
        return f"{place.address.portal}{path}"

    def _signed_in(self, request: Request) -> tuple[Session, User] | None:
        return session_of(self.db, request.scope, request.scope["portal.place"])

    def _routes(self) -> None:
        api = self.api
        db = self.db

        @api.get("/_gate/health")
        async def health() -> Response:
            return Response("ok", media_type="text/plain")

        @api.get("/_gate/fonts/{name}")
        async def font(name: str) -> Response:
            if name not in {file for _, file in FONTS}:
                return Response(status_code=404)
            # App addresses are other origins, and their notices use these fonts too.
            return FileResponse(ASSETS / "fonts" / name, media_type="font/ttf", headers={
                "Access-Control-Allow-Origin": "*", "Cache-Control": "public, max-age=604800",
            })

        @api.get("/setup")
        async def setup_page(request: Request) -> Response:
            if users.any_exist(db):
                return RedirectResponse("/login", 303)
            return self._form(request, "setup.html", min_length=passwords.MIN_LENGTH)

        @api.post("/setup")
        async def setup(
            request: Request,
            form_token: Annotated[str, Form()] = "",
            code: Annotated[str, Form()] = "",
            full_name: Annotated[str, Form()] = "",
            username: Annotated[str, Form()] = "",
            password: Annotated[str, Form()] = "",
            repeat: Annotated[str, Form()] = "",
        ) -> Response:
            if users.any_exist(db):
                return RedirectResponse("/login", 303)

            def again(error: str, status: int = 400) -> Response:
                return self._form(
                    request, "setup.html", status, error=error, code=code,
                    full_name=full_name, username=username, min_length=passwords.MIN_LENGTH,
                )

            if error := self._form_error(request, form_token):
                return again(error, 403)
            if (wait := throttle.attempt(db, ["setup"])) > 0:
                return again(f"Too many attempts. Try again in {round(wait) or 1} seconds.", 429)
            given = code.strip().upper()
            if not hmac.compare_digest(given.encode(), self.setup_code.encode()):
                return again("That is not the setup code. It is printed in the terminal.", 403)
            throttle.succeeded(db, ["setup"])
            if password != repeat:
                return again("The two passwords are different.")
            try:
                async with self._checks:
                    await asyncio.to_thread(
                        users.create_first_admin, db, username, full_name, password
                    )
            except PortalError as error:
                return again(str(error))
            self.on_setup()
            return notice(
                request.scope["portal.place"], 200, "The portal is ready",
                "It is now opening on the network. Sign in to add your first app.",
                ("Sign in", "/login"),
            )

        @api.get("/login")
        async def login_page(request: Request, next: str = "/") -> Response:
            place: Place = request.scope["portal.place"]
            if found := self._signed_in(request):
                return RedirectResponse(self._next_url(place, found[1], next), 303)
            return self._form(request, "login.html", next=next)

        @api.post("/login")
        async def login(
            request: Request,
            form_token: Annotated[str, Form()] = "",
            username: Annotated[str, Form()] = "",
            password: Annotated[str, Form()] = "",
            next: Annotated[str, Form()] = "/",
        ) -> Response:
            place: Place = request.scope["portal.place"]

            def again(error: str, status: int) -> Response:
                return self._form(
                    request, "login.html", status, error=error, next=next, username=username
                )

            if error := self._form_error(request, form_token):
                return again(error, 403)
            client_ip = request.client.host if request.client else ""
            try:
                async with self._checks:
                    checked = await asyncio.to_thread(
                        users.sign_in, db, username, password, client_ip
                    )
                token = sessions.start(db, checked, client_ip)
            except users.SignInFailed as failed:
                return again(str(failed), 429 if failed.wait else 401)
            if old := self._signed_in(request):
                sessions.end(db, *old)
            url = self._next_url(place, checked.user, next)
            return self._with_session(RedirectResponse(url, 303), place, token)

        @api.get("/password")
        async def password_page(request: Request, next: str = "/") -> Response:
            found = self._signed_in(request)
            if found is None:
                return RedirectResponse(login_url(request.scope["portal.place"], "/password"), 303)
            return self._form(
                request, "password.html", next=next, forced=found[1].must_change_password,
                username=found[1].username, min_length=passwords.MIN_LENGTH,
            )

        @api.post("/password")
        async def password_change(
            request: Request,
            form_token: Annotated[str, Form()] = "",
            current: Annotated[str, Form()] = "",
            password: Annotated[str, Form()] = "",
            repeat: Annotated[str, Form()] = "",
            next: Annotated[str, Form()] = "/",
        ) -> Response:
            place: Place = request.scope["portal.place"]
            found = self._signed_in(request)
            if found is None:
                return RedirectResponse("/login", 303)
            user = found[1]

            def again(error: str, status: int = 400) -> Response:
                return self._form(
                    request, "password.html", status, error=error, next=next,
                    forced=user.must_change_password, username=user.username,
                    min_length=passwords.MIN_LENGTH,
                )

            if error := self._form_error(request, form_token):
                return again(error, 403)
            if password != repeat:
                return again("The two new passwords are different.")
            client_ip = request.client.host if request.client else ""
            try:
                async with self._checks:
                    changed = await asyncio.to_thread(
                        users.change_own_password, db, user, current, password, client_ip
                    )
                token = sessions.start(db, changed, client_ip)
            except users.SignInFailed as failed:
                if failed.wait:
                    return again(str(failed), 429)
                return again("The current password is wrong.", 403)
            except PortalError as error:
                return again(str(error))
            url = self._next_url(place, changed.user, next)
            return self._with_session(RedirectResponse(url, 303), place, token)

        @api.get("/logout")
        async def logout_page(request: Request) -> Response:
            if not live_sessions(db, request.scope, request.scope["portal.place"]):
                return RedirectResponse("/login", 303)
            return self._form(request, "logout.html")

        @api.post("/logout")
        async def logout(
            request: Request,
            form_token: Annotated[str, Form()] = "",
            everywhere: Annotated[str, Form()] = "",
        ) -> Response:
            place: Place = request.scope["portal.place"]
            if error := self._form_error(request, form_token):
                return self._form(request, "logout.html", 403, error=error)
            # With a planted cookie there are two. Signing out has to work then too, but
            # only the person's own account may be signed out everywhere.
            live = live_sessions(db, request.scope, place)
            for session, user in live:
                sessions.end(db, session, user)
                if everywhere and len(live) == 1:
                    sessions.end_all(db, user, user.id)
            response = RedirectResponse("/login", 303)
            response.raw_headers += expire_session(place.address, request.scope["path"])
            return response
