"""Üretim: reçetedeki oranlar kadar depodan düşer (opsiyonel etkinlik bağlantısıyla)."""
from __future__ import annotations

from decimal import Decimal

from .. import util
from ..util import Conflict, NotFound, ShortageError, ValidationError, dec, fmt, num, parse_date, text
from . import recipes, stock


def produce(tx, d: dict) -> dict:
    try:
        rid = int(d.get("recipe_id"))
    except (TypeError, ValueError):
        raise ValidationError("Reçete seçilmeli") from None
    recipe = tx.get("recipes", rid)
    if not recipe:
        raise NotFound("Reçete bulunamadı")
    if not recipe["active"]:
        raise Conflict("Reçete pasif")

    ev = None
    if d.get("event_id") not in (None, ""):
        try:
            eid = int(d["event_id"])
        except (TypeError, ValueError):
            raise ValidationError("Etkinlik kimliği geçersiz") from None
        ev = tx.get("events", eid)
        if not ev:
            raise NotFound("Etkinlik bulunamadı")
        if ev["status"] == "cancelled":
            raise Conflict("İptal edilmiş etkinlik için üretim yapılamaz")

    portions = recipes._portions(d.get("portions"))
    pdate = parse_date(d.get("production_date") or util.iso()[:10], "Üretim tarihi")
    factor = Decimal(portions) / Decimal(recipe["yield_portions"])

    # 1) ihtiyaç hesabı (aynı ürün tekrar ederse toplanır)
    needs: dict[int, Decimal] = {}
    for it in tx.all("SELECT * FROM recipe_items WHERE recipe_id=? ORDER BY id", (rid,)):
        tx.verify_row("recipe_items", it["id"])
        need = dec(it["base_qty"]) * factor * (1 + dec(it["waste_pct"]) / 100)
        needs[it["material_id"]] = needs.get(it["material_id"], util.ZERO) + util.q(need, util.QTY_PLACES)
    if not needs:
        raise ValidationError("Reçetenin malzemesi yok")

    # 2) toplu stok yeterlilik kontrolü: eksik kalemlerin tamamını raporla
    shortages = []
    for mid, need in needs.items():
        m = tx.get("materials", mid)
        if dec(m["stock_qty"]) < need:
            shortages.append({"material_id": mid, "name": m["name"], "unit": m["base_unit"],
                              "available": num(dec(m["stock_qty"])), "required": num(need),
                              "missing": num(need - dec(m["stock_qty"]))})
    if shortages:
        raise ShortageError("Yetersiz stok nedeniyle üretim yapılamadı", extra={"shortages": shortages})

    # 3) düş + maliyet
    pid = tx.insert("production_orders", {
        "recipe_id": rid, "recipe_name": recipe["name"],
        "event_id": ev["id"] if ev else None,
        "portions": portions, "production_date": pdate,
        "total_cost": "0", "unit_cost": "0",
        "note": text(d.get("note"), "Not", 0, 200, required=False),
        "created_by": tx.actor.username, "created_at": util.iso(),
    })
    total = util.ZERO
    mov_note = recipe["name"] + (f" ({ev['code']})" if ev else "")
    for mid, need in needs.items():
        r = stock.move(
            tx, mid, -need, "production",
            movement_date=pdate,
            event_id=ev["id"] if ev else None,
            company_id=ev["company_id"] if ev else None,
            ref_type="production", ref_id=pid, note=mov_note,
        )
        total += need * r["unit_cost"]
    tx.update("production_orders", pid, {"total_cost": fmt(total, util.MONEY_PLACES),
                                         "unit_cost": fmt(total / portions, util.MONEY_PLACES)})
    tx.audit("PRODUCTION_RUN", "production_orders", pid, {
        "recipe": recipe["name"], "portions": portions,
        "event_id": ev["id"] if ev else None,
        "total_cost": fmt(total, util.MONEY_PLACES),
    })
    return get_order(tx, pid)


def get_order(tx, pid: int) -> dict:
    o = tx.get("production_orders", pid)
    if not o:
        raise NotFound("Üretim kaydı bulunamadı")
    ev = tx.one("SELECT code, name FROM events WHERE id=?", (o["event_id"],)) if o.get("event_id") else None
    o["event_code"] = ev["code"] if ev else None
    o["event_name"] = ev["name"] if ev else None
    o["movements"] = [
        {**m, "qty_delta": num(dec(m["qty_delta"])), "unit_cost": num(dec(m["unit_cost"]))}
        for m in tx.all("SELECT s.*, m.name material_name, m.base_unit FROM stock_movements s "
                        "JOIN materials m ON m.id=s.material_id WHERE s.ref_type='production' AND s.ref_id=?", (pid,))]
    return o


def list_orders(tx, limit: int = 100, *, event_id: int | None = None) -> list[dict]:
    limit = max(1, min(int(limit), 500))
    sql = ("SELECT p.*, e.code event_code, e.name event_name FROM production_orders p "
           "LEFT JOIN events e ON e.id=p.event_id")
    params: list = []
    if event_id is not None:
        sql += " WHERE p.event_id=?"
        params.append(event_id)
    return tx.all(sql + " ORDER BY p.id DESC LIMIT ?", params + [limit])
