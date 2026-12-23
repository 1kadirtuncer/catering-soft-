"""Parola özeti (scrypt), parola politikası, hız sınırlayıcı, oturum deposu."""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import threading
from collections import defaultdict, deque

from . import util
from .util import RateLimited, ValidationError

MAXMEM = 256 * 1024 * 1024


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode("ascii")


def hash_password(password: str, n: int = 2 ** 15, r: int = 8, p: int = 1) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, maxmem=MAXMEM, dklen=32)
    return f"scrypt${n}${r}${p}${_b64(salt)}${_b64(dk)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, dk = stored.split("$")
        if algo != "scrypt":
            return False
        n, r, p = int(n), int(r), int(p)
        if n > 2 ** 17 or r > 16 or p > 4:       # bozuk/saldırgan parametreye karşı üst sınır
            return False
        salt_b, dk_b = base64.b64decode(salt), base64.b64decode(dk)
        calc = hashlib.scrypt(password.encode("utf-8"), salt=salt_b, n=n, r=r, p=p, maxmem=MAXMEM, dklen=len(dk_b))
        return hmac.compare_digest(calc, dk_b)
    except Exception:
        return False


def needs_rehash(stored: str, n: int, r: int, p: int) -> bool:
    try:
        _, sn, sr, sp, *_ = stored.split("$")
        return (int(sn), int(sr), int(sp)) != (n, r, p)
    except Exception:
        return True


def validate_password_policy(password: str, username: str = "") -> None:
    problems = []
    if not isinstance(password, str) or len(password) < 10:
        problems.append("en az 10 karakter olmalı")
    else:
        if len(password) > 128:
            problems.append("en çok 128 karakter olmalı")
        if not any(c.islower() for c in password):
            problems.append("küçük harf içermeli")
        if not any(c.isupper() for c in password):
            problems.append("büyük harf içermeli")
        if not any(c.isdigit() for c in password):
            problems.append("rakam içermeli")
        if not any(not c.isalnum() for c in password):
            problems.append("özel karakter içermeli")
        if username and username.lower() in password.lower():
            problems.append("kullanıcı adını içermemeli")
    if problems:
        raise ValidationError("Parola politikasına uymuyor: " + ", ".join(problems))


class RateLimiter:
    """Kayan pencere (sliding window) IP/anahtar bazlı hız sınırı."""

    def __init__(self):
        self._hits: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()
        self._ops = 0

    def hit(self, key: str, limit: int, window: int) -> None:
        t = util.now()
        with self._lock:
            dq = self._hits[key]
            while dq and dq[0] <= t - window:
                dq.popleft()
            if len(dq) >= limit:
                retry = int(dq[0] + window - t) + 1
                raise RateLimited(f"Çok fazla istek. {retry} sn sonra tekrar deneyin.",
                                  extra={"retry_after": retry})
            dq.append(t)
            self._ops += 1
            if self._ops % 1000 == 0:
                self._gc(t, window)

    def _gc(self, t: float, window: int) -> None:
        for k in [k for k, dq in self._hits.items() if not dq or dq[-1] <= t - window]:
            del self._hits[k]


class SessionStore:
    """Oturumlar master veritabanında; yalnızca token'ın SHA-256 özeti saklanır."""

    def __init__(self, mgr, settings):
        self.mgr, self.s = mgr, settings

    @staticmethod
    def _h(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    def create(self, tenant: str, user_id: int, ip: str) -> tuple[str, str]:
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
        t = util.now()
        with self.mgr.master() as m:
            m.execute("INSERT INTO sessions VALUES(?,?,?,?,?,?,?)", (self._h(token), tenant, user_id, csrf, t, t, ip))
        return token, csrf

    def get(self, token: str | None) -> dict | None:
        if not token or len(token) > 100:
            return None
        t = util.now()
        with self.mgr.master() as m:
            row = m.execute("SELECT * FROM sessions WHERE token_hash=?", (self._h(token),)).fetchone()
            if not row:
                return None
            if t - row["last_seen"] > self.s.session_idle or t - row["created"] > self.s.session_absolute:
                m.execute("DELETE FROM sessions WHERE token_hash=?", (row["token_hash"],))
                return None
            if t - row["last_seen"] > 30:
                m.execute("UPDATE sessions SET last_seen=? WHERE token_hash=?", (t, row["token_hash"]))
            return dict(row)

    def destroy(self, token: str | None) -> None:
        if token:
            with self.mgr.master() as m:
                m.execute("DELETE FROM sessions WHERE token_hash=?", (self._h(token),))

    def destroy_user(self, tenant: str, user_id: int, except_token: str | None = None) -> None:
        with self.mgr.master() as m:
            if except_token:
                m.execute("DELETE FROM sessions WHERE tenant=? AND user_id=? AND token_hash<>?",
                          (tenant, user_id, self._h(except_token)))
            else:
                m.execute("DELETE FROM sessions WHERE tenant=? AND user_id=?", (tenant, user_id))

    def purge_expired(self) -> None:
        t = util.now()
        with self.mgr.master() as m:
            m.execute("DELETE FROM sessions WHERE ?-last_seen>? OR ?-created>?",
                      (t, self.s.session_idle, t, self.s.session_absolute))
