from __future__ import annotations

import itertools
from dataclasses import replace

import pytest

from streamlit_portal.core import apps, groups, users
from streamlit_portal.core.access import can_open
from streamlit_portal.core.db import Database
from streamlit_portal.core.errors import Invalid, NotAllowed
from streamlit_portal.core.types import App, User

USER = User(1, "ana", "", "", "member", True, False, frozenset({1}))
APP = App(1, "a", "A", "", "", "", "web", 9000, 9101, False, frozenset({1}), False, False, True)


@pytest.mark.parametrize(
    ("role", "in_group", "everyone", "active", "enabled"),
    list(itertools.product(["admin", "member"], *[[True, False]] * 4)),
)
def test_every_combination(
    role: str, in_group: bool, everyone: bool, active: bool, enabled: bool
) -> None:
    user = replace(USER, role=role, active=active, group_ids=frozenset({1} if in_group else {2}))
    app = replace(APP, everyone=everyone, enabled=enabled)
    decision = can_open(user, app)
    if not active:
        assert decision.reason == "no_session"
    elif not enabled:
        assert decision.reason == "disabled"
    elif role == "admin" or in_group or everyone:
        assert decision.reason == "ok"
    else:
        assert decision.reason == "no_access"
    assert decision.allowed == (decision.reason == "ok")


def test_nobody_and_one_time_passwords_get_nothing() -> None:
    assert can_open(None, APP).reason == "no_session"
    assert can_open(None, None).reason == "no_session"
    forced = replace(USER, must_change_password=True)
    assert can_open(forced, APP).reason == "password_change"
    assert can_open(forced, None).reason == "password_change"


def test_admin_actions_check_the_role_again(db: Database, admin: User) -> None:
    second, _ = users.create(db, admin, username="second", role="admin")
    with db.write() as conn:
        conn.execute("UPDATE users SET must_change_password = 0")
    stale = replace(second, must_change_password=False)
    groups.create(db, stale, "Works", "blue")
    users.update(db, admin, second.id, full_name="", email="", role="member", active=True,
                 group_ids=[])
    # ``stale`` still says admin. The database does not.
    for action in (
        lambda: groups.create(db, stale, "Fails", "blue"),
        lambda: users.create(db, stale, username="third"),
        lambda: users.reset_password(db, stale, admin.id),
        lambda: users.delete(db, stale, admin.id),
        lambda: apps.create(db, stale, name="X", target_port=2222),
        lambda: apps.listing(db, stale),
    ):
        with pytest.raises(NotAllowed):
            action()


def test_the_last_admin_stays(db: Database, admin: User) -> None:
    def change(**values: object) -> None:
        base = {"full_name": "", "email": "", "role": "admin", "active": True, "group_ids": []}
        users.update(db, admin, admin.id, **(base | values))  # type: ignore[arg-type]

    with pytest.raises(Invalid):
        change(role="member")
    with pytest.raises(Invalid):
        change(active=False)
    with pytest.raises(Invalid):
        users.delete(db, admin, admin.id)


def test_openable_lists_only_allowed_apps(db: Database, admin: User) -> None:
    finance = groups.create(db, admin, "Finance", "green")
    user, _ = users.create(db, admin, username="ana", group_ids=[finance.id])
    user = replace(user, must_change_password=False)
    apps.create(db, admin, name="Open", target_port=2001, everyone=True)
    apps.create(db, admin, name="Mine", target_port=2002, group_ids=[finance.id])
    apps.create(db, admin, name="Other", target_port=2003)
    assert [a.name for a in apps.openable(db, user)] == ["Mine", "Open"]
    groups.delete(db, admin, finance.id)
    fresh = users.get(db, user.id)
    assert fresh is not None and fresh.group_ids == frozenset()
