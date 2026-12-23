"""How the gate tells the portal UI who is signed in.

The gate signs a session id, the public address and the time with a key made at
each start. The UI refuses anything unsigned or older than a minute, so another
local program cannot pretend to be the gate.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass

HEADER = "X-Portal-Identity"
VALID_FOR = 60.0


@dataclass(frozen=True, slots=True)
class Identity:
    session_id: int
    scheme: str
    hostname: str


def _signature(key: bytes, payload: bytes) -> str:
    return hmac.new(key, payload, hashlib.sha256).hexdigest()


def sign(key: bytes, identity: Identity, now: float | None = None) -> str:
    issued = time.time() if now is None else now
    payload = base64.urlsafe_b64encode(
        json.dumps([identity.session_id, identity.scheme, identity.hostname, issued]).encode()
    )
    return f"{payload.decode()}.{_signature(key, payload)}"


def verify(key: bytes, value: str, now: float | None = None) -> Identity | None:
    payload, _, signature = value.partition(".")
    expected = _signature(key, payload.encode())
    if not hmac.compare_digest(expected.encode(), signature.encode()):
        return None
    session_id, scheme, hostname, issued = json.loads(base64.urlsafe_b64decode(payload))
    age = (time.time() if now is None else now) - issued
    if not -5 <= age <= VALID_FOR:
        return None
    return Identity(session_id, scheme, hostname)
