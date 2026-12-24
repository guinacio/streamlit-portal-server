"""Start-up settings: defaults, then ``portal.toml`` in the data folder, then
``STREAMLIT_PORTAL_*`` environment variables, then command line options."""

from __future__ import annotations

import os
import sys
import tomllib
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import Any

from .core.errors import Invalid

PREFIX = "STREAMLIT_PORTAL_"


@dataclass(frozen=True, slots=True)
class Config:
    data_dir: Path
    # Address the gate listens on once an administrator exists.
    listen: str = "0.0.0.0"  # noqa: S104  the portal is meant to be reached from the network
    port: int = 8500
    # Each app gets one port from this pool.
    first_app_port: int = 9101
    app_port_count: int = 20
    # Set to serve apps as <app>.<base_domain> on one port instead of the pool.
    base_domain: str = ""
    # Extra names people use for this machine, separated by commas.
    hostnames: str = ""
    tls_cert: str = ""
    tls_key: str = ""
    # Local ports to look at when searching for apps.
    scan_ports: str = "2000-9999"

    @property
    def database(self) -> Path:
        return self.data_dir / "portal.db"

    @property
    def images(self) -> Path:
        return self.data_dir / "images"

    @property
    def scheme(self) -> str:
        return "https" if self.tls_cert else "http"

    @property
    def app_ports(self) -> list[int]:
        if self.base_domain:
            return []
        return list(range(self.first_app_port, self.first_app_port + self.app_port_count))

    @property
    def extra_hostnames(self) -> set[str]:
        return {name.strip().lower() for name in self.hostnames.split(",") if name.strip()}

    @property
    def loopback_only(self) -> bool:
        return self.listen in ("127.0.0.1", "localhost", "::1")

    def scan_range(self) -> set[int]:
        found: set[int] = set()
        for part in self.scan_ports.split(","):
            low, _, high = part.strip().partition("-")
            try:
                first, last = int(low), int(high or low)
            except ValueError:
                raise Invalid(f"scan_ports: {part.strip()!r} is not a port or range.") from None
            if not 1024 <= first <= last <= 65535:
                raise Invalid("scan_ports: use ports from 1024 to 65535, lowest first.")
            found.update(range(first, last + 1))
        return found

    def check(self) -> None:
        ports = [self.port, *self.app_ports]
        if not all(1 <= p <= 65535 for p in ports):
            raise Invalid("port, first_app_port and app_port_count must give valid ports.")
        if len(set(ports)) != len(ports):
            raise Invalid("The portal port cannot be inside the app port range.")
        if bool(self.tls_cert) != bool(self.tls_key):
            raise Invalid("Set tls_cert and tls_key together.")
        for path in (self.tls_cert, self.tls_key):
            if path and not Path(path).is_file():
                raise Invalid(f"TLS file not found: {path}")
        self.scan_range()


def default_data_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / "streamlit-portal"


def load(overrides: dict[str, Any] | None = None) -> Config:
    given = {k: v for k, v in (overrides or {}).items() if v is not None}
    data_dir = Path(
        given.pop("data_dir", None) or os.environ.get(f"{PREFIX}DATA_DIR") or default_data_dir()
    ).expanduser().resolve()
    config = Config(data_dir)
    kinds = {f.name: type(getattr(config, f.name)) for f in fields(Config)}
    del kinds["data_dir"]

    values: dict[str, Any] = {}
    file = data_dir / "portal.toml"
    if file.is_file():
        try:
            values.update(tomllib.loads(file.read_text(encoding="utf-8")))
        except tomllib.TOMLDecodeError as error:
            raise Invalid(f"{file}: {error}") from None
    for name in kinds:
        if (text := os.environ.get(PREFIX + name.upper())) is not None:
            values[name] = text
    values.update(given)

    for name, value in values.items():
        if name not in kinds:
            raise Invalid(f"Unknown setting: {name}")
        try:
            values[name] = kinds[name](value)
        except ValueError:
            raise Invalid(f"{name}: {value!r} is not a number.") from None
    if "base_domain" in values:
        values["base_domain"] = values["base_domain"].strip().lower().strip(".")
    config = replace(config, **values)
    config.check()
    return config
