"""Local stdlib HTTP transport over GatewayApp, including the same-origin UI."""
from __future__ import annotations

import json
import logging
import mimetypes
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from taiyi.gateway.app import GatewayApp

# API paths are always handled by app.handle; only non-API GETs may be static.
_API_PREFIXES = ("/v1/", "/healthz", "/metrics")
_MAX_BODY_BYTES = 1024 * 1024
_IO_TIMEOUT = 15.0
_LOG = logging.getLogger(__name__)


def _same_origin(headers, *, authenticated: bool) -> bool:
    """Browser writes must come from the UI. Native API clients can omit Origin.

    On an open local gateway, also reject foreign Host names even if Origin
    matches them. Authenticated deployments can use a TLS proxy preserving Host.
    """
    hosts = headers.get_all("Host", [])
    if len(hosts) != 1 or not hosts[0]:
        return False
    host = hosts[0].lower()
    if not authenticated and not re.fullmatch(
        r"(?:localhost|127(?:\.\d{1,3}){3}|\[::1\])(?::\d{1,5})?", host
    ):
        return False
    origins = headers.get_all("Origin", [])
    if not origins:
        return True
    if len(origins) != 1:
        return False
    origin = origins[0].lower()
    return origin == f"http://{host}" or (authenticated and origin == f"https://{host}")


def _make_handler(app: GatewayApp, static_dir: Path | None = None):
    class Handler(BaseHTTPRequestHandler):
        # Socket inactivity timeout, independent of how long a model takes.
        timeout = _IO_TIMEOUT

        def _dispatch(self, method: str) -> None:
            if not _same_origin(self.headers, authenticated=app.auth.enabled):
                return self._error(403, "invalid host or origin")
            if method in ("POST", "PUT") and self.headers.get("Sec-Fetch-Site") in (
                "cross-site", "same-site",
            ):
                return self._error(403, "cross-origin request")

            # This HTTP/1.0 transport handles only fixed-length bodies. Validate
            # framing before allocating memory, reading bytes or calling the app.
            lengths = self.headers.get_all("Content-Length", ["0"])
            if "Transfer-Encoding" in self.headers or len(lengths) != 1:
                return self._error(400, "invalid request framing")
            raw = lengths[0].strip(" \t")
            if not raw.isascii() or not raw.isdecimal():
                return self._error(400, "invalid content length")
            raw = raw.lstrip("0") or "0"
            path = self.path.split("?", 1)[0]
            limit = _MAX_BODY_BYTES
            if method == "POST" and path == "/v1/workbench/runs":
                if not app.auth.authorize(self.headers):
                    return self._error(401, "unauthorized")
                limit = 17 * 1024 * 1024  # 12 MiB attachments in base64, plus metadata
            if len(raw) > len(str(limit)) or int(raw) > limit:
                return self._error(413, "request body too large")
            length = int(raw)
            try:
                buf = self.rfile.read(length) if length else b""
                if len(buf) != length:
                    return self._error(400, "incomplete request body")
                body = buf.decode("utf-8")
            except UnicodeDecodeError:
                return self._error(400, "request body must be UTF-8")
            except TimeoutError:
                return self._error(408, "request body timed out")

            if method == "OPTIONS":
                return self._respond(204, b"", "text/plain")
            if method == "GET" and static_dir is not None and not path.startswith(_API_PREFIXES):
                return self._serve_static(path)
            try:
                status, data = app.handle(method, path, self.headers, body)
                if isinstance(data, str):  # e.g. Prometheus /metrics text
                    payload = data.encode("utf-8")
                    content_type = "text/plain; version=0.0.4"
                else:
                    payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
                    content_type = "application/json"
            except Exception as exc:
                # Provider exceptions can include credentials, paths or prompts.
                _LOG.error("Gateway request failed (%s)", type(exc).__name__)
                return self._error(500, "internal server error")
            self._respond(status, payload, content_type)

        def _error(self, status: int, message: str) -> None:
            self._respond(status, json.dumps({"error": message}).encode(), "application/json")

        def _respond(self, status: int, payload: bytes, content_type: str) -> None:
            try:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("Referrer-Policy", "no-referrer")
                self.end_headers()
                self.wfile.write(payload)
            except (ConnectionError, TimeoutError):
                # A client may have disconnected during a long-running task.
                self.close_connection = True

        def _serve_static(self, path: str) -> None:
            # Check the resolved path of the SPA fallback too. Missing build
            # assets must not appear as successful responses containing HTML.
            rel = path.lstrip("/")
            try:
                target = (static_dir / rel).resolve()
                if not target.is_relative_to(static_dir):
                    return self._error(403, "forbidden")
                if not target.is_file() and not rel.startswith("assets/"):
                    target = (static_dir / "index.html").resolve()
                    if not target.is_relative_to(static_dir):
                        return self._error(403, "forbidden")
                if not target.is_file():
                    return self._error(404, "not found")
                payload = target.read_bytes()
            except (OSError, RuntimeError, ValueError):
                return self._error(404, "not found")
            ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
            self._respond(200, payload, ctype)

        def do_GET(self) -> None:
            self._dispatch("GET")

        def do_POST(self) -> None:
            self._dispatch("POST")

        def do_PUT(self) -> None:
            self._dispatch("PUT")

        def do_OPTIONS(self) -> None:
            self._dispatch("OPTIONS")

        def log_message(self, *args) -> None:  # keep the test/CLI output clean
            pass

    return Handler


def make_server(
    app: GatewayApp,
    host: str = "127.0.0.1",
    port: int = 8080,
    static_dir: str | Path | None = None,
) -> ThreadingHTTPServer:
    sd = Path(static_dir).resolve() if static_dir else None
    # Threaded so one slow request (e.g. a live-LLM connection test that blocks
    # on the network) never freezes the whole gateway — which would make every
    # other request, including a config write-back, fail with "Failed to fetch".
    # The SQLite memory/iteration layers already open with check_same_thread=False.
    server = ThreadingHTTPServer((host, port), _make_handler(app, sd))
    # Closing a CLI or desktop gateway waits for active requests. A daemon thread
    # could otherwise be killed between executing an action and writing its audit.
    server.daemon_threads = False
    return server
