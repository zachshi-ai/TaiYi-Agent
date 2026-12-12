"""Exercise actual socket framing, origin and error handling of the local UI."""
import json
import socket
import threading
from http.client import HTTPConnection

import pytest

from taiyi.gateway import AuthPolicy, GatewayApp
from taiyi.gateway.server import _MAX_BODY_BYTES, make_server


@pytest.fixture
def service(tmp_path):
    # A stub app keeps these transport checks independent of runtime setup.
    app = GatewayApp(None)
    calls = []

    def handle(method, path, headers, body):
        calls.append((method, path, body))
        if path == "/v1/fail":
            raise RuntimeError("sensitive provider details")
        return 200, {"ok": True}

    app.handle = handle
    static_dir = tmp_path / "web"
    static_dir.mkdir()
    (static_dir / "index.html").write_text("<html></html>")
    with make_server(app, port=0, static_dir=static_dir) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            yield server, app, calls
        finally:
            server.shutdown()
            thread.join(timeout=2)


def _request(server, method="POST", path="/v1/tasks", *, headers=(), body=b"{}"):
    conn = HTTPConnection(*server.server_address, timeout=3)
    try:
        conn.request(method, path, body=body, headers=dict(headers))
        resp = conn.getresponse()
        return resp.status, resp.headers, resp.read()
    finally:
        conn.close()


@pytest.mark.parametrize("headers,status", [
    ({"Content-Length": "-1"}, 400),
    ({"Content-Length": "abc"}, 400),
    ({"Content-Length": "2, 2"}, 400),
    ({"Content-Length": "9" * 5000}, 413),
    ({"Content-Length": str(_MAX_BODY_BYTES + 1)}, 413),
    ({"Transfer-Encoding": "chunked"}, 400),
])
def test_reject_bad_framing_without_waiting_for_body(service, headers, status):
    server, _, calls = service
    actual, _, body = _request(server, headers=headers, body=None)
    assert actual == status and json.loads(body)["error"]
    assert not calls


def test_invalid_utf8_and_exact_body_limit(service):
    server, _, calls = service
    assert _request(server, body=b"\xff")[0] == 400
    assert not calls
    assert _request(server, body=b" " * _MAX_BODY_BYTES)[0] == 200


def test_incomplete_body_and_duplicates(service):
    server, _, calls = service
    for length in (b"Content-Length: 4", b"Content-Length: 2\r\nContent-Length: 2"):
        with socket.create_connection(server.server_address, timeout=3) as conn:
            conn.sendall(
                b"PUT /v1/config HTTP/1.1\r\nHost: localhost\r\n" + length + b"\r\n\r\n{}"
            )
            conn.shutdown(socket.SHUT_WR)
            with conn.makefile("rb") as response:
                assert b" 400 " in response.readline()
    assert not calls


def test_idle_body_times_out_and_service_remains_responsive(service, monkeypatch):
    server, _, calls = service
    monkeypatch.setattr(server.RequestHandlerClass, "timeout", 0.1)
    assert _request(server, headers={"Content-Length": "5"})[0] == 408
    assert not calls
    assert _request(server)[0] == 200


@pytest.mark.parametrize("headers", [
    {"Origin": "https://other.example"},
    {"Host": "other.example", "Origin": "http://other.example"},
    {"Host": "other.example"},
    {"Origin": "null"},
    {"Sec-Fetch-Site": "same-site"},
    {"Sec-Fetch-Site": "cross-site"},
])
def test_foreign_origins_do_not_reach_application(service, headers):
    server, _, calls = service
    assert _request(server, "PUT", "/v1/config", headers=headers)[0] == 403
    assert not calls


def test_same_origin_ui_native_clients_and_tls_proxy(service):
    server, app, _ = service
    origin = f"http://127.0.0.1:{server.server_port}"
    assert _request(server, headers={"Origin": origin})[0] == 200
    assert _request(server, headers={"Origin": origin + "0"})[0] == 403
    assert _request(server)[0] == 200
    app.auth = AuthPolicy(("token",))
    proxy = {"Host": "taiyi.example", "Origin": "https://taiyi.example"}
    assert _request(server, headers=proxy)[0] == 200


def test_server_error_is_sanitized(service, caplog):
    server, _, _ = service
    status, headers, body = _request(server, path="/v1/fail")
    assert status == 500
    assert json.loads(body) == {"error": "internal server error"}
    assert "sensitive provider details" not in caplog.text
    assert headers["Cache-Control"] == "no-store"
    assert headers["X-Content-Type-Options"] == "nosniff"


def test_missing_asset_and_outside_spa_fallback(service, tmp_path):
    server, _, _ = service
    assert _request(server, "GET", "/assets/missing.js")[0] == 404
    secret = tmp_path / "outside.html"
    secret.write_text("secret")
    index = tmp_path / "web" / "index.html"
    index.unlink()
    index.symlink_to(secret)
    for path in ("/", "/settings"):
        status, _, body = _request(server, "GET", path)
        assert status == 403 and b"secret" not in body
