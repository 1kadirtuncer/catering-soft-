"""Zincirsiz (stateless) SQLite katmanı: master + şirket (tenant) veritabanları ve şema göçü (v2).

Her şirketin ayrı bir SQLite dosyası vardır (tenants/<slug>.db). Bir oturum yalnızca
kendi şirketinin dosyasına bağlanabilir; şirket kimliği istemciden değil, sunucudaki
oturum kaydından alınır.
"""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from . import audit, integrity, util
from .util import IntegrityViolation, dec, fmt, iso

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,31}$")
SCHEMA_VERSION = 3

MASTER_SCHEMA = """
CREATE TABLE IF NOT EXISTS tenants(
  slug TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  tax_no TEXT NOT NULL DEFAULT '',
  phone TEXT NOT NULL DEFAULT '',
  address TEXT NOT NULL DEFAULT '',
  active INTEGER NOT NULL DEFAULT 1,
  hmac_key TEXT NOT NULL,
  audit_count INTEGER NOT NULL DEFAULT 0,
  audit_head TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions(
  token_hash TEXT PRIMARY KEY,
  tenant TEXT NOT NULL,
  user_id INTEGER NOT NULL,
  csrf TEXT NOT NULL,
  created REAL NOT NULL,
  last_seen REAL NOT NULL,
  ip TEXT
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(tenant, user_id);
CREATE TABLE IF NOT EXISTS security_events(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  kind TEXT NOT NULL,
  tenant TEXT,
  ip TEXT,
  detail TEXT
);
"""

TENANT_SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT NOT NULL UNIQUE COLLATE NOCASE,
  full_name TEXT NOT NULL DEFAULT '',
  role TEXT NOT NULL,
  password_hash TEXT NOT NULL,
  active INTEGER NOT NULL DEFAULT 1,
  must_change_password INTEGER NOT NULL DEFAULT 0,
  failed_attempts INTEGER NOT NULL DEFAULT 0,
  lock_count INTEGER NOT NULL DEFAULT 0,
  locked_until REAL NOT NULL DEFAULT 0,
  last_login TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS role_permissions(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  role TEXT NOT NULL,
  permission TEXT NOT NULL,
  UNIQUE(role, permission)
);
CREATE TABLE IF NOT EXISTS categories(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  code TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL UNIQUE COLLATE NOCASE,
  description TEXT NOT NULL DEFAULT '',
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS units(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  code TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  dimension TEXT NOT NULL CHECK(dimension IN ('mass','volume','count','package')),
  base_code TEXT,
  factor_to_base TEXT,
  is_base INTEGER NOT NULL DEFAULT 0,
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS companies(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  code TEXT UNIQUE,
  name TEXT NOT NULL UNIQUE COLLATE NOCASE,
  company_type TEXT NOT NULL DEFAULT 'supplier' CHECK(company_type IN ('supplier','customer','both')),
  tax_no TEXT NOT NULL DEFAULT '',
  tax_office TEXT NOT NULL DEFAULT '',
  contact_name TEXT NOT NULL DEFAULT '',
  phone TEXT NOT NULL DEFAULT '',
  email TEXT NOT NULL DEFAULT '',
  address TEXT NOT NULL DEFAULT '',
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS materials(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  code TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  item_type TEXT NOT NULL DEFAULT 'food' CHECK(item_type IN ('food','consumable','packaging')),
  category_id INTEGER REFERENCES categories(id),
  category TEXT NOT NULL DEFAULT '',
  unit_id INTEGER REFERENCES units(id),
  base_unit TEXT NOT NULL,
  barcode TEXT UNIQUE,
  critical_stock TEXT NOT NULL DEFAULT '0',
  stock_qty TEXT NOT NULL DEFAULT '0',
  avg_cost TEXT NOT NULL DEFAULT '0',
  last_cost TEXT NOT NULL DEFAULT '0',
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_materials_category ON materials(category_id);
CREATE INDEX IF NOT EXISTS idx_materials_type ON materials(item_type);
CREATE TABLE IF NOT EXISTS material_units(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  material_id INTEGER NOT NULL REFERENCES materials(id),
  unit_id INTEGER REFERENCES units(id),
  unit TEXT NOT NULL,
  factor TEXT NOT NULL,
  UNIQUE(material_id, unit)
);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  code TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  event_type TEXT NOT NULL DEFAULT 'kurumsal',
  company_id INTEGER REFERENCES companies(id),
  event_date TEXT NOT NULL,
  guest_count INTEGER NOT NULL DEFAULT 1,
  location TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'planned' CHECK(status IN ('planned','completed','cancelled')),
  total_cost TEXT NOT NULL DEFAULT '0',
  note TEXT NOT NULL DEFAULT '',
  created_by TEXT NOT NULL,
  created_at TEXT NOT NULL,
  completed_at TEXT,
  cancelled_at TEXT,
  cancel_reason TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_date ON events(event_date, id);
CREATE INDEX IF NOT EXISTS idx_events_company ON events(company_id);
CREATE TABLE IF NOT EXISTS event_items(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  event_id INTEGER NOT NULL REFERENCES events(id),
  item_kind TEXT NOT NULL DEFAULT 'product' CHECK(item_kind IN ('product','recipe')),
  material_id INTEGER REFERENCES materials(id),
  recipe_id INTEGER REFERENCES recipes(id),
  qty TEXT NOT NULL,
  unit TEXT NOT NULL DEFAULT '',
  base_qty TEXT NOT NULL DEFAULT '0',
  unit_cost TEXT NOT NULL DEFAULT '0',
  line_cost TEXT NOT NULL DEFAULT '0',
  note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_event_items_event ON event_items(event_id);
CREATE TABLE IF NOT EXISTS invoices(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  doc_type TEXT NOT NULL CHECK(doc_type IN ('invoice','goods_receipt','sale','purchase_return')),
  invoice_no TEXT NOT NULL,
  invoice_date TEXT NOT NULL,
  due_date TEXT,
  company_id INTEGER NOT NULL REFERENCES companies(id),
  event_id INTEGER REFERENCES events(id),
  status TEXT NOT NULL CHECK(status IN ('posted','cancelled')),
  net_total TEXT NOT NULL,
  vat_total TEXT NOT NULL,
  grand_total TEXT NOT NULL,
  note TEXT NOT NULL DEFAULT '',
  created_by TEXT NOT NULL,
  created_at TEXT NOT NULL,
  cancelled_at TEXT,
  cancel_reason TEXT,
  UNIQUE(company_id, doc_type, invoice_no)
);
CREATE INDEX IF NOT EXISTS idx_invoices_company ON invoices(company_id, invoice_date);
CREATE INDEX IF NOT EXISTS idx_invoices_event ON invoices(event_id) WHERE event_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS invoice_lines(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  invoice_id INTEGER NOT NULL REFERENCES invoices(id),
  material_id INTEGER NOT NULL REFERENCES materials(id),
  qty TEXT NOT NULL,
  unit TEXT NOT NULL,
  unit_price TEXT NOT NULL,
  vat_rate TEXT NOT NULL,
  base_qty TEXT NOT NULL,
  base_unit_cost TEXT NOT NULL,
  line_net TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS recipes(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE,
  yield_portions INTEGER NOT NULL,
  sale_price TEXT NOT NULL DEFAULT '0',
  notes TEXT NOT NULL DEFAULT '',
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS recipe_items(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  recipe_id INTEGER NOT NULL REFERENCES recipes(id),
  material_id INTEGER NOT NULL REFERENCES materials(id),
  qty TEXT NOT NULL,
  unit TEXT NOT NULL,
  waste_pct TEXT NOT NULL DEFAULT '0',
  base_qty TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS production_orders(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  recipe_id INTEGER NOT NULL REFERENCES recipes(id),
  recipe_name TEXT NOT NULL,
  event_id INTEGER REFERENCES events(id),
  portions INTEGER NOT NULL,
  production_date TEXT NOT NULL,
  total_cost TEXT NOT NULL,
  unit_cost TEXT NOT NULL,
  note TEXT NOT NULL DEFAULT '',
  created_by TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS stock_movements(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  material_id INTEGER NOT NULL REFERENCES materials(id),
  ts TEXT NOT NULL,
  movement_date TEXT NOT NULL,
  direction TEXT NOT NULL CHECK(direction IN ('in','out')),
  kind TEXT NOT NULL,
  tx_qty TEXT NOT NULL,
  tx_unit TEXT NOT NULL,
  qty_delta TEXT NOT NULL,
  unit_cost TEXT NOT NULL,
  total_cost TEXT NOT NULL,
  balance_after TEXT NOT NULL,
  invoice_id INTEGER REFERENCES invoices(id),
  event_id INTEGER REFERENCES events(id),
  company_id INTEGER REFERENCES companies(id),
  ref_type TEXT,
  ref_id INTEGER,
  username TEXT NOT NULL,
  note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_mov_material ON stock_movements(material_id, id);
CREATE INDEX IF NOT EXISTS idx_mov_invoice ON stock_movements(invoice_id) WHERE invoice_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_mov_event ON stock_movements(event_id) WHERE event_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_mov_company ON stock_movements(company_id) WHERE company_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_mov_date ON stock_movements(movement_date, id);
CREATE TABLE IF NOT EXISTS audit_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  user_id INTEGER,
  username TEXT NOT NULL,
  action TEXT NOT NULL,
  entity TEXT NOT NULL,
  entity_id TEXT,
  details TEXT NOT NULL,
  ip TEXT NOT NULL,
  prev_hash TEXT NOT NULL,
  hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS integrity_seals(
  tbl TEXT NOT NULL,
  row_id INTEGER NOT NULL,
  fp TEXT NOT NULL,
  PRIMARY KEY(tbl, row_id)
);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log değiştirilemez'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log silinemez'); END;
CREATE TRIGGER IF NOT EXISTS mov_no_update BEFORE UPDATE ON stock_movements
BEGIN SELECT RAISE(ABORT, 'stok hareketi değiştirilemez'); END;
CREATE TRIGGER IF NOT EXISTS mov_no_delete BEFORE DELETE ON stock_movements
BEGIN SELECT RAISE(ABORT, 'stok hareketi silinemez'); END;
"""


def connect(path: Path | str) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def migrate_master(conn: sqlite3.Connection) -> None:
    conn.executescript(MASTER_SCHEMA)
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(tenants)")}
    for col in ("tax_no", "phone", "address"):
        if col not in cols:
            conn.execute(f"ALTER TABLE tenants ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")


@dataclass
class Actor:
    user_id: int | None = None
    username: str = "system"
    role: str = "system"
    ip: str = ""


class Tx:
    """Bir işlem. Mühürlü tablolara yazarken mührü otomatik günceller,
    mevcut satırı değiştirmeden önce mührünü doğrular."""

    def __init__(self, tenant: "Tenant", conn: sqlite3.Connection, actor: Actor):
        self.tenant = tenant
        self.conn = conn
        self.actor = actor
        self.anchor: tuple[int, str] | None = None

    # -- temel sorgular
    def execute(self, sql, params=()):
        return self.conn.execute(sql, params)

    def all(self, sql, params=()) -> list[dict]:
        return [dict(r) for r in self.conn.execute(sql, params)]

    def one(self, sql, params=()) -> dict | None:
        r = self.conn.execute(sql, params).fetchone()
        return dict(r) if r else None

    # -- mühür
    def _seal(self, table: str, rid: int) -> None:
        row = self.one(f"SELECT * FROM {table} WHERE id=?", (rid,))
        fp = integrity.fingerprint(self.tenant.key, table, row)
        self.conn.execute("INSERT OR REPLACE INTO integrity_seals(tbl,row_id,fp) VALUES(?,?,?)", (table, rid, fp))

    def verify_row(self, table: str, rid: int) -> dict | None:
        row = self.one(f"SELECT * FROM {table} WHERE id=?", (rid,))
        if row is None or table not in integrity.SEALED_TABLES:
            return row
        seal = self.one("SELECT fp FROM integrity_seals WHERE tbl=? AND row_id=?", (table, rid))
        expect = integrity.fingerprint(self.tenant.key, table, row)
        if not seal or seal["fp"] != expect:
            raise IntegrityViolation(
                f"Veri bütünlüğü ihlali: {table}#{rid} uygulama dışından değiştirilmiş. İşlem reddedildi.",
                extra={"table": table, "row_id": rid},
            )
        return row

    # -- yazma yardımcıları
    def insert(self, table: str, values: dict) -> int:
        cols = ",".join(values)
        marks = ",".join("?" * len(values))
        cur = self.conn.execute(f"INSERT INTO {table}({cols}) VALUES({marks})", tuple(values.values()))
        rid = cur.lastrowid
        if table in integrity.SEALED_TABLES:
            self._seal(table, rid)
        return rid

    def update(self, table: str, rid: int, values: dict) -> None:
        if table in integrity.SEALED_TABLES:
            self.verify_row(table, rid)
        sets = ",".join(f"{c}=?" for c in values)
        self.conn.execute(f"UPDATE {table} SET {sets} WHERE id=?", (*values.values(), rid))
        if table in integrity.SEALED_TABLES:
            self._seal(table, rid)

    def delete(self, table: str, rid: int) -> None:
        if table in integrity.SEALED_TABLES:
            self.verify_row(table, rid)
        self.conn.execute(f"DELETE FROM {table} WHERE id=?", (rid,))
        self.conn.execute("DELETE FROM integrity_seals WHERE tbl=? AND row_id=?", (table, rid))

    def get(self, table: str, rid: int, verify: bool = True) -> dict | None:
        if verify:
            return self.verify_row(table, rid)
        return self.one(f"SELECT * FROM {table} WHERE id=?", (rid,))

    # -- denetim logu
    def audit(self, action: str, entity: str = "", entity_id=None, details: dict | None = None) -> int:
        prev = self.one("SELECT hash FROM audit_log ORDER BY id DESC LIMIT 1")
        prev_hash = prev["hash"] if prev else audit.GENESIS
        a = self.actor
        ts = iso()
        det = json.dumps(details or {}, sort_keys=True, ensure_ascii=False, default=str)
        eid = None if entity_id is None else str(entity_id)
        h = audit.compute_hash(prev_hash, ts, a.user_id, a.username, action, entity, eid, det, a.ip)
        cur = self.conn.execute(
            "INSERT INTO audit_log(ts,user_id,username,action,entity,entity_id,details,ip,prev_hash,hash)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (ts, a.user_id, a.username, action, entity, eid, det, a.ip, prev_hash, h),
        )
        self.anchor = (cur.lastrowid, h)
        return cur.lastrowid


class Tenant:
    def __init__(self, slug: str, name: str, path: Path, key: str, anchor_cb=None):
        self.slug, self.name, self.path, self.key = slug, name, Path(path), key
        self._anchor_cb = anchor_cb

    def connect(self) -> sqlite3.Connection:
        return connect(self.path)

    def init_schema(self) -> None:
        conn = self.connect()
        try:
            conn.executescript(TENANT_SCHEMA)
            conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        finally:
            conn.close()

    def ensure_migrated(self) -> bool:
        """Eski (v1) veritabanı şemasını atomik olarak v2 veri modeline yükseltir."""
        conn = self.connect()
        try:
            ver = conn.execute("PRAGMA user_version").fetchone()[0]
            if ver >= SCHEMA_VERSION:
                return False
            tables = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "users" not in tables:
                conn.executescript(TENANT_SCHEMA)
                conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                return False
            if "companies" in tables and "events" in tables:
                mcols = {r["name"] for r in conn.execute("PRAGMA table_info(materials)")}
                if "item_type" in mcols:
                    conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                    return False
                anchor = _migrate_v2_to_v3(self, conn)
            else:
                anchor = _migrate_v1_to_v2(self, conn)
        finally:
            conn.close()
        if anchor and self._anchor_cb:
            self._anchor_cb(self.slug, *anchor)
        return True

    @contextmanager
    def tx(self, actor: Actor | None = None):
        """Yazma işlemi: ya hepsi ya hiçbiri (BEGIN IMMEDIATE)."""
        conn = self.connect()
        t = Tx(self, conn, actor or Actor())
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield t
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()
        if t.anchor and self._anchor_cb:
            self._anchor_cb(self.slug, *t.anchor)

    @contextmanager
    def reader(self, actor: Actor | None = None):
        conn = self.connect()
        try:
            conn.execute("BEGIN")
            yield Tx(self, conn, actor or Actor())
        finally:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            conn.close()


def _migrate_v1_to_v2(tenant: Tenant, conn: sqlite3.Connection) -> tuple[int, str] | None:
    """v1 -> v2 şema göçü: suppliers->companies, categories, units, events, critical_stock, stock_movements."""
    from . import rbac, units as units_mod

    # Göçten önce mevcut v1 satır mühürlerini doğrula (bozulmuş veri göçle aklanmasın)
    v1_tables = ("users", "role_permissions", "materials", "material_units", "suppliers",
                 "invoices", "invoice_lines", "recipes", "recipe_items", "stock_movements", "production_orders")
    seals = {(r["tbl"], r["row_id"]): r["fp"] for r in conn.execute("SELECT tbl,row_id,fp FROM integrity_seals")}
    for tbl in v1_tables:
        for r in conn.execute(f"SELECT * FROM {tbl}"):
            row = dict(r)
            fp = seals.get((tbl, row["id"]))
            if not fp or fp != integrity.fingerprint(tenant.key, tbl, row):
                raise IntegrityViolation(f"Göç öncesi bütünlük ihlali tespit edildi: {tbl}#{row['id']}")

    conn.execute("PRAGMA foreign_keys=OFF")
    t = Tx(tenant, conn, Actor(username="system-migration"))
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DROP TRIGGER IF EXISTS mov_no_update")
        conn.execute("DROP TRIGGER IF EXISTS mov_no_delete")

        # 1) Yeni tabloları oluştur
        conn.execute("""CREATE TABLE categories(
          id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT NOT NULL UNIQUE,
          name TEXT NOT NULL UNIQUE COLLATE NOCASE, description TEXT NOT NULL DEFAULT '',
          active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL)""")
        conn.execute("""CREATE TABLE units(
          id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
          dimension TEXT NOT NULL CHECK(dimension IN ('mass','volume','count','package')),
          base_code TEXT, factor_to_base TEXT, is_base INTEGER NOT NULL DEFAULT 0,
          active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL)""")
        conn.execute("""CREATE TABLE companies(
          id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT UNIQUE,
          name TEXT NOT NULL UNIQUE COLLATE NOCASE,
          company_type TEXT NOT NULL DEFAULT 'supplier' CHECK(company_type IN ('supplier','customer','both')),
          tax_no TEXT NOT NULL DEFAULT '', tax_office TEXT NOT NULL DEFAULT '',
          contact_name TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '',
          email TEXT NOT NULL DEFAULT '', address TEXT NOT NULL DEFAULT '',
          active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL)""")
        conn.execute("""CREATE TABLE events(
          id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
          event_type TEXT NOT NULL DEFAULT 'kurumsal', company_id INTEGER REFERENCES companies(id),
          event_date TEXT NOT NULL, guest_count INTEGER NOT NULL DEFAULT 1,
          location TEXT NOT NULL DEFAULT '',
          status TEXT NOT NULL DEFAULT 'planned' CHECK(status IN ('planned','completed','cancelled')),
          total_cost TEXT NOT NULL DEFAULT '0', note TEXT NOT NULL DEFAULT '',
          created_by TEXT NOT NULL, created_at TEXT NOT NULL,
          completed_at TEXT, cancelled_at TEXT, cancel_reason TEXT)""")
        conn.execute("""CREATE TABLE event_items(
          id INTEGER PRIMARY KEY AUTOINCREMENT, event_id INTEGER NOT NULL REFERENCES events(id),
          item_kind TEXT NOT NULL DEFAULT 'product' CHECK(item_kind IN ('product','recipe')),
          material_id INTEGER REFERENCES materials(id), recipe_id INTEGER REFERENCES recipes(id),
          qty TEXT NOT NULL, unit TEXT NOT NULL DEFAULT '', base_qty TEXT NOT NULL DEFAULT '0',
          unit_cost TEXT NOT NULL DEFAULT '0', line_cost TEXT NOT NULL DEFAULT '0',
          note TEXT NOT NULL DEFAULT '')""")

        # 2) Birimleri ve yeni RBAC izinlerini tohumla
        units_mod.seed_units(t)
        rbac.seed_permissions(t)
        unit_by_code = {r["code"]: r["id"] for r in t.all("SELECT id,code FROM units")}

        # 3) suppliers -> companies (aynı ID'lerle)
        for s in t.all("SELECT * FROM suppliers ORDER BY id"):
            conn.execute(
                "INSERT INTO companies(id,code,name,company_type,tax_no,phone,address,active,created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (s["id"], f"FRM-{s['id']:04d}", s["name"], "supplier",
                 s["tax_no"], s["phone"], s["address"], s["active"], s["created_at"]),
            )
            t._seal("companies", s["id"])
        conn.execute("DROP TABLE suppliers")
        conn.execute("DELETE FROM integrity_seals WHERE tbl='suppliers'")

        # 4) Kategorileri çıkar ve materials tablosunu critical_stock + FK'larla yenile
        cat_by_name: dict[str, int] = {}
        for idx, r in enumerate(t.all("SELECT DISTINCT TRIM(category) c FROM materials WHERE TRIM(category)<>'' ORDER BY c"), 1):
            cid = t.insert("categories", {"code": f"KAT-{idx:03d}", "name": r["c"], "description": "", "active": 1, "created_at": iso()})
            cat_by_name[r["c"].lower()] = cid

        old_mats = t.all("SELECT * FROM materials ORDER BY id")
        mat_base: dict[int, str] = {}
        conn.execute("ALTER TABLE materials RENAME TO _materials_v1")
        conn.execute("""CREATE TABLE materials(
          id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
          item_type TEXT NOT NULL DEFAULT 'food' CHECK(item_type IN ('food','consumable','packaging')),
          category_id INTEGER REFERENCES categories(id), category TEXT NOT NULL DEFAULT '',
          unit_id INTEGER REFERENCES units(id), base_unit TEXT NOT NULL, barcode TEXT UNIQUE,
          critical_stock TEXT NOT NULL DEFAULT '0', stock_qty TEXT NOT NULL DEFAULT '0',
          avg_cost TEXT NOT NULL DEFAULT '0', last_cost TEXT NOT NULL DEFAULT '0',
          active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL)""")
        for m in old_mats:
            cname = (m["category"] or "").strip()
            cid = cat_by_name.get(cname.lower()) if cname else None
            uid = unit_by_code.get(m["base_unit"])
            mat_base[m["id"]] = m["base_unit"]
            conn.execute(
                "INSERT INTO materials(id,code,name,item_type,category_id,category,unit_id,base_unit,barcode,"
                "critical_stock,stock_qty,avg_cost,last_cost,active,created_at)"
                " VALUES(?,?,?,'food',?,?,?,?,?,?,?,?,?,?,?)",
                (m["id"], m["code"], m["name"], cid, cname, uid, m["base_unit"], m["barcode"],
                 m["min_stock"], m["stock_qty"], m["avg_cost"], m["last_cost"], m["active"], m["created_at"]),
            )
            t._seal("materials", m["id"])
        conn.execute("DROP TABLE _materials_v1")

        # 5) material_units -> unit_id bağlantısı
        old_mu = t.all("SELECT * FROM material_units ORDER BY id")
        conn.execute("ALTER TABLE material_units RENAME TO _mu_v1")
        conn.execute("""CREATE TABLE material_units(
          id INTEGER PRIMARY KEY AUTOINCREMENT, material_id INTEGER NOT NULL REFERENCES materials(id),
          unit_id INTEGER REFERENCES units(id), unit TEXT NOT NULL, factor TEXT NOT NULL,
          UNIQUE(material_id, unit))""")
        for mu in old_mu:
            u = units_mod.ensure_package_unit(t, mu["unit"])
            conn.execute("INSERT INTO material_units(id,material_id,unit_id,unit,factor) VALUES(?,?,?,?,?)",
                         (mu["id"], mu["material_id"], u["id"], mu["unit"], mu["factor"]))
            t._seal("material_units", mu["id"])
        conn.execute("DROP TABLE _mu_v1")

        # 6) invoices -> company_id, due_date, event_id
        old_inv = t.all("SELECT * FROM invoices ORDER BY id")
        inv_company: dict[int, int] = {}
        conn.execute("ALTER TABLE invoices RENAME TO _inv_v1")
        conn.execute("""CREATE TABLE invoices(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          doc_type TEXT NOT NULL CHECK(doc_type IN ('invoice','goods_receipt','sale','purchase_return')),
          invoice_no TEXT NOT NULL, invoice_date TEXT NOT NULL, due_date TEXT,
          company_id INTEGER NOT NULL REFERENCES companies(id), event_id INTEGER REFERENCES events(id),
          status TEXT NOT NULL CHECK(status IN ('posted','cancelled')),
          net_total TEXT NOT NULL, vat_total TEXT NOT NULL, grand_total TEXT NOT NULL,
          note TEXT NOT NULL DEFAULT '', created_by TEXT NOT NULL, created_at TEXT NOT NULL,
          cancelled_at TEXT, cancel_reason TEXT, UNIQUE(company_id, doc_type, invoice_no))""")
        for iv in old_inv:
            inv_company[iv["id"]] = iv["supplier_id"]
            conn.execute(
                "INSERT INTO invoices(id,doc_type,invoice_no,invoice_date,due_date,company_id,event_id,"
                "status,net_total,vat_total,grand_total,note,created_by,created_at,cancelled_at,cancel_reason)"
                " VALUES(?,?,?,?,NULL,?,NULL,?,?,?,?,?,?,?,?,?)",
                (iv["id"], iv["doc_type"], iv["invoice_no"], iv["invoice_date"], iv["supplier_id"],
                 iv["status"], iv["net_total"], iv["vat_total"], iv["grand_total"], iv["note"],
                 iv["created_by"], iv["created_at"], iv["cancelled_at"], iv["cancel_reason"]),
            )
            t._seal("invoices", iv["id"])
        conn.execute("DROP TABLE _inv_v1")

        # 7) production_orders -> event_id
        old_po = t.all("SELECT * FROM production_orders ORDER BY id")
        conn.execute("ALTER TABLE production_orders RENAME TO _po_v1")
        conn.execute("""CREATE TABLE production_orders(
          id INTEGER PRIMARY KEY AUTOINCREMENT, recipe_id INTEGER NOT NULL REFERENCES recipes(id),
          recipe_name TEXT NOT NULL, event_id INTEGER REFERENCES events(id),
          portions INTEGER NOT NULL, production_date TEXT NOT NULL,
          total_cost TEXT NOT NULL, unit_cost TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
          created_by TEXT NOT NULL, created_at TEXT NOT NULL)""")
        for po in old_po:
            conn.execute(
                "INSERT INTO production_orders(id,recipe_id,recipe_name,event_id,portions,production_date,"
                "total_cost,unit_cost,note,created_by,created_at) VALUES(?,?,?,NULL,?,?,?,?,?,?,?)",
                (po["id"], po["recipe_id"], po["recipe_name"], po["portions"], po["production_date"],
                 po["total_cost"], po["unit_cost"], po["note"], po["created_by"], po["created_at"]),
            )
            t._seal("production_orders", po["id"])
        conn.execute("DROP TABLE _po_v1")

        # 8) stock_movements -> etkinlik ve fatura takibi alanlarıyla yenile
        old_mv = t.all("SELECT * FROM stock_movements ORDER BY id")
        conn.execute("DROP INDEX IF EXISTS idx_mov_material")
        conn.execute("ALTER TABLE stock_movements RENAME TO _mv_v1")
        conn.execute("""CREATE TABLE stock_movements(
          id INTEGER PRIMARY KEY AUTOINCREMENT, material_id INTEGER NOT NULL REFERENCES materials(id),
          ts TEXT NOT NULL, movement_date TEXT NOT NULL,
          direction TEXT NOT NULL CHECK(direction IN ('in','out')), kind TEXT NOT NULL,
          tx_qty TEXT NOT NULL, tx_unit TEXT NOT NULL, qty_delta TEXT NOT NULL,
          unit_cost TEXT NOT NULL, total_cost TEXT NOT NULL, balance_after TEXT NOT NULL,
          invoice_id INTEGER REFERENCES invoices(id), event_id INTEGER REFERENCES events(id),
          company_id INTEGER REFERENCES companies(id), ref_type TEXT, ref_id INTEGER,
          username TEXT NOT NULL, note TEXT NOT NULL DEFAULT '')""")
        for mv in old_mv:
            delta = dec(mv["qty_delta"])
            ucost = dec(mv["unit_cost"])
            direction = "in" if delta >= 0 else "out"
            bunit = mat_base.get(mv["material_id"], "adet")
            inv_id = mv["ref_id"] if mv["ref_type"] == "invoice" and mv["ref_id"] in inv_company else None
            comp_id = inv_company.get(inv_id) if inv_id else None
            conn.execute(
                "INSERT INTO stock_movements(id,material_id,ts,movement_date,direction,kind,"
                "tx_qty,tx_unit,qty_delta,unit_cost,total_cost,balance_after,"
                "invoice_id,event_id,company_id,ref_type,ref_id,username,note)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,NULL,?,?,?,?,?)",
                (mv["id"], mv["material_id"], mv["ts"], mv["ts"][:10], direction, mv["kind"],
                 fmt(abs(delta), util.QTY_PLACES), bunit, mv["qty_delta"], mv["unit_cost"],
                 fmt(abs(delta) * ucost, util.MONEY_PLACES), mv["balance_after"],
                 inv_id, comp_id, mv["ref_type"], mv["ref_id"], mv["username"], mv["note"]),
            )
            t._seal("stock_movements", mv["id"])
        conn.execute("DROP TABLE _mv_v1")

        # İndeksler ve değiştirilemezlik trigger'ları (executescript kullanma: açık transaction'ı koru)
        for ddl in (
            "CREATE INDEX IF NOT EXISTS idx_materials_category ON materials(category_id)",
            "CREATE INDEX IF NOT EXISTS idx_materials_type ON materials(item_type)",
            "CREATE INDEX IF NOT EXISTS idx_events_date ON events(event_date, id)",
            "CREATE INDEX IF NOT EXISTS idx_events_company ON events(company_id)",
            "CREATE INDEX IF NOT EXISTS idx_event_items_event ON event_items(event_id)",
            "CREATE INDEX IF NOT EXISTS idx_invoices_company ON invoices(company_id, invoice_date)",
            "CREATE INDEX IF NOT EXISTS idx_invoices_event ON invoices(event_id) WHERE event_id IS NOT NULL",
            "CREATE INDEX IF NOT EXISTS idx_mov_material ON stock_movements(material_id, id)",
            "CREATE INDEX IF NOT EXISTS idx_mov_invoice ON stock_movements(invoice_id) WHERE invoice_id IS NOT NULL",
            "CREATE INDEX IF NOT EXISTS idx_mov_event ON stock_movements(event_id) WHERE event_id IS NOT NULL",
            "CREATE INDEX IF NOT EXISTS idx_mov_company ON stock_movements(company_id) WHERE company_id IS NOT NULL",
            "CREATE INDEX IF NOT EXISTS idx_mov_date ON stock_movements(movement_date, id)",
            "CREATE TRIGGER IF NOT EXISTS mov_no_update BEFORE UPDATE ON stock_movements BEGIN SELECT RAISE(ABORT, 'stok hareketi değiştirilemez'); END",
            "CREATE TRIGGER IF NOT EXISTS mov_no_delete BEFORE DELETE ON stock_movements BEGIN SELECT RAISE(ABORT, 'stok hareketi silinemez'); END",
        ):
            conn.execute(ddl)
        t.audit("SCHEMA_MIGRATE", "schema", f"v{SCHEMA_VERSION}", {"from": 1, "to": SCHEMA_VERSION})
        conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        conn.execute("COMMIT")
        return t.anchor
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.execute("PRAGMA foreign_keys=ON")


def _migrate_v2_to_v3(tenant: Tenant, conn: sqlite3.Connection) -> tuple[int, str] | None:
    """v2 -> v3 şema göçü: materials.item_type ('food' | 'consumable' | 'packaging') alanı eklenir."""
    from . import rbac
    seals = {(r["tbl"], r["row_id"]): r["fp"] for r in conn.execute("SELECT tbl,row_id,fp FROM integrity_seals")}
    for r in conn.execute("SELECT * FROM materials"):
        row = dict(r)
        fp = seals.get(("materials", row["id"]))
        if not fp or fp != integrity.fingerprint(tenant.key, "materials", row):
            raise IntegrityViolation(f"Göç öncesi bütünlük ihlali tespit edildi: materials#{row['id']}")

    t = Tx(tenant, conn, Actor(username="system-migration"))
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("ALTER TABLE materials ADD COLUMN item_type TEXT NOT NULL DEFAULT 'food' CHECK(item_type IN ('food','consumable','packaging'))")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_materials_type ON materials(item_type)")
        for r in t.all("SELECT id FROM materials"):
            t._seal("materials", r["id"])
        rbac.seed_permissions(t)
        t.audit("SCHEMA_MIGRATE", "schema", f"v{SCHEMA_VERSION}", {"from": 2, "to": SCHEMA_VERSION})
        conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        conn.execute("COMMIT")
        return t.anchor
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
