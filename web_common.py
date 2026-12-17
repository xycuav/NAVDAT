"""Small local web server helpers shared by the NAVDAT web applications.

Only the Python standard library is used for HTTP; numpy/matplotlib are used by
the modems themselves.  The browser needs no plugins or extra software.
"""

from __future__ import annotations

import io
import json
import socket
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse


def pick_port(preferred: int) -> int:
    """Return an available loopback port, starting at *preferred*."""
    for port in [preferred] + list(range(preferred + 1, preferred + 30)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise RuntimeError("no free port near {}".format(preferred))


def json_body(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")


class WebHandler(BaseHTTPRequestHandler):
    """Routes common endpoints, then delegates to the application object."""

    server_version = "NAVDATWeb/1.0"
    app = None

    def log_message(self, fmt, *args):
        if self.app is not None:
            self.app.log("%s - %s" % (self.address_string(), fmt % args))

    def _send(self, status: int, body: bytes, content_type: str, extra=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def html(self, text: str):
        self._send(200, text.encode("utf-8"), "text/html; charset=utf-8")

    def json(self, obj, status: int = 200):
        self._send(status, json_body(obj), "application/json; charset=utf-8")

    def request_json(self) -> dict:
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b"{}"
        if not raw:
            return {}
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("JSON object expected")
        return data

    def _route(self, method: str):
        url = urlparse(self.path)
        try:
            if method == "GET" and url.path == "/":
                self.html(self.app.page())
                return
            if method == "GET" and url.path == "/api/status":
                self.json(self.app.status())
                return
            if method == "GET" and url.path == "/plot.png":
                self._send(200, self.app.plot_png(), "image/png")
                return
            result = self.app.api(method, url.path, url.query, self)
            if result is None:
                self.json({"error": "not found"}, 404)
            elif isinstance(result, tuple):
                self._send(200, result[0], "application/octet-stream", result[1])
            elif isinstance(result, bytes):
                self._send(200, result, "application/octet-stream")
            else:
                self.json(result)
        except Exception as exc:  # report errors to the browser instead of hanging
            self.json({"error": str(exc)}, 500)

    def do_GET(self):
        self._route("GET")

    def do_POST(self):
        self._route("POST")


def serve(app, preferred_port: int, open_browser: bool = True):
    """Run the local web server until Ctrl+C; return after cleanup."""
    port = pick_port(preferred_port)
    url = "http://127.0.0.1:{}/".format(port)
    handler = type("NAVDATHandler", (WebHandler,), {"app": app})
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    server.daemon_threads = True
    app.port = port
    app.log("Web interface: " + url)
    app.log("Open this address in a browser. Press Ctrl+C to stop.")
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        app.log("Server stopped.")
    finally:
        app.stop()
        server.server_close()
