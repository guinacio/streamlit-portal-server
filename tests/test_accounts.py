from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest
from servers import checked

from streamlit_portal.core import activity, passwords, sessions, settings, throttle, users
from streamlit_portal.core.db import MIGRATIONS, Database
from streamlit_portal.core.errors import Invalid, NotAllowed
from streamlit_portal.core.types import User

PASSWORD = "plum tractor violin 42"


@pytest.mark.parametrize("password", [
    "short", "password1234", "Password2026!", "p4ssw0rd1234", "aaaaaaaaaaaaaa", "123456789012",
    "qwertyuiop12", "abababababab", "maria-likes-tea", "x" * 300,
])
def test_weak_passwords_are_refused(password: str) -> None:
    with pytest.raises(Invalid):
        passwords.check_rules(password, "maria")


@pytest.mark.parametrize("password", [PASSWORD, "Tr4mway-Lantern-Moss", "çãoçãoéíó tinta azul"])
def test_good_passwords_pass(password: str) -> None:
    passwords.check_rules(password, "maria")


def test_passwords_and_tokens_are_not_stored(db: Database, admin: User, tmp_path: Path) -> None:
    token = sessions.start(db, checked(db, admin), "10.0.0.1")
    db.connection().execute("PRAGMA wal_checkpoint(TRUNCATE)")
    stored = (tmp_path / "portal.db").read_bytes()
    assert PASSWORD.encode() not in stored
    assert token.encode() not in stored
    assert b"$argon2id$" in stored


def test_only_one_first_admin(db: Database, admin: User) -> None:
    with pytest.raises(NotAllowed):
        users.create_first_admin(db, "intruder", "", PASSWORD)


def test_sessions_expire_when_idle_and_at_the_end(
    db: Database, admin: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.save(db, admin, settings.Settings(session_idle_hours=2, session_max_days=1))
    token = sessions.start(db, checked(db, admin), "10.0.0.1")
    found = sessions.resolve(db, token, "10.0.0.1")
    assert found is not None and found[1] == admin
    start = time.time()

    monkeypatch.setattr(time, "time", lambda: start + 2 * 3600 + 5)
    assert sessions.resolve(db, token, "10.0.0.1") is None

    for hour in range(1, 24):
        monkeypatch.setattr(time, "time", lambda hour=hour: start + hour * 3600)
        sessions.touch(db, found[0])
        assert sessions.resolve(db, token, "10.0.0.1") is not None
    monkeypatch.setattr(time, "time", lambda: start + 24 * 3600 + 5)
    sessions.touch(db, found[0])
    assert sessions.resolve(db, token, "10.0.0.1") is None


def test_every_way_to_lose_a_session(db: Database, admin: User) -> None:
    user, _first = users.create(db, admin, username="ana")

    def signed_in() -> str:
        return sessions.start(db, checked(db, user), "10.0.0.1")

    token = signed_in()
    users.reset_password(db, admin, user.id)
    assert sessions.resolve(db, token, "10.0.0.1") is None

    token = signed_in()
    users.update(db, admin, user.id, full_name="", email="", role="member", active=False,
                 group_ids=[])
    assert sessions.resolve(db, token, "10.0.0.1") is None

    users.update(db, admin, user.id, full_name="", email="", role="member", active=True,
                 group_ids=[])
    one, two = signed_in(), signed_in()
    kept = sessions.resolve(db, one, "10.0.0.1")
    assert kept is not None
    assert sessions.end_all(db, user, user.id, keep=kept[0].id) == 1
    assert sessions.resolve(db, one, "10.0.0.1") and sessions.resolve(db, two, "10.0.0.1") is None
    with pytest.raises(NotAllowed):
        sessions.end_all(db, user, admin.id)
    users.delete(db, admin, user.id)
    assert sessions.resolve(db, one, "10.0.0.1") is None


def test_changing_the_password(db: Database, admin: User) -> None:
    user, first = users.create(db, admin, username="ana")
    assert user.must_change_password
    token = sessions.start(db, checked(db, user), "10.0.0.1")
    with pytest.raises(users.SignInFailed):
        users.change_own_password(db, user, "wrong", PASSWORD, "10.0.0.1")
    with pytest.raises(Invalid):
        users.change_own_password(db, user, first, first, "10.0.0.1")
    users.change_own_password(db, user, first, PASSWORD, "10.0.0.1")
    assert sessions.resolve(db, token, "10.0.0.1") is None
    changed = users.sign_in(db, "ANA", PASSWORD, "10.0.0.1").user
    assert not changed.must_change_password


def test_a_session_only_works_from_its_own_address(db: Database, admin: User) -> None:
    token = sessions.start(db, checked(db, admin), "10.0.0.1")
    assert sessions.resolve(db, token, "10.0.0.1") is not None
    assert sessions.resolve(db, token, "10.0.0.2") is None


def test_a_sign_in_does_not_outlive_the_password(db: Database, admin: User) -> None:
    """The password was right when it was checked, and changed before the session began."""
    early = users.sign_in(db, "root-admin", PASSWORD, "10.0.0.9")
    changed = users.change_own_password(db, admin, PASSWORD, "copper lantern moss 77", "10.0.0.1")
    with pytest.raises(users.SignInFailed):
        sessions.start(db, early, "10.0.0.9")
    assert sessions.start(db, changed, "10.0.0.1")
    assert PASSWORD not in repr(early) and early.password_hash not in repr(early)


def test_a_sign_in_does_not_outlive_the_account(db: Database, admin: User) -> None:
    user, first = users.create(db, admin, username="ana")
    early = users.sign_in(db, "ana", first, "10.0.0.9")
    users.update(db, admin, user.id, full_name="", email="", role="member", active=False,
                 group_ids=[])
    with pytest.raises(users.SignInFailed):
        sessions.start(db, early, "10.0.0.9")


def test_a_reset_during_a_password_change_wins(
    db: Database, admin: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    user, first = users.create(db, admin, username="ana")
    real, resets = passwords.hash_password, []

    def hash_password(password: str) -> str:
        if password == PASSWORD and not resets:
            resets.append(users.reset_password(db, admin, user.id))
        return real(password)

    monkeypatch.setattr(passwords, "hash_password", hash_password)
    with pytest.raises(users.SignInFailed):
        users.change_own_password(db, user, first, PASSWORD, "10.0.0.1")
    assert users.sign_in(db, "ana", resets[0], "10.0.0.1").user.must_change_password


def test_delays_grow_and_are_capped(db: Database) -> None:
    key = throttle.account_key("ana")
    now, waits = 1000.0, []
    for _ in range(12):
        assert throttle.attempt(db, [key], now) == 0
        blocked = db.connection().execute("SELECT blocked_until FROM throttle").fetchone()[0]
        waits.append(round(blocked - now))
        if waits[-1]:
            # Trying again too early is refused and does not add to the wait.
            assert throttle.attempt(db, [key], now) == waits[-1]
        now = blocked
    assert waits == [0, 0, 0, 0, 2, 4, 8, 16, 32, 60, 60, 60]


def test_guessing_is_slowed_and_survives_a_restart(db: Database, admin: User) -> None:
    for _ in range(5):
        with pytest.raises(users.SignInFailed):
            users.sign_in(db, "root-admin", "wrong wrong wrong", "10.0.0.9")
    again = Database(db.path)
    with pytest.raises(users.SignInFailed) as failed:
        users.sign_in(again, "root-admin", PASSWORD, "10.0.0.10")
    assert failed.value.wait > 0
    again.close()


def test_a_stranger_cannot_lock_out_a_known_address(db: Database, admin: User) -> None:
    sessions.start(db, checked(db, admin), "10.0.0.1")
    for _ in range(5):
        with pytest.raises(users.SignInFailed):
            users.sign_in(db, "root-admin", "wrong wrong wrong", "10.0.0.9")
    assert users.sign_in(db, "root-admin", PASSWORD, "10.0.0.1").user.id == admin.id


def test_an_address_is_slowed_across_accounts(db: Database, admin: User) -> None:
    for number in range(11):
        with pytest.raises(users.SignInFailed) as failed:
            users.sign_in(db, f"guess{number}", "wrong wrong wrong", "10.0.0.9")
        assert failed.value.wait == 0
    with pytest.raises(users.SignInFailed) as failed:
        users.sign_in(db, "root-admin", PASSWORD, "10.0.0.9")
    assert failed.value.wait > 0


def test_unknown_and_known_users_look_the_same(
    db: Database, admin: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    checked: list[str | None] = []
    real = passwords.verify

    def verify(stored: str | None, password: str) -> bool:
        checked.append(stored)
        return real(stored, password)

    monkeypatch.setattr(passwords, "verify", verify)
    messages = []
    for name in ("root-admin", "hunter2 typed here"):
        with pytest.raises(users.SignInFailed) as failed:
            users.sign_in(db, name, "wrong wrong wrong", "10.0.0.9")
        messages.append(str(failed.value))
    # Both run one real hash check, so the time does not tell them apart either.
    assert len(checked) == 2 and checked[1] is None
    assert messages[0] == messages[1]
    details = [e.detail for e, _ in activity.listing(db, admin, kinds=["sign_in_failed"])]
    assert not any("hunter2" in d for d in details)


def test_migrations_run_once_and_refuse_newer_files(tmp_path: Path) -> None:
    path = tmp_path / "sub" / "portal.db"
    db = Database(path)
    db.migrate()
    db.migrate()
    assert db.connection().execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
    db.connection().execute("PRAGMA user_version = 999")
    with pytest.raises(RuntimeError):
        db.migrate()
    db.close()


def test_a_failed_write_changes_nothing(db: Database, admin: User) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        users.create(db, admin, username="ana", group_ids=[404])
    assert users.by_username(db, "ana") is None
