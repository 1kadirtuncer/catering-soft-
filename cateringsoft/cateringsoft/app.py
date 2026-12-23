"""HTTP uygulama çekirdeği: istek/yanıt, yönlendirme, kimlik doğrulama, güvenlik başlıkları.
Soket katmanından bağımsızdır; testler `App.handle()` çağırarak çalışır."""
from __future__ import annotations

import hmac
import json
import logging
import re
import threading
from dataclasses import dataclass, field
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, urlsplit

from . import integrity, rbac, security, util
from .config import Settings, static_dir
from .db import Actor
from .logging_setup import new_error_id
from .security import RateLimiter, SessionStore
from .tenants import TenantManager
from .util import AppError, AuthError, NotFound, PermissionDenied, ValidationError

log = logging.getLogger("cateringsoft.app")

CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}
COOKIE_NAME = "sid"
DEV_HOLD_COOKIE = "dev_hold"
LOCAL_IPS = frozenset({"127.0.0.1", "::1", "::ffff:127.0.0.1"})
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "[::1]"})
STATIC_TYPES = {".html": "text/html; charset=utf-8", ".js": "application/javascript; charset=utf-8",
                ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png"}


def _extract_host(host_header: str) -> str:
    h = (host_header or "").strip().lower()
    if not h:
        return ""
    if h.startswith("["):
        end = h.find("]")
        return h[: end + 1] if end != -1 else h
    return h.split(":", 1)[0]


@dataclass
class Request:
    method: str
    path: str
    query: dict = field(default_factory=dict)
    headers: dict = field(default_factory=dict)      # küçük harfli anahtarlar
    body: bytes = b""
    ip: str = "0.0.0.0"

    @property
    def cookies(self) -> dict:
        c = SimpleCookie()
        try:
            c.load(self.headers.get("cookie", ""))
        except Exception:
            return {}
        return {k: m.value for k, m in c.items()}

    def json(self) -> dict:
        if not self.body:
            return {}
        try:
            data = json.loads(self.body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ValidationError("Geçersiz JSON gövdesi") from None
        if not isinstance(data, dict):
            raise ValidationError("JSON gövdesi bir nesne olmalı")
        return data

    def arg(self, name, default=None):
        v = self.query.get(name)
        return v[0] if v else default


@dataclass
class Response:
    status: int = 200
    body: bytes = b""
    headers: dict = field(default_factory=dict)
    cookies: list = field(default_factory=list)


def json_response(status: int, data) -> Response:
    return Response(status, json.dumps(data, ensure_ascii=False).encode("utf-8"),
                    {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store"})


@dataclass
class Ctx:
    tenant: object
    actor: Actor
    user: dict
    perms: set
    session: dict
    token: str

    def need(self, perm: str) -> None:
        rbac.require(self.perms, perm)


ROUTES: list[tuple[str, re.Pattern, object, bool]] = []     # (method, regex, fn, public)


def route(method: str, pattern: str, public: bool = False):
    rx = re.compile("^" + re.sub(r"<(\w+)>", r"(?P<\1>[^/]+)", pattern) + "$")

    def deco(fn):
        ROUTES.append((method, rx, fn, public))
        return fn
    return deco


class App:
    def __init__(self, settings: Settings | None = None):
        from . import api  # noqa: F401  (rotaları kaydeder)
        self.settings = settings or Settings()
        self.mgr = TenantManager(self.settings)
        self.sessions = SessionStore(self.mgr, self.settings)
        self.limiter = RateLimiter()
        self.alarms: dict[str, dict] = {}
        self._alarm_sigs: dict[str, str] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ---------------------------------------------------------------- yardımcılar
    def client_ip(self, peer: str, headers: dict) -> str:
        if self.settings.trust_proxy and headers.get("x-forwarded-for"):
            return headers["x-forwarded-for"].split(",")[0].strip()[:45]
        return peer

    def cookie_header(self, token: str, max_age: int, name: str = COOKIE_NAME) -> str:
        c = f"{name}={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age={max_age}"
        if self.settings.secure_cookies:
            c += "; Secure"
        return c

    def is_dev_bypass_allowed(self, req: Request) -> bool:
        """Geliştirici modu yalnızca ayar açıkken VE istek doğrudan localhost/127.0.0.1 üzerinden geldiğinde çalışır."""
        if not self.settings.dev_mode:
            return False
        if req.ip not in LOCAL_IPS:
            return False
        xff = req.headers.get("x-forwarded-for", "")
        if xff and any(part.strip() not in LOCAL_IPS for part in xff.split(",") if part.strip()):
            return False
        host_only = _extract_host(req.headers.get("host", ""))
        if host_only and host_only not in LOCAL_HOSTS:
            return False
        if (req.headers.get("sec-fetch-site") or "").strip().lower() == "cross-site":
            return False
        origin = req.headers.get("origin")
        if origin:
            sp = urlsplit(origin)
            if (sp.hostname or "").lower() not in {"localhost", "127.0.0.1", "::1"}:
                return False
            if host_only and sp.netloc.lower() != (req.headers.get("host") or "").strip().lower():
                return False
        return True

    # --------------------------------------------------------------- ana akış
    def handle(self, req: Request) -> Response:
        try:
            resp = self._dispatch(req)
        except AppError as e:
            if e.code == "integrity_violation":
                self.mgr.log_event("INTEGRITY_VIOLATION", None, req.ip, f"{req.method} {req.path}: {e}")
            resp = json_response(e.status, {"error": e.code, "message": str(e), **e.extra})
            if e.status == 429 and "retry_after" in e.extra:
                resp.headers["Retry-After"] = str(e.extra["retry_after"])
        except Exception:
            eid = new_error_id()
            log.exception("İşlenemeyen hata [%s] %s %s", eid, req.method, req.path)
            resp = json_response(500, {"error": "internal_error", "error_id": eid,
                                       "message": f"Beklenmeyen bir hata oluştu (kod: {eid}). Günlüğe kaydedildi."})
        resp.headers.update(SECURITY_HEADERS)
        return resp

    def _dispatch(self, req: Request) -> Response:
        path = req.path
        if path.startswith("/api/"):
            self.limiter.hit("api:" + req.ip, self.settings.api_limit, self.settings.api_window)
            allowed = []
            for method, rx, fn, public in ROUTES:
                m = rx.match(path)
                if not m:
                    continue
                allowed.append(method)
                if method != req.method:
                    continue
                ctx = None if public else self._authenticate(req)
                result = fn(self, req, ctx, **m.groupdict()) if not public else fn(self, req, **m.groupdict())
                if isinstance(result, Response):
                    resp = result
                else:
                    status, data = result if isinstance(result, tuple) else (200, result)
                    resp = json_response(status, data)
                auto_cookie = getattr(req, "_auto_dev_cookie", None)
                if auto_cookie:
                    resp.cookies.append(auto_cookie)
                return resp
            if allowed:
                r = json_response(405, {"error": "method_not_allowed", "message": "Yöntem desteklenmiyor"})
                r.headers["Allow"] = ", ".join(sorted(set(allowed)))
                return r
            raise NotFound("Uç nokta bulunamadı")
        if req.method not in ("GET", "HEAD"):
            return json_response(405, {"error": "method_not_allowed", "message": "Yöntem desteklenmiyor"})
        return self._static(path)

    def _static(self, path: str) -> Response:
        name = "index.html" if path in ("/", "") else path[len("/static/"):] if path.startswith("/static/") else None
        root = static_dir()
        f = (root / name).resolve() if name and re.fullmatch(r"[A-Za-z0-9._-]+", name) else None
        if not f or root.resolve() not in f.parents or not f.is_file() or f.suffix not in STATIC_TYPES:
            return json_response(404, {"error": "not_found", "message": "Bulunamadı"})
        return Response(200, f.read_bytes(), {"Content-Type": STATIC_TYPES[f.suffix], "Cache-Control": "no-cache"})

    # ------------------------------------------------------------- kimlik doğrulama
    def _authenticate(self, req: Request) -> Ctx:
        token = req.cookies.get(COOKIE_NAME)
        session = self.sessions.get(token)
        auto_dev = False
        if not session:
            if self.is_dev_bypass_allowed(req) and req.cookies.get(DEV_HOLD_COOKIE) != "1":
                from . import auth
                res = auth.dev_login(self, req.headers.get("x-dev-tenant"), req.ip)
                token = res["token"]
                session = self.sessions.get(token)
                req._auto_dev_cookie = self.cookie_header(token, self.settings.session_absolute)
                auto_dev = True
            else:
                raise AuthError("Oturum yok veya süresi doldu")
        tenant = self.mgr.get(session["tenant"])
        if tenant is None:
            self.sessions.destroy(token)
            raise AuthError("Şirket bulunamadı veya pasif")
        with tenant.reader() as tx:
            user = tx.get("users", session["user_id"])      # mühür doğrulanır (rol/parola oynanmış mı?)
            if not user or not user["active"]:
                self.sessions.destroy(token)
                raise AuthError("Kullanıcı pasif veya silinmiş")
            perms = rbac.permissions_for(tx, user["role"])
        if req.method not in ("GET", "HEAD"):
            # SameSite=Strict'e ek olarak CSRF belirteci ve Origin denetimi
            if not auto_dev and not hmac.compare_digest(req.headers.get("x-csrf-token", ""), session["csrf"]):
                raise PermissionDenied("CSRF belirteci geçersiz")
            origin = req.headers.get("origin")
            if origin and urlsplit(origin).netloc != req.headers.get("host", ""):
                raise PermissionDenied("Geçersiz Origin")
        actor = Actor(user["id"], user["username"], user["role"], req.ip)
        return Ctx(tenant, actor, user, perms, session, token)

    # ------------------------------------------------------- bütünlük gözcüsü
    def check_integrity(self) -> dict:
        """Tüm şirketlerin denetim zinciri + satır mühürlerini doğrular, alarm üretir."""
        results = {}
        for t in self.mgr.list():
            tenant = self.mgr.get(t["slug"])
            if not tenant:
                continue
            res = integrity.full_check(tenant, self.mgr.get_anchor(t["slug"]))
            results[t["slug"]] = res
            if res["ok"]:
                self.alarms.pop(t["slug"], None)
                self._alarm_sigs.pop(t["slug"], None)
                continue
            self.alarms[t["slug"]] = res
            sig = json.dumps([res["audit"]["issues"], res["data_issues"]], sort_keys=True)
            if self._alarm_sigs.get(t["slug"]) != sig:
                self._alarm_sigs[t["slug"]] = sig
                n = len(res["audit"]["issues"]) + len(res["data_issues"])
                self.mgr.log_event("INTEGRITY_ALARM", t["slug"], None, f"{n} sorun tespit edildi")
                try:
                    with tenant.tx(Actor(username="integrity-watcher")) as tx:
                        tx.audit("INTEGRITY_ALARM", "system", None, {"issues": n})
                except Exception:
                    log.exception("alarm audit kaydı yazılamadı")
        return results

    def start_watcher(self) -> None:
        def loop():
            while not self._stop.wait(self.settings.integrity_interval):
                try:
                    self.check_integrity()
                    self.sessions.purge_expired()
                except Exception:
                    log.exception("bütünlük gözcüsü hatası")
        self._thread = threading.Thread(target=loop, name="integrity-watcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
