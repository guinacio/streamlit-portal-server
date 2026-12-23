"""The gate on real sockets, in front of a small app that records what reaches it."""

from __future__ import annotations

import re
import socket
import time
from collections.abc import Iterator

import httpx
import pytest
from servers import PASSWORD, Recorder, RunningGate, wait_for
from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import ClientConnection, connect

from streamlit_portal.core import activity, groups, identity, sessions, users
from streamlit_portal.core.types import App

HTML = {"accept": "text/html"}


@pytest.fixture
def app(gate: RunningGate, recorder: Recorder) -> App:
    return gate.app(recorder.port, everyone=True)


@pytest.fixture
def token(gate: RunningGate) -> str:
    return gate.token(gate.member())


@pytest.fixture
def client(gate: RunningGate, token: str) -> Iterator[httpx.Client]:
    with gate.client(token) as found:
        yield found


def ws(gate: RunningGate, app: App, path: str = "/ws", token: str | None = None,
       origin: str | None = "same", **options: object) -> ClientConnection:
    url = gate.app_url(app)
    return connect(
        url.replace("http", "ws") + path,
        origin=url if origin == "same" else origin,  # type: ignore[arg-type]
        additional_headers={"Cookie": f"portal_session={token}"} if token else {},
        proxy=None, open_timeout=10, **options,  # type: ignore[arg-type]
    )


# Passing traffic through


def test_forwards_path_query_and_body(
    gate: RunningGate, app: App, recorder: Recorder, client: httpx.Client
) -> None:
    url = gate.app_url(app)
    assert client.get(f"{url}/a%2Fb/%C3%A3?x=1&y=%20").text == "<p>hello</p>"
    assert (recorder.last["path"], recorder.last["query"]) == ("/a%2Fb/%C3%A3", "x=1&y=%20")
    assert recorder.headers("host") == [f"localhost:{recorder.port}"]
    assert recorder.headers("x-forwarded-host") == [f"localhost:{app.public_port}"]


def test_uploads_are_streamed(gate: RunningGate, app: App, client: httpx.Client) -> None:
    def body() -> Iterator[bytes]:
        for _ in range(320):
            yield b"x" * 65536

    answer = client.post(f"{gate.app_url(app)}/upload", content=body(),
                         headers={"origin": gate.app_url(app)}).json()
    assert answer["size"] == 320 * 65536
    assert answer["biggest"] < 2_000_000


def test_events_arrive_as_they_are_sent_and_stop_with_the_browser(
    gate: RunningGate, app: App, client: httpx.Client
) -> None:
    assert gate.gate is not None
    with client.stream("GET", f"{gate.app_url(app)}/events") as response:
        started = time.monotonic()
        lines = response.iter_lines()
        assert [next(lines) for _ in range(3)] == ["data: 0", "", "data: 1"]
        assert time.monotonic() - started < 2
        assert gate.gate.connections._open
    wait_for(lambda: not gate.gate.connections._open, 5, "the stream to stop")


def test_a_broken_answer_is_not_passed_off_as_complete(
    gate: RunningGate, app: App, client: httpx.Client
) -> None:
    with pytest.raises(httpx.RemoteProtocolError):
        client.get(f"{gate.app_url(app)}/breaks")


def test_websocket_text_binary_and_subprotocol(gate: RunningGate, app: App, token: str) -> None:
    with ws(gate, app, token=token, subprotocols=["streamlit", "second"], max_size=None) as conn:
        assert conn.subprotocol == "second"
        conn.send("olá")
        assert conn.recv(10) == "olá"
        conn.send(b"\x00\xff" * 1_000_000)
        assert conn.recv(20) == b"\x00\xff" * 1_000_000


def test_websocket_close_codes_go_both_ways(
    gate: RunningGate, app: App, recorder: Recorder, token: str
) -> None:
    with ws(gate, app, "/close/4321", token) as conn, pytest.raises(ConnectionClosed) as closed:
        conn.recv(10)
    assert closed.value.rcvd is not None
    assert (closed.value.rcvd.code, closed.value.rcvd.reason) == (4321, "done")

    with ws(gate, app, token=token) as conn:
        conn.close(4001)
    wait_for(lambda: recorder.closed, 10, "the close code")
    assert recorder.closed == [4001]


def test_websocket_refused_by_the_app(gate: RunningGate, app: App, token: str) -> None:
    with pytest.raises(InvalidStatus) as refused:
        ws(gate, app, "/refuse", token)
    assert refused.value.response.status_code == 403


def test_an_app_that_is_not_running(gate: RunningGate, app: App, token: str) -> None:
    gate.change(app, target_port=2222)
    with gate.client(token) as client:
        answer = client.get(gate.app_url(app), headers=HTML)
        assert answer.status_code == 502 and "is not running" in answer.text
    with pytest.raises(InvalidStatus) as refused:
        ws(gate, app, token=token)
    assert refused.value.response.status_code == 502


# Who may pass. In every refused case nothing may reach the app.


def test_without_a_session(gate: RunningGate, app: App, recorder: Recorder) -> None:
    with gate.client() as client:
        page = client.get(f"{gate.app_url(app)}/deep?x=1", headers=HTML)
        assert page.status_code == 303
        assert page.headers["location"] == f"{gate.url}/login?next=sales%2Fdeep%3Fx%3D1"
        assert client.get(gate.app_url(app)).status_code == 401
    for bad in (None, "x" * 43, "", "' OR 1=1 --"):
        with pytest.raises(InvalidStatus) as refused:
            ws(gate, app, token=bad)
        assert refused.value.response.status_code == 401
    assert recorder.requests == []


def test_wrong_group_disabled_app_and_expired_session(
    gate: RunningGate, recorder: Recorder, token: str
) -> None:
    finance = groups.create(gate.db, gate.admin(), "Finance", "green")
    app = gate.app(recorder.port, group_ids=[finance.id])
    with gate.client(token) as client:
        assert client.get(gate.app_url(app), headers=HTML).status_code == 403
        with pytest.raises(InvalidStatus):
            ws(gate, app, token=token)

        gate.change(app, everyone=True, enabled=False)
        assert client.get(gate.app_url(app), headers=HTML).status_code == 403

        gate.change(app, everyone=True, enabled=True)
        with gate.db.write() as conn:
            conn.execute("UPDATE sessions SET expires_at = 1")
        assert client.get(gate.app_url(app)).status_code == 401
        with pytest.raises(InvalidStatus):
            ws(gate, app, token=token)
    assert recorder.requests == []


def test_one_time_password_opens_nothing(
    gate: RunningGate, app: App, recorder: Recorder
) -> None:
    user, _ = users.create(gate.db, gate.admin(), username="new")
    with gate.client(gate.token(user)) as client:
        answer = client.get(gate.app_url(app), headers=HTML)
        assert "/login" in answer.headers["location"]
        onward = client.get(answer.headers["location"], headers=HTML)
        assert "/password" in onward.headers["location"]
    assert recorder.requests == []


@pytest.mark.parametrize("origin", [
    "http://evil.example", "null", "http://localhost:1", "https://localhost", "",
])
def test_requests_from_another_origin(
    gate: RunningGate, app: App, recorder: Recorder, client: httpx.Client, token: str, origin: str
) -> None:
    url = gate.app_url(app)
    for method in ("GET", "POST", "PUT", "DELETE"):
        assert client.request(method, url, headers={"origin": origin}).status_code == 403
    with pytest.raises(InvalidStatus) as refused:
        ws(gate, app, token=token, origin=origin)
    assert refused.value.response.status_code == 403
    # One app calling another: same host, other port.
    other = f"http://localhost:{gate.config.port}"
    assert client.post(url, headers={"origin": other}).status_code == 403
    assert recorder.requests == []


def test_a_missing_origin_only_passes_for_reading(
    gate: RunningGate, app: App, recorder: Recorder, client: httpx.Client, token: str
) -> None:
    assert client.post(gate.app_url(app)).status_code == 403
    with pytest.raises(InvalidStatus):
        ws(gate, app, token=token, origin=None)
    assert recorder.requests == []
    assert client.get(gate.app_url(app)).status_code == 200


@pytest.mark.parametrize("host", [
    "evil.example", "localhost.evil.example", "", "local host", "localhost@evil.example", "[::1",
])
def test_unknown_host_names(
    gate: RunningGate, app: App, recorder: Recorder, client: httpx.Client, host: str
) -> None:
    for port in (gate.config.port, app.public_port):
        answer = client.get(f"http://127.0.0.1:{port}/", headers={**HTML, "host": host})
        assert answer.status_code in (400, 421)
    assert recorder.requests == []


def test_forged_headers_do_not_help(
    gate: RunningGate, app: App, recorder: Recorder, token: str
) -> None:
    forged = {
        "x-forwarded-for": "127.0.0.1", "x-forwarded-host": "evil.example",
        "forwarded": "for=127.0.0.1", "x-portal-user": "root-admin", "x_portal_user": "root-admin",
        "x-portal-identity": "forged",
    }
    with gate.client() as client:
        assert client.get(gate.app_url(app), headers=forged).status_code == 401
    assert recorder.requests == []
    with gate.client(token) as client:
        client.get(gate.app_url(app), headers=forged)
    names = {k.replace("_", "-") for k, _ in recorder.last["headers"]}
    assert not {"x-portal-user", "x-portal-identity", "forwarded"} & names
    assert recorder.headers("x-forwarded-for") == ["127.0.0.1"]
    assert recorder.headers("x-forwarded-host") == [f"localhost:{app.public_port}"]


def test_the_portal_cookie_never_reaches_an_app(
    gate: RunningGate, app: App, recorder: Recorder, token: str
) -> None:
    with gate.client() as client:
        client.get(gate.app_url(app),
                   headers={"cookie": f"a=1; portal_session={token}; portal_form=f"})
    with ws(gate, app, token=token):
        pass
    assert len(recorder.requests) == 2
    assert token not in str(recorder.requests)
    assert recorder.requests[0]["headers"].count(("cookie", "a=1")) == 1


def test_app_cookies_are_contained(gate: RunningGate, app: App, client: httpx.Client) -> None:
    answer = client.get(f"{gate.app_url(app)}/cookies")
    assert answer.headers.get_list("set-cookie") == [
        f"app{app.id}_sid=abc; HttpOnly; Path=/", "theme=dark; Path=/",
    ]
    assert "clear-site-data" not in answer.headers


def test_a_planted_second_session_cookie(
    gate: RunningGate, app: App, recorder: Recorder, token: str
) -> None:
    other = gate.token(gate.member("other"))
    with gate.client() as client:
        def status(cookies: str) -> int:
            return client.get(gate.app_url(app), headers={"cookie": cookies}).status_code

        # A dead one beside the real one does no harm. Two live ones are refused.
        assert status(f"portal_session=junk; portal_session={token}") == 200
        assert status(f"portal_session={other}; portal_session={token}") == 401


def test_if_the_database_fails_nobody_passes(
    gate: RunningGate, app: App, recorder: Recorder, client: httpx.Client, token: str
) -> None:
    with gate.db.write() as conn:
        conn.execute("ALTER TABLE sessions RENAME TO broken")
    assert client.get(gate.app_url(app), headers=HTML).status_code == 503
    assert client.get(gate.url, headers=HTML).status_code == 503
    with pytest.raises(InvalidStatus) as refused:
        ws(gate, app, token=token)
    assert refused.value.response.status_code == 503
    assert recorder.requests == []


# Where the gate connects


def test_redirects_are_passed_on_and_not_followed(
    gate: RunningGate, app: App, recorder: Recorder, client: httpx.Client
) -> None:
    answer = client.get(f"{gate.app_url(app)}/redirect")
    assert answer.headers["location"] == f"{gate.app_url(app)}/there?a=1"
    answer = client.get(f"{gate.app_url(app)}/elsewhere")
    assert answer.headers["location"] == "http://169.254.169.254/latest/"
    assert len(recorder.requests) == 2


def test_the_path_cannot_change_the_target(
    gate: RunningGate, app: App, recorder: Recorder, token: str
) -> None:
    for line in ("//evil.example/x", "http://evil.example/x", "/..//@evil.example"):
        with socket.create_connection(("127.0.0.1", app.public_port or 0), timeout=5) as sock:
            sock.sendall(
                f"GET {line} HTTP/1.1\r\nHost: localhost:{app.public_port}\r\n"
                f"Cookie: portal_session={token}\r\nConnection: close\r\n\r\n".encode()
            )
            assert sock.recv(4096)
    # Whatever arrived, arrived at the registered app and nowhere else.
    assert len(recorder.requests) == 3
    assert all(h == f"localhost:{recorder.port}"
               for r in recorder.requests for k, h in r["headers"] if k == "host")


def test_the_gate_never_forwards_to_itself(
    gate: RunningGate, app: App, client: httpx.Client
) -> None:
    for port in (gate.config.port, gate.ui_port, gate.config.app_ports[3]):
        with gate.db.write() as conn:  # past the check at registration
            conn.execute("UPDATE apps SET target_port = ?", (port,))
        assert client.get(gate.app_url(app)).status_code == 502


# Access that ends while an app is open


def test_open_connections_close_when_access_ends(
    gate: RunningGate, recorder: Recorder, token: str
) -> None:
    finance = groups.create(gate.db, gate.admin(), "Finance", "green")
    app = gate.app(recorder.port, group_ids=[finance.id])
    user = users.by_username(gate.db, "maria")
    assert user is not None

    def set_user(group_ids: list[int], active: bool = True) -> None:
        users.update(gate.db, gate.admin(), user.id, full_name="", email="", role="member",
                     active=active, group_ids=group_ids)

    def assert_closes(conn: ClientConnection) -> None:
        with pytest.raises(ConnectionClosed) as closed:
            conn.recv(5)
        assert closed.value.rcvd is not None and closed.value.rcvd.code == 1008

    set_user([finance.id])
    with ws(gate, app, token=token) as conn:
        set_user([])
        assert_closes(conn)

    set_user([finance.id])
    with (
        ws(gate, app, token=token) as conn,
        gate.client(token) as client,
        client.stream("GET", f"{gate.app_url(app)}/events") as stream,
    ):
        set_user([finance.id], active=False)
        assert_closes(conn)
        with pytest.raises(httpx.RemoteProtocolError):
            stream.read()


# The portal's own UI


def test_the_ui_gets_a_signed_identity(
    gate: RunningGate, ui: Recorder, client: httpx.Client, token: str
) -> None:
    answer = client.get(gate.url, headers={**HTML, "x-portal-identity": "forged"})
    assert answer.headers["x-frame-options"] == "DENY"
    [value] = ui.headers("x-portal-identity")
    who = identity.verify(gate.key, value)
    found = sessions.resolve(gate.db, token)
    assert who is not None and found is not None and who.session_id == found[0].id
    assert identity.verify(b"other key", value) is None
    assert identity.verify(gate.key, value, time.time() + 120) is None
    assert identity.verify(gate.key, value[:-1] + ("0" if value[-1] != "0" else "1")) is None
    assert identity.verify(gate.key, "") is None


def test_opening_an_app_is_logged_once(
    gate: RunningGate, app: App, client: httpx.Client
) -> None:
    for _ in range(3):
        client.get(gate.app_url(app), headers=HTML)
    client.get(f"{gate.app_url(app)}/data.json")
    assert len(activity.listing(gate.db, gate.admin(), kinds=["app_opened"])) == 1


def test_short_links(gate: RunningGate, app: App, client: httpx.Client) -> None:
    answer = client.get(f"{gate.url}/app/sales", headers=HTML)
    assert answer.headers["location"] == f"{gate.app_url(app)}/"
    assert client.get(f"{gate.url}/app/none", headers=HTML).status_code == 404


# Sign-in pages


def form(client: httpx.Client, url: str) -> dict[str, str]:
    page = client.get(url)
    assert page.status_code == 200, page.headers
    fields = dict(re.findall(r'name="(\w+)" value="([^"]*)"', page.text))
    return {k: v for k, v in fields.items() if k in ("form_token", "next")}


def sign_in(gate: RunningGate, client: httpx.Client, next: str = "/", **change: str
            ) -> httpx.Response:
    data = form(client, str(httpx.URL(f"{gate.url}/login", params={"next": next})))
    return client.post(f"{gate.url}/login", headers={"origin": gate.url},
                       data={**data, "username": "root-admin", "password": PASSWORD, **change})


def test_sign_in_and_out(gate: RunningGate, app: App, recorder: Recorder) -> None:
    gate.admin()
    with gate.client() as client:
        answer = sign_in(gate, client, "sales/reports?x=1")
        assert answer.headers["location"] == f"{gate.app_url(app)}/reports?x=1"
        cookie = next(c for c in answer.headers.get_list("set-cookie") if "portal_session" in c)
        assert "HttpOnly" in cookie and "SameSite=lax" in cookie and "Domain" not in cookie
        assert client.get(gate.app_url(app)).status_code == 200

        data = form(client, f"{gate.url}/logout")
        client.post(f"{gate.url}/logout", data=data, headers={"origin": gate.url})
        assert client.get(gate.app_url(app)).status_code == 401


def test_a_new_session_at_every_sign_in(gate: RunningGate) -> None:
    gate.admin()
    with gate.client() as client:
        sign_in(gate, client)
        first = client.cookies["portal_session"]
        data = form(gate.client(), f"{gate.url}/login")
        assert data
        page = gate.client()
        page.cookies.set("portal_session", first)
        # Signed in already, so the form is skipped.
        assert page.get(f"{gate.url}/login").status_code == 303
    assert len(sessions.of_user(gate.db, gate.admin(), gate.admin().id)) == 1


@pytest.mark.parametrize("target", [
    "//evil.example", "https://evil.example/", "/\\evil.example", "nothing/here",
    "/\r\nSet-Cookie: a=b",
])
def test_sign_in_only_leads_to_our_own_addresses(gate: RunningGate, target: str) -> None:
    gate.admin()
    with gate.client() as client:
        answer = sign_in(gate, client, target)
        assert answer.status_code == 303
        assert answer.headers["location"].startswith(f"{gate.url}/")
        assert not any(c.startswith("a=") for c in answer.headers.get_list("set-cookie"))


def test_forms_need_their_token_cookie_and_origin(gate: RunningGate) -> None:
    gate.admin()
    good = {"username": "root-admin", "password": PASSWORD}
    with gate.client() as client:
        data = {**form(client, f"{gate.url}/login"), **good}
        login, origin = f"{gate.url}/login", {"origin": gate.url}
        assert client.post(login, data=data).status_code == 403
        evil = {"origin": "http://evil.example"}
        assert client.post(login, data=data, headers=evil).status_code == 403
        bad = {**data, "form_token": "0" * 64}
        assert client.post(login, data=bad, headers=origin).status_code == 403
        with gate.client() as fresh:
            assert fresh.post(login, data=data, headers=origin).status_code == 403
        assert client.post(login, data=data, headers=origin).status_code == 303
        # Signing someone out from elsewhere fails too.
        assert client.post(f"{gate.url}/logout", headers=origin).status_code == 403
        assert client.get(f"{gate.url}/logout").status_code == 200


def test_brute_force_is_slowed(gate: RunningGate) -> None:
    gate.admin()
    with gate.client() as client:
        codes = [sign_in(gate, client, password="wrong wrong").status_code for _ in range(6)]
        assert codes == [401] * 5 + [429]
        assert sign_in(gate, client).status_code == 429


def test_the_page_escapes_what_was_typed(gate: RunningGate) -> None:
    gate.admin()
    with gate.client() as client:
        page = sign_in(gate, client, username='"><script>alert(1)</script>')
        assert "<script>" not in page.text
        assert "default-src 'none'" in page.headers["content-security-policy"]


def test_first_password_change(gate: RunningGate, app: App) -> None:
    _user, once = users.create(gate.db, gate.admin(), username="new")
    with gate.client() as client:
        answer = sign_in(gate, client, "sales/", username="new", password=once)
        assert "/password" in answer.headers["location"]
        data = form(client, answer.headers["location"])
        answer = client.post(
            f"{gate.url}/password", headers={"origin": gate.url},
            data={**data, "current": once, "password": PASSWORD, "repeat": PASSWORD},
        )
        assert answer.headers["location"] == f"{gate.app_url(app)}/"
        assert client.get(gate.app_url(app)).status_code == 200


# First-run setup


def test_setup_needs_the_code_and_works_once(gate: RunningGate, ui: Recorder) -> None:
    assert gate.gate is not None
    with gate.client() as client:
        assert client.get(gate.url, headers=HTML).headers["location"] == "/setup"

        def submit(code: str) -> httpx.Response:
            return client.post(
                f"{gate.url}/setup", headers={"origin": gate.url},
                data={**form(client, f"{gate.url}/setup"), "code": code, "username": "ada",
                      "full_name": "Ada", "password": PASSWORD, "repeat": PASSWORD},
            )

        assert submit("AAAA-AAAA-AAAA").status_code == 403
        assert not users.any_exist(gate.db) and not gate.gate.setup_done.is_set()
        assert submit(gate.gate.pages.setup_code.lower()).status_code == 200
        assert gate.gate.setup_done.is_set()
        answer = client.post(f"{gate.url}/setup", headers={"origin": gate.url})
        assert answer.headers["location"] == "/login"
        assert ui.requests == []


# Hostname mode


def test_hostname_mode(tmp_path, ui: Recorder, recorder: Recorder) -> None:
    gate = RunningGate(tmp_path / "data", ui.port, base_domain="portal.test")
    gate.start()
    try:
        app = gate.app(recorder.port, everyone=True)
        assert app.public_port is None
        token = gate.token(gate.member())
        port = gate.config.port
        local = f"http://127.0.0.1:{port}"
        with gate.client() as client:
            host = {"host": f"sales.portal.test:{port}"}
            answer = client.get(f"{local}/x", headers={**HTML, **host})
            assert answer.headers["location"].startswith(f"http://portal.test:{port}/login?")
            cookie = {"cookie": f"portal_session={token}"}
            assert client.get(local, headers={**host, **cookie}).status_code == 200
            assert recorder.headers("x-forwarded-host") == [f"sales.portal.test:{port}"]
            unknown = {**HTML, **cookie, "host": f"other.portal.test:{port}"}
            assert client.get(local, headers=unknown).status_code == 404
            gate.admin()
            page = client.get(f"{local}/login", headers={"host": f"portal.test:{port}"})
            found = dict(re.findall(r'name="(\w+)" value="([^"]*)"', page.text))
            answer = client.post(
                f"{local}/login",
                headers={"host": f"portal.test:{port}", "origin": f"http://portal.test:{port}",
                         "cookie": page.headers["set-cookie"].split(";")[0]},
                data={**found, "username": "root-admin", "password": PASSWORD, "next": "sales/"},
            )
            assert answer.headers["location"] == f"http://sales.portal.test:{port}/"
            assert "Domain=portal.test" in answer.headers["set-cookie"]
    finally:
        gate.stop()
