from __future__ import annotations

from streamlit_portal.core.types import App, User
from streamlit_portal.gate.headers import (
    Upstream,
    Visit,
    request_headers,
    response_headers,
)

APP = App(3, "a", "A", "", "", "", "web", 9000, 9101, False, frozenset(), False, False, True)
UPSTREAM = Upstream(9000, APP)
VISIT = Visit("http", "192.168.1.50:9101", "192.168.1.77")


def sent(*headers: tuple[bytes, bytes], upstream: Upstream = UPSTREAM, user: User | None = None):
    result, host, origin = request_headers(list(headers), upstream, VISIT, user)
    return dict(result), host, origin


def test_claims_about_the_visitor_are_replaced() -> None:
    forged = [
        (b"forwarded", b"for=1.1.1.1"), (b"x-forwarded-for", b"1.1.1.1"),
        (b"X_Forwarded_For", b"1.1.1.1"), (b"x_forwarded-host", b"evil"),
        (b"x-forwarded-user", b"root"), (b"x-real-ip", b"1.1.1.1"), (b"x-portal-user", b"root"),
        (b"X_Portal_User", b"root"), (b"x-portal-identity", b"x"), (b"remote_user", b"root"),
        (b"x-auth-request-email", b"root"),
    ]
    headers, _, _ = sent(*forged)
    assert headers == {
        b"x-forwarded-for": b"192.168.1.77",
        b"x-forwarded-host": b"192.168.1.50:9101",
        b"x-forwarded-proto": b"http",
        b"x-forwarded-port": b"9101",
    }


def test_hop_by_hop_headers_stop_here() -> None:
    headers, _, _ = sent(
        (b"connection", b"keep-alive, X-Secret-Hop"), (b"x-secret-hop", b"1"),
        (b"transfer-encoding", b"chunked"), (b"upgrade", b"h2c"), (b"x-kept", b"1"),
    )
    assert b"x-kept" in headers
    assert not {b"connection", b"x-secret-hop", b"transfer-encoding", b"upgrade"} & headers.keys()


def test_cookies_are_sorted_out() -> None:
    headers, _, _ = sent(
        (b"cookie", b"portal_session=secret; app3_sid=mine; app4_sid=other; theme=dark"),
        (b"cookie", b"portal_form=f; PORTAL_SESSION=secret; sid=shadow; _streamlit_xsrf=2|a|b|c"),
    )
    assert headers[b"cookie"] == b"sid=mine; theme=dark; _streamlit_xsrf=2|a|b|c"


def test_origin_host_and_referer_become_local() -> None:
    headers, host, origin = sent(
        (b"origin", b"http://192.168.1.50:9101"), (b"host", b"192.168.1.50:9101"),
        (b"referer", b"http://192.168.1.50:9101/page?x=1"),
    )
    assert (host, origin) == ("localhost:9000", "http://localhost:9000")
    assert headers[b"referer"] == b"http://localhost:9000/page?x=1"
    _, _, none = sent((b"host", b"x"))
    assert none is None


def test_preserve_host_keeps_the_public_address() -> None:
    from dataclasses import replace

    upstream = Upstream(9000, replace(APP, preserve_host=True))
    _, host, origin = sent((b"origin", b"http://192.168.1.50:9101"), upstream=upstream)
    assert (host, origin) == ("192.168.1.50:9101", "http://192.168.1.50:9101")


def test_identity_only_when_asked_for() -> None:
    from dataclasses import replace

    user = User(1, "jose", "José Ávila", "jose@example.com", "member", True, False)
    headers, _, _ = sent(user=user)
    assert b"x-portal-user" not in headers
    headers, _, _ = sent(user=user, upstream=Upstream(9000, replace(APP, pass_identity=True)))
    assert headers[b"x-portal-user"] == b"jose"
    assert headers[b"x-portal-name"] == b"Jos%C3%A9 %C3%81vila"


def answered(*headers: tuple[bytes, bytes], upstream: Upstream = UPSTREAM):
    return response_headers(list(headers), upstream, VISIT)


def test_set_cookie_is_contained() -> None:
    result = answered(
        (b"set-cookie", b"sid=abc; Path=/; HttpOnly; Domain=portal.example"),
        (b"set-cookie", b"theme=dark; domain=.example"),
        (b"set-cookie", b"portal_session=x"), (b"set-cookie", b"Portal_Session=x"),
        (b"set-cookie", b"=portal_session=x"), (b"set-cookie", b"portal_form=x"),
        (b"set-cookie", b"app4_sid=x"), (b"set-cookie", b"broken"),
    )
    assert result == [
        (b"set-cookie", b"app3_sid=abc; Path=/; HttpOnly"), (b"set-cookie", b"theme=dark"),
    ]


def test_headers_that_act_on_the_whole_host_are_dropped() -> None:
    assert answered((b"clear-site-data", b'"*"'), (b"strict-transport-security", b"max-age=9"),
                    (b"alt-svc", b"h3")) == []


def test_redirects_to_the_private_address_are_rewritten() -> None:
    def location(url: bytes) -> bytes:
        return answered((b"location", url))[0][1]

    assert location(b"http://localhost:9000/a") == b"http://192.168.1.50:9101/a"
    assert location(b"http://127.0.0.1:9000") == b"http://192.168.1.50:9101"
    assert location(b"/a") == b"/a"
    assert location(b"http://localhost:90001/a") == b"http://localhost:90001/a"
    assert location(b"https://example.com/") == b"https://example.com/"


def test_the_portal_ui_cannot_be_framed() -> None:
    names = {k for k, _ in answered(upstream=Upstream(9000))}
    assert {b"x-frame-options", b"content-security-policy"} <= names
