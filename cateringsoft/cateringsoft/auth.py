"""Kimlik doğrulama: brute-force kilitleme, zamanlama eşitleme, oturum açma."""
from __future__ import annotations

from . import security, util
from .db import Actor
from .util import AuthError

GENERIC = "Şirket kodu, kullanıcı adı veya parola hatalı (ya da hesap geçici olarak kilitli)"
_dummy_hash: dict[tuple, str] = {}


def _dummy(settings) -> str:
    key = (settings.scrypt_n, settings.scrypt_r, settings.scrypt_p)
    if key not in _dummy_hash:
        _dummy_hash[key] = security.hash_password("dummy-Password-0!", *key)
    return _dummy_hash[key]


def login(app, tenant_slug: str, username: str, password: str, ip: str) -> dict:
    s, mgr = app.settings, app.mgr
    tenant_slug = (tenant_slug or "").strip().lower()
    username = (username or "").strip()
    password = password if isinstance(password, str) else ""
    if len(username) > 64 or len(password) > 256:
        raise AuthError(GENERIC)

    tenant = mgr.get(tenant_slug)
    if tenant is None:
        security.verify_password(password, _dummy(s))       # zamanlama farkını gizle
        mgr.log_event("LOGIN_UNKNOWN_TENANT", tenant_slug[:40], ip, f"user={username[:40]}")
        raise AuthError(GENERIC)

    actor = Actor(None, username[:40] or "?", "anonymous", ip)
    outcome = {"ok": False, "user": None}
    with tenant.tx(actor) as tx:
        u = tx.one("SELECT * FROM users WHERE username=?", (username,))
        if u is None:
            security.verify_password(password, _dummy(s))
            tx.audit("LOGIN_FAILED", "users", None, {"reason": "unknown_user"})
        else:
            actor.user_id = u["id"]
            now = util.now()
            if u["locked_until"] > now:
                tx.audit("LOGIN_BLOCKED", "users", u["id"], {"reason": "locked", "until": int(u["locked_until"])})
            elif not u["active"]:
                security.verify_password(password, _dummy(s))
                tx.audit("LOGIN_FAILED", "users", u["id"], {"reason": "inactive"})
            else:
                tx.verify_row("users", u["id"])            # rol/parola oynanmış mı?
                if security.verify_password(password, u["password_hash"]):
                    vals = {"failed_attempts": 0, "lock_count": 0, "locked_until": 0, "last_login": util.iso()}
                    if security.needs_rehash(u["password_hash"], s.scrypt_n, s.scrypt_r, s.scrypt_p):
                        vals["password_hash"] = security.hash_password(password, s.scrypt_n, s.scrypt_r, s.scrypt_p)
                    tx.update("users", u["id"], vals)
                    actor.role = u["role"]
                    actor.username = u["username"]
                    tx.audit("LOGIN", "users", u["id"], {})
                    outcome = {"ok": True, "user": u}
                else:
                    fails = u["failed_attempts"] + 1
                    vals = {"failed_attempts": fails}
                    details = {"reason": "bad_password", "attempt": fails}
                    if fails >= s.max_failed_logins:
                        lock_count = u["lock_count"] + 1
                        secs = min(s.lock_seconds * 2 ** (lock_count - 1), s.max_lock_seconds)
                        vals.update(failed_attempts=0, lock_count=lock_count, locked_until=now + secs)
                        details["locked_seconds"] = secs
                    tx.update("users", u["id"], vals)
                    tx.audit("ACCOUNT_LOCKED" if "locked_seconds" in details else "LOGIN_FAILED",
                             "users", u["id"], details)
    if not outcome["ok"]:
        mgr.log_event("LOGIN_FAILED", tenant.slug, ip, f"user={username[:40]}")
        raise AuthError(GENERIC)
    user = outcome["user"]
    token, csrf = app.sessions.create(tenant.slug, user["id"], ip)
    return {"token": token, "csrf": csrf, "user_id": user["id"]}


def dev_login(app, tenant_slug: str | None, ip: str) -> dict:
    """Yalnızca yerel geliştirici modunda (localhost / 127.0.0.1) parola sormadan admin oturumu açar."""
    mgr = app.mgr
    tenants = [t for t in mgr.list() if t["active"]]
    if not tenants:
        from .demo import seed_demo
        seed_demo(mgr)
        tenants = [t for t in mgr.list() if t["active"]]
    if not tenants:
        raise AuthError("Geliştirici girişi için aktif şirket bulunamadı")

    wanted = (tenant_slug or "").strip().lower() or (app.settings.dev_tenant or "").strip().lower()
    tenant = mgr.get(wanted) if wanted else None
    if tenant is None:
        tenant = mgr.get(tenants[0]["slug"])
    if tenant is None:
        raise AuthError("Geliştirici girişi için aktif şirket bulunamadı")

    actor = Actor(None, "dev-bypass", "admin", ip)
    with tenant.tx(actor) as tx:
        u = tx.one("SELECT * FROM users WHERE role='admin' AND active=1 ORDER BY id ASC LIMIT 1")
        if u is None:
            raise AuthError(f"'{tenant.slug}' şirketinde aktif yönetici (admin) hesabı bulunamadı")
        tx.verify_row("users", u["id"])
        actor.user_id = u["id"]
        actor.username = u["username"]
        tx.update("users", u["id"], {"last_login": util.iso()})
        tx.audit("DEV_LOGIN", "users", u["id"], {"bypass": "localhost"})
    mgr.log_event("DEV_LOGIN", tenant.slug, ip, f"user={u['username']}")
    token, csrf = app.sessions.create(tenant.slug, u["id"], ip)
    return {"token": token, "csrf": csrf, "user": u, "tenant": tenant}
