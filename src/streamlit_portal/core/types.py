"""The types every other module shares. Change these only on purpose.

Times are seconds since the epoch, in UTC, so SQLite, the gate and the UI agree
without parsing.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

type Role = Literal["admin", "member"]
type Framework = Literal["streamlit", "gradio", "marimo", "web"]
type HealthState = Literal["running", "slow", "offline", "unknown"]
type Exposure = Literal["local_only", "network", "unknown"]
type Reason = Literal[
    "ok", "no_session", "no_access", "disabled", "bad_origin", "password_change"
]


@dataclass(frozen=True, slots=True)
class User:
    id: int
    username: str
    full_name: str
    email: str
    role: Role
    active: bool
    must_change_password: bool
    group_ids: frozenset[int] = frozenset()

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    @property
    def display_name(self) -> str:
        return self.full_name or self.username


@dataclass(frozen=True, slots=True)
class Group:
    id: int
    name: str
    color: str


@dataclass(frozen=True, slots=True)
class App:
    """An app behind the gate. It has a port and no host: targets are always loopback."""

    id: int
    slug: str
    name: str
    description: str
    category: str
    image: str
    framework: Framework
    target_port: int
    public_port: int | None
    everyone: bool
    group_ids: frozenset[int]
    pass_identity: bool
    preserve_host: bool
    enabled: bool


@dataclass(frozen=True, slots=True)
class Session:
    id: int
    user_id: int
    created_at: float
    last_seen_at: float
    expires_at: float
    client_ip: str


@dataclass(frozen=True, slots=True)
class Health:
    app_id: int
    state: HealthState
    latency_ms: int | None
    checked_at: float
    since: float


@dataclass(frozen=True, slots=True)
class HealthBucket:
    """Half an hour of checks: the worst state seen and the average answer time."""

    start: float
    state: HealthState
    latency_ms: int | None


@dataclass(frozen=True, slots=True)
class FoundApp:
    port: int
    framework: Framework
    title: str
    process_name: str
    exposure: Exposure


@dataclass(frozen=True, slots=True)
class Decision:
    allowed: bool
    reason: Reason


@dataclass(frozen=True, slots=True)
class ActivityEvent:
    at: float
    actor_id: int | None
    kind: str
    app_id: int | None
    detail: str
