"""Argon2id hashing and the password rules."""

from __future__ import annotations

import re

from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error, InvalidHashError

from .errors import Invalid

MIN_LENGTH = 12
MAX_LENGTH = 256

_hasher = PasswordHasher()
# Checked when the username is unknown, so both cases take the same time.
_DECOY = _hasher.hash("no account has this password")

_COMMON_WORDS = {
    "abc", "abcdef", "abcdefg", "abcdefgh", "abcdefghijkl", "admin", "adminadmin",
    "administrator", "changeme", "correcthorsebatterystaple", "default", "dragon",
    "football", "guest", "hello", "iloveyou", "letmein", "login", "master", "monkey",
    "passphrase", "password", "passwordpassword", "portal", "princess", "qwerty",
    "qwertyuiop", "qwertyuiopasdfghjkl", "root", "secret", "senha", "streamlit",
    "streamlitportal", "sunshine", "superman", "test", "user", "welcome", "welcometo",
}
_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a",
                       "$": "s", "!": "i"})


def check_rules(password: str, username: str = "") -> None:
    if len(password) < MIN_LENGTH:
        raise Invalid(f"Use at least {MIN_LENGTH} characters.")
    if len(password) > MAX_LENGTH:
        raise Invalid(f"Use at most {MAX_LENGTH} characters.")
    lowered = password.lower()
    # "Password2026!" and "p4ssw0rd1234" are both the word "password" with decoration.
    plain = re.sub(r"^[\W\d_]+|[\W\d_]+$", "", lowered)
    decoded = re.sub(r"[\W\d_]+", "", plain.translate(_LEET))
    if (
        len(set(lowered)) < 5
        or not plain
        or plain in _COMMON_WORDS
        or decoded in _COMMON_WORDS
    ):
        raise Invalid("This password is too easy to guess. Try a few unrelated words.")
    if len(username) >= 3 and username.lower() in lowered:
        raise Invalid("Leave your username out of the password.")


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify(stored: str | None, password: str) -> bool:
    if len(password) > MAX_LENGTH:
        password, stored = "", None
    try:
        matches = _hasher.verify(stored or _DECOY, password)
    except (Argon2Error, InvalidHashError):
        return False
    return matches and stored is not None
