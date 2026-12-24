"""From a request to the place it is meant for: the portal, an app, or nowhere."""

from __future__ import annotations

import socket
import time
from collections.abc import Iterable, MutableMapping
from dataclasses import dataclass
from typing import Any, Literal

import psutil

from ..config import Config
from ..core import apps
from ..core.addresses import Address, split_host
from ..core.db import Database
from ..core.types import App

type Scope = MutableMapping[str, Any]


@dataclass(frozen=True, slots=True)
class Place:
    kind: Literal["portal", "app", "empty", "unknown_host"]
    address: Address
    # Scheme, host and port exactly as the browser sees them.
    origin: str
    host: str
    app: App | None = None
    # What stands for the app in this address: its port, or its name before the domain.
    # Taken from the request, so it says nothing about whether there is such an app.
    label: str = ""


def header(headers: Iterable[tuple[bytes, bytes]], name: bytes) -> str | None:
    """A header that must appear once. Repeated ones count as missing."""
    found = [value for key, value in headers if key.lower() == name]
    return found[0].decode("latin-1") if len(found) == 1 else None


class Resolver:
    def __init__(self, config: Config, db: Database) -> None:
        self.config = config
        self.db = db
        self._own_names: set[str] = set()
        self._read_at = float("-inf")

    def _names(self) -> set[str]:
        """Names and addresses this machine answers to. Anything else is refused,
        which stops a hostile website from pointing its own name here."""
        if time.monotonic() - self._read_at > 30:
            names = {"localhost", "127.0.0.1", "[::1]"} | self.config.extra_hostnames
            own = socket.gethostname().lower()
            names |= {own, f"{own}.local"}
            for addresses in psutil.net_if_addrs().values():
                for entry in addresses:
                    if entry.family == socket.AF_INET:
                        names.add(entry.address)
                    elif entry.family == socket.AF_INET6:
                        names.add(f"[{entry.address.partition('%')[0].lower()}]")
            if self.config.base_domain:
                names.add(self.config.base_domain)
            self._own_names, self._read_at = names, time.monotonic()
        return self._own_names

    def resolve(self, scope: Scope) -> Place:
        config = self.config
        raw = header(scope["headers"], b"host") or ""
        parsed = split_host(raw)
        name = parsed[0] if parsed else ""
        address = Address(config.scheme, name, config.port, config.base_domain)
        origin = f"{config.scheme}://{raw.lower()}"

        if config.base_domain and name.endswith("." + config.base_domain):
            slug = name.removesuffix("." + config.base_domain)
            app = apps.by_slug(self.db, slug)
            return Place("app" if app else "empty", address, origin, raw, app, slug)
        if name not in self._names():
            return Place("unknown_host", address, origin, raw)

        # The port comes from the socket, not from anything the browser sent.
        port = scope["server"][1]
        if port == config.port:
            return Place("portal", address, origin, raw)
        app = apps.by_public_port(self.db, port) if not config.base_domain else None
        return Place("app" if app else "empty", address, origin, raw, app, str(port))

    def app_at(self, label: str) -> App | None:
        """The app a label leads to."""
        if self.config.base_domain:
            return apps.by_slug(self.db, label)
        port = int(label) if label.isascii() and label.isdigit() and len(label) < 6 else 0
        return apps.by_public_port(self.db, port)
