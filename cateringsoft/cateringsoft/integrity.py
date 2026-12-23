"""Satır bütünlük mührü (HMAC-SHA256).

Uygulama bir satırı her yazdığında satırın parmak izini, şirkete özel gizli anahtarla
(HMAC) hesaplayıp `integrity_seals` tablosuna yazar. Biri veritabanı dosyasını
SQL ile (uygulamayı atlayarak) değiştirirse:
  * değiştirilen satır  -> parmak izi uyuşmaz
  * eklenen satır       -> mühürsüz satır
  * silinen satır       -> satırı olmayan mühür
Anahtar tenant veritabanında değil master veritabanında durur.
"""
from __future__ import annotations

import hashlib
import hmac
import json

from . import audit

SEALED_TABLES = (
    "users", "role_permissions", "categories", "units", "companies",
    "materials", "material_units", "events", "event_items",
    "invoices", "invoice_lines", "recipes", "recipe_items",
    "stock_movements", "production_orders",
)

# Sık değişen, güvenlik açısından önemsiz sütunlar mühre dahil değil
EXCLUDED = {"users": {"failed_attempts", "lock_count", "locked_until", "last_login"}}


def fingerprint(key_hex: str, table: str, row: dict) -> str:
    data = {k: row[k] for k in sorted(row) if k not in EXCLUDED.get(table, ())}
    canon = json.dumps([table, data], sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hmac.new(bytes.fromhex(key_hex), canon.encode("utf-8"), hashlib.sha256).hexdigest()


def verify_seals(conn, key_hex: str) -> list[dict]:
    issues: list[dict] = []
    seals = {(r["tbl"], r["row_id"]): r["fp"] for r in conn.execute("SELECT tbl,row_id,fp FROM integrity_seals")}
    seen: set[tuple[str, int]] = set()
    for table in SEALED_TABLES:
        for r in conn.execute(f"SELECT * FROM {table}"):
            row = dict(r)
            k = (table, row["id"])
            seen.add(k)
            fp = seals.get(k)
            if fp is None:
                issues.append({"table": table, "id": row["id"], "problem": "Uygulama dışından eklenmiş satır (mühürsüz)"})
            elif not hmac.compare_digest(fp, fingerprint(key_hex, table, row)):
                issues.append({"table": table, "id": row["id"], "problem": "Satır uygulama dışından değiştirilmiş"})
    for k in seals:
        if k not in seen:
            issues.append({"table": k[0], "id": k[1], "problem": "Satır silinmiş (mühür artakalmış)"})
    return issues


def full_check(tenant, anchor: tuple[int, str] | None) -> dict:
    conn = tenant.connect()
    try:
        chain = audit.verify_chain(conn, anchor)
        seal_issues = verify_seals(conn, tenant.key)
    finally:
        conn.close()
    return {
        "ok": chain["ok"] and not seal_issues,
        "audit": chain,
        "data_issues": seal_issues,
    }
