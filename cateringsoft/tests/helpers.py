import json
import shutil
import tempfile
import unittest
from pathlib import Path

from cateringsoft.app import App, Request
from cateringsoft.config import Settings

PW_A = "Alfa!Yonetim2026"
PW_B = "Beta!Yonetim2026"


def fast_settings(home, **kw):
    return Settings(home=Path(home), scrypt_n=2 ** 10, **kw)


class Client:
    """App.handle üzerinden çerez + CSRF taşıyan basit test istemcisi."""

    def __init__(self, app, ip="10.0.0.1"):
        self.app, self.ip, self.cookie, self.csrf = app, ip, None, None
        self.extra_cookies = {}
        self.last = None

    def call(self, method, path, body=None, headers=None):
        h = {"host": "localhost"}
        ck_parts = []
        if self.cookie:
            ck_parts.append(f"sid={self.cookie}")
        for k, v in self.extra_cookies.items():
            if v:
                ck_parts.append(f"{k}={v}")
        if ck_parts:
            h["cookie"] = "; ".join(ck_parts)
        if self.csrf and method != "GET":
            h["x-csrf-token"] = self.csrf
        h.update(headers or {})
        path, _, qs = path.partition("?")
        from urllib.parse import parse_qs
        req = Request(method, path, parse_qs(qs), h, json.dumps(body).encode() if body is not None else b"", self.ip)
        resp = self.app.handle(req)
        self.last = resp
        for c in resp.cookies:
            k, val = c.split(";")[0].split("=", 1)
            if k == "sid":
                self.cookie = val or None
            elif val:
                self.extra_cookies[k] = val
            else:
                self.extra_cookies.pop(k, None)
        try:
            data = json.loads(resp.body) if resp.headers.get("Content-Type", "").startswith("application/json") else resp.body
        except ValueError:
            data = resp.body
        return resp.status, data

    def get(self, p, **k): return self.call("GET", p, **k)
    def post(self, p, b=None, **k): return self.call("POST", p, b if b is not None else {}, **k)
    def put(self, p, b=None, **k): return self.call("PUT", p, b if b is not None else {}, **k)
    def delete(self, p, **k): return self.call("DELETE", p, **k)

    def login(self, tenant, user, pw):
        st, d = self.post("/api/login", {"tenant": tenant, "username": user, "password": pw})
        if st == 200:
            self.csrf = d["csrf"]
        return st, d


class AppTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cs_test_")
        self.settings = fast_settings(self.tmp)
        self.app = App(self.settings)
        self.mgr = self.app.mgr

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def make_tenant(self, slug="alfa", name="Alfa A.Ş.", pw=PW_A):
        return self.mgr.create_tenant(slug, name, "admin", pw)

    def admin_client(self, slug="alfa", pw=PW_A, ip="10.0.0.1"):
        c = Client(self.app, ip)
        st, d = c.login(slug, "admin", pw)
        assert st == 200, d
        return c
