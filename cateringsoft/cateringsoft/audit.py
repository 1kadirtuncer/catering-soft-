"""Değiştirilemez (hash-zincirli) denetim logu.

Her kayıt:  hash = SHA-256( önceki_hash + "\\n" + kanonik_json(kayıt alanları) )

* UPDATE/DELETE SQLite trigger'ları ile engellenir.
* Trigger'lar düşürülüp kayıt değiştirilse bile zincir bozulur -> verify_chain yakalar.
* Zincirin son halkası (id, hash) ayrıca master veritabanında "çapa" olarak tutulur;
  böylece log'un kuyruğunu silmek de yakalanır.
"""
from __future__ import annotations

import hashlib
import json

GENESIS = "0" * 64


def compute_hash(prev_hash, ts, user_id, username, action, entity, entity_id, details, ip) -> str:
    canon = json.dumps(
        [ts, user_id, username, action, entity, entity_id, details, ip],
        ensure_ascii=False, separators=(",", ":"),
    )
    return hashlib.sha256((prev_hash + "\n" + canon).encode("utf-8")).hexdigest()


def verify_chain(conn, anchor: tuple[int, str] | None = None) -> dict:
    """Zinciri baştan sona doğrular. conn: tenant sqlite bağlantısı."""
    issues: list[dict] = []
    prev = GENESIS
    count = 0
    anchor_seen = not anchor or anchor[0] == 0
    for r in conn.execute("SELECT * FROM audit_log ORDER BY id"):
        count += 1
        if r["prev_hash"] != prev:
            issues.append({"id": r["id"], "problem": "Zincir kopuk: önceki kayıt silinmiş veya değiştirilmiş"})
        expected = compute_hash(r["prev_hash"], r["ts"], r["user_id"], r["username"], r["action"],
                                r["entity"], r["entity_id"], r["details"], r["ip"])
        if expected != r["hash"]:
            issues.append({"id": r["id"], "problem": "Kayıt içeriği değiştirilmiş (hash uyuşmuyor)"})
        prev = r["hash"]
        if anchor and r["id"] == anchor[0]:
            anchor_seen = True
            if r["hash"] != anchor[1]:
                issues.append({"id": r["id"], "problem": "Çapa (master) hash'i ile uyuşmuyor"})
    if not anchor_seen:
        issues.append({"id": anchor[0], "problem": "Log kuyruğu silinmiş (çapa kaydı bulunamadı)"})
    return {"ok": not issues, "entries": count, "issues": issues, "head": prev}
