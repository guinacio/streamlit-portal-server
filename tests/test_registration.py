"""What an admin may put behind the gate, and how addresses are given out."""

from __future__ import annotations

import io
import socket
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from PIL import Image
from servers import Recorder

from streamlit_portal.config import load
from streamlit_portal.core import activity, apps, images, settings
from streamlit_portal.core.addresses import Address, split_host
from streamlit_portal.core.db import Database
from streamlit_portal.core.errors import Invalid
from streamlit_portal.core.ports import REFUSED
from streamlit_portal.core.types import App, User


@pytest.fixture
def silent() -> Iterator[int]:
    """A service that is not a web app: it answers with something else."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        def talk() -> None:
            while True:
                try:
                    conn, _ = server.accept()
                except OSError:
                    return
                with conn:
                    conn.sendall(b"SSH-2.0-OpenSSH_9.9\r\n")

        threading.Thread(target=talk, daemon=True).start()
        yield server.getsockname()[1]


def test_refused_ports(db: Database, admin: User, silent: int) -> None:
    settings.set_own_ports(db, {8500, 9101, 50123}, [9101])
    for port in (22, 80, 445, 0, -1, 70000, 8500, 9101, 50123, silent, *REFUSED):
        with pytest.raises(Invalid):
            apps.create(db, admin, name="X", target_port=port)
    app = apps.create(db, admin, name="X", target_port=2222)
    with pytest.raises(Invalid):
        change(db, admin, app, target_port=8500)
    with pytest.raises(Invalid):
        apps.create(db, admin, name="Same port", target_port=2222)
    assert len(activity.listing(db, admin, kinds=["app_added"])) == 1


def change(db: Database, admin: User, app: App, **changes: object) -> App:
    fields = ("name", "target_port", "framework", "description", "category", "image",
              "everyone", "group_ids", "pass_identity", "preserve_host", "enabled")
    values = {f: getattr(app, f) for f in fields} | changes
    return apps.update(db, admin, app.id, **values)  # type: ignore[arg-type]


def test_an_app_has_no_place_for_a_host() -> None:
    assert not {"host", "url", "target_host"} & set(App.__dataclass_fields__)


def test_a_running_web_app_is_accepted(db: Database, admin: User, recorder: Recorder) -> None:
    app = apps.create(db, admin, name="Real", target_port=recorder.port)
    assert len(recorder.checks) == 1
    # Other changes do not ask the app again.
    change(db, admin, app, name="Renamed")
    assert len(recorder.checks) == 1


def test_public_ports_come_from_the_pool(db: Database, admin: User) -> None:
    settings.set_own_ports(db, set(), [9101, 9103])
    first = apps.create(db, admin, name="A", target_port=2001)
    second = apps.create(db, admin, name="B", target_port=2002)
    assert (first.public_port, second.public_port) == (9101, 9103)
    with pytest.raises(Invalid):
        apps.create(db, admin, name="C", target_port=2003)
    apps.delete(db, admin, first.id)
    assert apps.create(db, admin, name="C", target_port=2003).public_port == 9101

    # After a restart with another range, apps move and the ones that fit stay.
    settings.set_own_ports(db, set(), [9103, 9200])
    apps.assign_missing_ports(db)
    assert {a.name: a.public_port for a in apps.every(db)} == {"B": 9103, "C": 9200}


def test_a_public_port_is_reused_as_late_as_possible(
    db: Database, admin: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A browser keeps what the old app stored under its address."""
    settings.set_own_ports(db, set(), [9101, 9102, 9103])
    clock = [1000.0]
    monkeypatch.setattr(settings.time, "time", lambda: clock[0])

    def next_port(target: int) -> int | None:
        clock[0] += 1
        app = apps.create(db, admin, name="A", target_port=target)
        apps.delete(db, admin, app.id)
        return app.public_port

    assert [next_port(2001 + n) for n in range(5)] == [9101, 9102, 9103, 9101, 9102]


def test_slugs(db: Database, admin: User) -> None:
    names = ["Previsão de Vendas", "Previsao de vendas", "Login", "日本"]
    made = [apps.create(db, admin, name=n, target_port=2001 + i).slug
            for i, n in enumerate(names)]
    assert made == ["previsao-de-vendas", "previsao-de-vendas-2", "login-2", "app-2"]


def test_addresses() -> None:
    app = App(1, "sales", "S", "", "", "", "web", 2001, 9101, False, frozenset(), False, False,
              True)
    by_ip = Address("http", "192.168.1.50", 8500)
    assert (by_ip.portal, by_ip.app(app)) == (
        "http://192.168.1.50:8500", "http://192.168.1.50:9101")
    named = Address("https", "sales.portal.example", 443, "portal.example")
    assert (named.portal, named.app(app)) == (
        "https://portal.example", "https://sales.portal.example")


@pytest.mark.parametrize(("value", "expected"), [
    ("Portal.Local:8500", ("portal.local", 8500)), ("[::1]:80", ("[::1]", 80)),
    ("[::1]", ("[::1]", None)), ("a:b", None), ("", None), ("a b", None), ("a@b", None),
    ("[::1", None), ("[::1]x", None), ("é.example", None), ("a/b", None),
])
def test_split_host(value: str, expected: object) -> None:
    assert split_host(value) == expected


# Pictures


def encoded(kind: str, size: tuple[int, int] = (50, 40), **options: object) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, "red").save(out, kind, **options)
    return out.getvalue()


def test_pictures_are_written_again(tmp_path: Path) -> None:
    hidden = encoded("PNG") + b"<script>alert(1)</script>"
    name = images.save(tmp_path, hidden)
    stored = images.path(tmp_path, name)
    assert stored is not None and b"script" not in stored.read_bytes()
    with Image.open(stored) as picture:
        assert picture.format == "WEBP" and picture.size == images.SIZE
    images.prune(tmp_path, set())
    assert images.path(tmp_path, name) is None


@pytest.mark.parametrize("data", [
    b"", b"<svg xmlns='http://www.w3.org/2000/svg'/>", b"GIF89a", encoded("BMP"),
    encoded("PNG")[:60], b"x" * (images.MAX_BYTES + 1), encoded("PNG", (9000, 9000)),
])
def test_other_uploads_are_refused(tmp_path: Path, data: bytes) -> None:
    with pytest.raises(Invalid):
        images.save(tmp_path, data)
    assert list(tmp_path.iterdir()) == []


def test_picture_names_cannot_leave_the_folder(tmp_path: Path) -> None:
    for name in ("../portal.db", "..\\portal.db", "a.webp", "C:/x.webp", ""):
        assert images.path(tmp_path, name) is None


# Start-up settings


def test_config_order_and_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "portal.toml").write_text(
        'port = 8600\nfirst_app_port = 9300\nbase_domain = "Portal.Example."\n'
    )
    monkeypatch.setenv("STREAMLIT_PORTAL_FIRST_APP_PORT", "9400")
    config = load({"data_dir": tmp_path, "port": 8700, "listen": None})
    assert (config.port, config.first_app_port) == (8700, 9400)
    assert config.base_domain == "portal.example" and config.app_ports == []
    for bad in ({"port": 0}, {"port": "x"}, {"scan_ports": "80-90"}, {"scan_ports": "a"},
                {"tls_cert": "only.pem"}, {"unknown": 1}):
        with pytest.raises(Invalid):
            load({"data_dir": tmp_path, **bad})
    with pytest.raises(Invalid):
        load({"data_dir": tmp_path, "base_domain": "", "port": 9405})
