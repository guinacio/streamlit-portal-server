"""What is removed, rewritten and added on the way through. Pure functions only."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from urllib.parse import quote

from ..core.addresses import Address
from ..core.types import App, User

type RawHeaders = list[tuple[bytes, bytes]]

SESSION_COOKIE = "portal_session"
# Browsers refuse this name from a script that adds a path or a domain. It needs HTTPS
# and one host, so it cannot be used with base_domain.
HOST_SESSION_COOKIE = "__Host-portal_session"
FORM_COOKIE = "portal_form"
_OWN_COOKIES = {SESSION_COOKIE, HOST_SESSION_COOKIE.lower(), FORM_COOKIE}
_PATH_PART = re.compile(r"[\w.~%!$&'()*+,=:@-]+", re.ASCII)
_PREFIXED = re.compile(r"app\d+_", re.IGNORECASE)

_HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-connection", "proxy-authenticate",
    "proxy-authorization", "te", "trailer", "transfer-encoding", "upgrade",
}
# Set by proxies to state facts about the visitor. Only this gate may state them.
_CLAIMS = {
    "forwarded", "x-real-ip", "x-client-ip", "true-client-ip", "x-original-url",
    "x-rewrite-url", "x-original-host", "x-host", "remote-user", "x-remote-user", "x-user",
    "x-auth-user", "x-authenticated-user", "x-cluster-client-ip", "cf-connecting-ip",
}
_CLAIM_PREFIXES = (
    "x-forwarded-", "x-portal-", "x-auth-request-", "x-webauth-", "x-authentik-",
    "remote-", "tailscale-", "cf-access-",
)
# These act on the whole host, so one app could sign people out of the portal.
_HOST_WIDE = {"clear-site-data", "strict-transport-security", "alt-svc"}


@dataclass(frozen=True, slots=True)
class Upstream:
    """Where a request is going. ``app`` is None for the portal's own UI."""

    port: int
    app: App | None = None

    @property
    def local_origin(self) -> str:
        return f"http://localhost:{self.port}"

    @property
    def cookie_prefix(self) -> str:
        return f"app{self.app.id if self.app else 0}_"


@dataclass(frozen=True, slots=True)
class Visit:
    """What the browser used, as checked by the gate."""

    scheme: str
    host: str
    client_ip: str

    @property
    def origin(self) -> str:
        return f"{self.scheme}://{self.host.lower()}"


def cookie_pairs(headers: Iterable[tuple[bytes, bytes]]) -> list[tuple[str, str]]:
    pairs = []
    for name, value in headers:
        if name.lower() == b"cookie":
            for part in value.decode("latin-1").split(";"):
                key, equals, content = part.strip().partition("=")
                if equals:
                    pairs.append((key.strip(), content.strip()))
    return pairs


def session_cookie(address: Address) -> str:
    alone = address.scheme == "https" and not address.base_domain
    return HOST_SESSION_COOKIE if alone else SESSION_COOKIE


def expire_session(address: Address, path: str) -> RawHeaders:
    """Remove the session cookie wherever a script could have put one that is sent to
    ``path``. A script cannot replace the real one, but it can add a second one beside
    it, on another path or for the whole domain."""
    name = session_cookie(address)
    if name == HOST_SESSION_COOKIE:
        return [(b"set-cookie", f"{name}=; Path=/; Max-Age=0; Secure; HttpOnly".encode())]
    paths, parent = ["/"], ""
    for part in path.strip("/").split("/")[:6]:
        if not _PATH_PART.fullmatch(part):
            break
        parent += "/" + part
        paths += [parent, parent + "/"]
    domains = dict.fromkeys(["", address.hostname, address.base_domain])
    return [
        (b"set-cookie", (f"{name}=; Path={place}; Max-Age=0"
                         + (f"; Domain={domain}" if domain else "")).encode("latin-1"))
        for place in paths for domain in domains
    ]


def _is_claim(name: str) -> bool:
    # Many servers read X_Forwarded_For and X-Forwarded-For as the same header.
    name = name.replace("_", "-")
    return name in _CLAIMS or name.startswith(_CLAIM_PREFIXES)


def _dropped(headers: RawHeaders) -> set[str]:
    named = {
        token.strip().lower()
        for key, value in headers
        if key.lower() == b"connection"
        for token in value.decode("latin-1").split(",")
    }
    return _HOP_BY_HOP | named


def _app_cookies(headers: RawHeaders, prefix: str) -> str:
    """The cookies an app may see: its own, and the ones scripts set without a prefix."""
    own: dict[str, str] = {}
    shared: list[tuple[str, str]] = []
    for name, value in cookie_pairs(headers):
        if name.lower() in _OWN_COOKIES:
            continue
        if name.startswith(prefix):
            own.setdefault(name.removeprefix(prefix), value)
        elif not _PREFIXED.match(name):
            shared.append((name, value))
    pairs = [*own.items(), *((n, v) for n, v in shared if n not in own)]
    return "; ".join(f"{n}={v}" for n, v in pairs)


def request_headers(
    headers: RawHeaders, upstream: Upstream, visit: Visit, user: User | None,
    extra: Iterable[tuple[str, str]] = (),
) -> tuple[RawHeaders, str, str | None]:
    """Headers for the app, plus the Host and Origin to use."""
    dropped = _dropped(headers) | {"host", "origin", "cookie", "expect"}
    result: RawHeaders = []
    has_origin = False
    preserve = upstream.app is not None and upstream.app.preserve_host
    for key, value in headers:
        name = key.decode("latin-1").lower()
        has_origin = has_origin or name == "origin"
        if name in dropped or _is_claim(name):
            continue
        if name == "referer" and not preserve:
            text = value.decode("latin-1")
            if text.lower().startswith(visit.origin + "/"):
                value = (upstream.local_origin + text[len(visit.origin):]).encode("latin-1")
        result.append((name.encode("latin-1"), value))

    if cookies := _app_cookies(headers, upstream.cookie_prefix):
        result.append((b"cookie", cookies.encode("latin-1")))

    _, _, port = visit.host.rpartition(":")
    facts = [
        ("x-forwarded-for", visit.client_ip),
        ("x-forwarded-host", visit.host),
        ("x-forwarded-proto", visit.scheme),
        ("x-forwarded-port", port if port.isdigit() else
         ("443" if visit.scheme == "https" else "80")),
    ]
    if user is not None and upstream.app is not None and upstream.app.pass_identity:
        # Percent-encoded, because header values cannot hold every character of a name.
        facts += [
            ("x-portal-user", quote(user.username, safe="@")),
            ("x-portal-name", quote(user.display_name, safe=" ")),
            ("x-portal-email", quote(user.email, safe="@+")),
        ]
    result += [(k.encode(), v.encode("latin-1")) for k, v in (*facts, *extra)]

    host = visit.host if preserve else f"localhost:{upstream.port}"
    origin = (visit.origin if preserve else upstream.local_origin) if has_origin else None
    return result, host, origin


def _set_cookie(value: str, prefix: str) -> str | None:
    """Rewrite one Set-Cookie value, or return None to drop it."""
    pair, *attributes = [part.strip() for part in value.split(";")]
    name, equals, content = pair.partition("=")
    name = name.strip()
    # A nameless cookie "=portal_session=x" reaches the server as portal_session.
    if not equals or not name or name.lower() in _OWN_COOKIES or _PREFIXED.match(name):
        return None
    kept = [a for a in attributes if a.partition("=")[0].strip().lower() != "domain"]
    # Browsers also accept a value here, as in "HttpOnly=1".
    if any(a.partition("=")[0].strip().lower() == "httponly" for a in kept):
        name = prefix + name
    return "; ".join([f"{name}={content}", *kept])


def response_headers(headers: RawHeaders, upstream: Upstream, visit: Visit) -> RawHeaders:
    dropped = _dropped(headers) | _HOST_WIDE
    result: RawHeaders = []
    for key, value in headers:
        name = key.decode("latin-1").lower()
        if name in dropped:
            continue
        if name == "set-cookie":
            rewritten = _set_cookie(value.decode("latin-1"), upstream.cookie_prefix)
            if rewritten is None:
                continue
            value = rewritten.encode("latin-1")
        elif name in ("location", "content-location"):
            value = _public_url(value.decode("latin-1"), upstream, visit).encode("latin-1")
        result.append((name.encode("latin-1"), value))
    if upstream.app is None:
        result += [
            (b"x-frame-options", b"DENY"),
            (b"content-security-policy", b"frame-ancestors 'none'"),
            (b"referrer-policy", b"same-origin"),
        ]
    else:
        # Browsers apply this together with a policy the app sends itself.
        result.append((b"content-security-policy", b"frame-ancestors 'self'"))
    return result


def _public_url(url: str, upstream: Upstream, visit: Visit) -> str:
    """Point redirects to the app's private address back at its public one."""
    local = re.match(
        rf"(?:https?:)?//(?:localhost|127\.0\.0\.1|\[::1\]|0\.0\.0\.0):{upstream.port}"
        r"(?=[/?#]|$)", url, re.IGNORECASE,
    )
    return visit.origin + url[local.end():] if local else url
