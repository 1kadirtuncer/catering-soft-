"""Şirket (tenant) yöneticisi: master DB, şirket oluşturma/arama, şema yükseltme, audit çapası."""
from __future__ import annotations

import logging
import secrets
import sqlite3
from contextlib import contextmanager

from . import db, rbac, security, units, util
from .config import Settings
from .util import Conflict, ValidationError

log = logging.getLogger("cateringsoft.tenants")


class TenantManager:
    def __init__(self, settings: Settings):
        self.s = settings
        settings.ensure_dirs()
        self._migrated: set[str] = set()
        with self.master() as m:
            db.migrate_master(m)

    @contextmanager
    def master(self):
        conn = db.connect(self.s.master_path)
        try:
            yield conn
        finally:
            conn.close()

    # --------------------------------------------------------------- şirketler
    def _build(self, row) -> db.Tenant:
        t = db.Tenant(row["slug"], row["name"], self.s.tenants_dir / f"{row['slug']}.db",
                      row["hmac_key"], anchor_cb=self.anchor)
        if row["slug"] not in self._migrated and t.path.exists():
            t.ensure_migrated()
            self._migrated.add(row["slug"])
        return t

    def get(self, slug: str) -> db.Tenant | None:
        """Yalnızca doğrulanmış slug ile; yol enjeksiyonu mümkün değil."""
        if not isinstance(slug, str) or not db.SLUG_RE.match(slug):
            return None
        with self.master() as m:
            row = m.execute("SELECT * FROM tenants WHERE slug=? AND active=1", (slug,)).fetchone()
        return self._build(row) if row else None

    def list(self) -> list[dict]:
        with self.master() as m:
            return [dict(r) for r in m.execute(
                "SELECT slug,name,tax_no,phone,address,active,audit_count,created_at FROM tenants ORDER BY slug")]

    def create_tenant(self, slug: str, name: str, admin_username: str, admin_password: str,
                      admin_full_name: str = "", *, tax_no: str = "", phone: str = "", address: str = "") -> db.Tenant:
        from .services import users
        slug = (slug or "").strip().lower()
        if not db.SLUG_RE.match(slug):
            raise ValidationError("Şirket kodu: 2-32 karakter, küçük harf/rakam/-/_ olmalı")
        name = util.text(name, "Şirket adı", 2, 100)
        tax_no = util.text(tax_no, "Vergi no", 0, 20, required=False)
        phone = util.text(phone, "Telefon", 0, 30, required=False)
        address = util.text(address, "Adres", 0, 200, required=False)
        security.validate_password_policy(admin_password, admin_username)
        key = secrets.token_hex(32)
        try:
            with self.master() as m:
                m.execute(
                    "INSERT INTO tenants(slug,name,tax_no,phone,address,active,hmac_key,created_at)"
                    " VALUES(?,?,?,?,?,1,?,?)",
                    (slug, name, tax_no, phone, address, key, util.iso()),
                )
        except sqlite3.IntegrityError:
            raise Conflict(f"'{slug}' kodlu şirket zaten var") from None
        path = self.s.tenants_dir / f"{slug}.db"
        try:
            with self.master() as m:
                row = m.execute("SELECT * FROM tenants WHERE slug=?", (slug,)).fetchone()
            tenant = db.Tenant(row["slug"], row["name"], path, row["hmac_key"], anchor_cb=self.anchor)
            tenant.init_schema()
            self._migrated.add(slug)
            actor = db.Actor(username="system")
            with tenant.tx(actor) as tx:
                rbac.seed_permissions(tx)
                units.seed_units(tx)
                uid = users.create_user(tx, self.s, admin_username, admin_password, "admin", admin_full_name)
                tx.audit("TENANT_CREATE", "tenant", slug, {"name": name, "admin_user_id": uid})
            return tenant
        except Exception:
            self._migrated.discard(slug)
            with self.master() as m:
                m.execute("DELETE FROM tenants WHERE slug=?", (slug,))
            for suffix in ("", "-wal", "-shm"):
                p = path.with_name(path.name + suffix)
                if p.exists():
                    p.unlink()
            raise

    def anchor(self, slug: str, count: int, head: str) -> None:
        """Audit zincirinin son halkasını master'a yaz (yalnızca ileri doğru)."""
        with self.master() as m:
            m.execute("UPDATE tenants SET audit_count=?, audit_head=? WHERE slug=? AND audit_count<?",
                      (count, head, slug, count))

    def get_anchor(self, slug: str) -> tuple[int, str] | None:
        with self.master() as m:
            r = m.execute("SELECT audit_count, audit_head FROM tenants WHERE slug=?", (slug,)).fetchone()
        return (r["audit_count"], r["audit_head"]) if r else None

    # ---------------------------------------------------------- güvenlik olayları
    def log_event(self, kind: str, tenant: str | None = None, ip: str | None = None, detail: str = "") -> None:
        try:
            with self.master() as m:
                m.execute("INSERT INTO security_events(ts,kind,tenant,ip,detail) VALUES(?,?,?,?,?)",
                          (util.iso(), kind, tenant, ip, detail[:500]))
        except Exception:      # günlükleme hiçbir zaman isteği düşürmemeli
            log.exception("security event yazılamadı")
        log.warning("SECURITY %s tenant=%s ip=%s %s", kind, tenant, ip, detail)

    def events(self, limit: int = 100) -> list[dict]:
        with self.master() as m:
            return [dict(r) for r in m.execute("SELECT * FROM security_events ORDER BY id DESC LIMIT ?", (limit,))]
