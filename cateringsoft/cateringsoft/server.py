"""Standart kütüphane tabanlı çok iş parçacıklı HTTP sunucusu."""
from __future__ import annotations

import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .app import App, Request, json_response

log = logging.getLogger("cateringsoft.http")


class Handler(BaseHTTPRequestHandler):
    server_version = "CateringSoft"
    sys_version = ""
    timeout = 30                      # yavaş istemci (slowloris) koruması

    def _handle(self):
        app: App = self.server.app
        parts = urlsplit(self.path)
        headers = {k.lower(): v for k, v in self.headers.items()}
        try:
            length = int(headers.get("content-length", 0) or 0)
        except ValueError:
            length = -1
        if length < 0 or length > app.settings.max_body:
            resp = json_response(413, {"error": "payload_too_large", "message": "İstek gövdesi çok büyük"})
        else:
            body = self.rfile.read(length) if length else b""
            req = Request(self.command, parts.path, parse_qs(parts.query), headers, body,
                          app.client_ip(self.client_address[0], headers))
            resp = app.handle(req)
        self.send_response(resp.status)
        for k, v in resp.headers.items():
            self.send_header(k, v)
        for c in resp.cookies:
            self.send_header("Set-Cookie", c)
        self.send_header("Content-Length", str(len(resp.body)))
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(resp.body)

    do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = _handle

    def log_message(self, fmt, *args):
        log.debug("%s %s", self.client_address[0], fmt % args)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, app: App):
        self.app = app
        super().__init__(addr, Handler)


def make_server(app: App, host: str | None = None, port: int | None = None, search_ports: int = 0) -> Server:
    host = host or app.settings.host
    port = app.settings.port if port is None else port
    last = None
    for p in range(port, port + 1 + search_ports) if port else [0]:
        try:
            return Server((host, p), app)
        except OSError as e:
            last = e
    raise last
