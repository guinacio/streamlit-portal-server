"""The public addresses people use, built in one place for the gate and the UI."""

from __future__ import annotations

from dataclasses import dataclass

from .types import App

_DEFAULT_PORTS = {"http": 80, "https": 443}


def split_host(value: str) -> tuple[str, int | None] | None:
    """Split a Host header into a lower-case name and a port. None when malformed."""
    value = value.strip().lower()
    if value.startswith("["):
        name, bracket, rest = value.partition("]")
        name += bracket
        if not bracket or (rest and not rest.startswith(":")):
            return None
        port = rest[1:]
    else:
        name, _, port = value.partition(":")
    if not name or (port and not (port.isascii() and port.isdigit())):
        return None
    if any(not (c.isascii() and (c.isalnum() or c in "-._[]:")) for c in name):
        return None
    return name, int(port) if port else None


@dataclass(frozen=True, slots=True)
class Address:
    """How this visitor reached the portal: scheme and host name, plus our own ports."""

    scheme: str
    hostname: str
    portal_port: int
    base_domain: str = ""

    def _origin(self, hostname: str, port: int) -> str:
        shown = "" if port == _DEFAULT_PORTS[self.scheme] else f":{port}"
        return f"{self.scheme}://{hostname}{shown}"

    @property
    def portal(self) -> str:
        inside = self.base_domain and self.hostname.endswith("." + self.base_domain)
        return self._origin(self.base_domain if inside else self.hostname, self.portal_port)

    def app(self, app: App) -> str | None:
        """The app's origin, or None when it has no public port yet."""
        if self.base_domain:
            return self._origin(f"{app.slug}.{self.base_domain}", self.portal_port)
        if app.public_port is None:
            return None
        return self._origin(self.hostname, app.public_port)
