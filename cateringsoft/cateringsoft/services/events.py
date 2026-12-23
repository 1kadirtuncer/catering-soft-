"""Etkinlik (organizasyon) yönetimi ve etkinlik bazlı stok hareketleri (çıkış, iade, iptal)."""
from __future__ import annotations

import re
from decimal import Decimal

from .. import units, util
from ..util import Conflict, NotFound, ShortageError, ValidationError, dec, fmt, num, parse_date, positive, text
from . import invoices, materials, production, recipes, stock

CODE_RE = re.compile(r"^[A-Za-z0-9._-]{1,32}$")
EVENT_TYPES = {
    "kurumsal": "Kurumsal Etkinlik",
    "dugun": "Düğün / Nişan",
    "kokteyl": "Kokteyl / Lansman",
    "seminer": "Seminer / Kongre",
    "davet": "Özel Davet",
    "diger": "Diğer",
}


def _next_event_code(tx) -> str:
    n = tx.one("SELECT COALESCE(MAX(id), 0) + 1 n FROM events")["n"]
    while tx.one("SELECT 1 FROM events WHERE code=?", (f"ETK-{n:04d}",)):
        n += 1
    return f"ETK-{n:04d}"


def _guest_count(v) -> int:
    try:
        n = int(1 if v in (None, "") else v)
    except (TypeError, ValueError):
        raise ValidationError("Kişi sayısı tam sayı olmalı") from None
    if not 1 <= n <= 100000:
        raise ValidationError("Kişi sayısı 1-100000 arası olmalı")
    return n


def _resolve_event_company(tx, d: dict) -> int | None:
    if d.get("company_id") in (None, ""):
        return None
    try:
        cid = int(d["company_id"])
    except (TypeError, ValueError):
        raise ValidationError("Firma kimliği geçersiz") from None
    comp = tx.get("companies", cid)
    if not comp or not comp["active"]:
        raise NotFound("Firma bulunamadı veya pasif")
    if comp["company_type"] not in ("customer", "both"):
        raise ValidationError(f"'{comp['name']}' müşteri türünde bir firma değil")
    return comp["id"]


def _prepare_single_item(tx, it: dict) -> dict:
    is_recipe = it.get("item_kind") == "recipe" or (
        it.get("recipe_id") not in (None, "")
        and it.get("material_id") in (None, "")
        and it.get("product_id") in (None, "")
        and not it.get("barcode")
    )
    note = text(it.get("note"), "Not", 0, 120, required=False)
    if is_recipe:
        try:
            rid = int(it.get("recipe_id"))
        except (TypeError, ValueError):
            raise ValidationError("recipe_id geçersiz") from None
        rec = tx.get("recipes", rid)
        if not rec or not rec["active"]:
            raise NotFound("Reçete bulunamadı veya pasif")
        portions = recipes._portions(it.get("qty") if it.get("qty") not in (None, "") else it.get("portions"))
        c = recipes.cost_of(tx, rec)
        unit_cost = dec(c["cost_per_portion"])
        line_cost = unit_cost * Decimal(portions)
        return {
            "item_kind": "recipe", "material_id": None, "recipe_id": rid,
            "qty": fmt(Decimal(portions), util.QTY_PLACES), "unit": "porsiyon",
            "base_qty": fmt(Decimal(portions), util.QTY_PLACES),
            "unit_cost": fmt(unit_cost, util.COST_PLACES),
            "line_cost": fmt(line_cost, util.MONEY_PLACES), "note": note,
        }
    m = materials.resolve(tx, it)
    qty = positive(it.get("qty"), "miktar")
    unit = units.normalize(it.get("unit") or m["base_unit"])
    base_qty = units.to_base(tx, m, qty, unit)
    ucost = dec(m["avg_cost"])
    return {
        "item_kind": "product", "material_id": m["id"], "recipe_id": None,
        "qty": fmt(qty, util.QTY_PLACES), "unit": unit,
        "base_qty": fmt(base_qty, util.QTY_PLACES),
        "unit_cost": fmt(ucost, util.COST_PLACES),
        "line_cost": fmt(base_qty * ucost, util.MONEY_PLACES), "note": note,
    }


def _prepare_event_items(tx, raw_items) -> list[dict]:
    if raw_items is None:
        return []
    if not isinstance(raw_items, list):
        raise ValidationError("Etkinlik kalemleri liste olmalı")
    if len(raw_items) > 200:
        raise ValidationError("Bir etkinlikte en çok 200 kalem olabilir")
    out = []
    for i, it in enumerate(raw_items, 1):
        try:
            out.append(_prepare_single_item(tx, it))
        except util.AppError as e:
            raise type(e)(f"Kalem {i}: {e}", extra=e.extra) from None
    return out


def _recalc_planned_total(tx, eid: int) -> None:
    rows = tx.all("SELECT line_cost FROM event_items WHERE event_id=?", (eid,))
    est = sum((dec(r["line_cost"]) for r in rows), util.ZERO)
    tx.update("events", eid, {"total_cost": fmt(est, util.MONEY_PLACES)})


def create_event(tx, d: dict) -> dict:
    name = text(d.get("name"), "Etkinlik adı", 2, 120)
    raw_code = text(d.get("code"), "Etkinlik kodu", 1, 32, required=False)
    code = raw_code or _next_event_code(tx)
    if not CODE_RE.match(code):
        raise ValidationError("Etkinlik kodu: harf/rakam/. _ - içermeli")
    if tx.one("SELECT 1 FROM events WHERE code=?", (code,)):
        raise Conflict("Bu etkinlik kodu zaten kullanılıyor")
    etype = (d.get("event_type") or "kurumsal").strip().lower()
    if etype not in EVENT_TYPES:
        raise ValidationError(f"Etkinlik türü şunlardan biri olmalı: {', '.join(EVENT_TYPES)}")
    comp_id = _resolve_event_company(tx, d)
    edate = parse_date(d.get("event_date") or util.iso()[:10], "Etkinlik tarihi")
    guests = _guest_count(d.get("guest_count", 1))
    loc = text(d.get("location"), "Mekan", 0, 160, required=False)
    note = text(d.get("note"), "Not", 0, 300, required=False)
    items = _prepare_event_items(tx, d.get("items"))

    est_total = sum((dec(x["line_cost"]) for x in items), util.ZERO)
    eid = tx.insert("events", {
        "code": code, "name": name, "event_type": etype, "company_id": comp_id,
        "event_date": edate, "guest_count": guests, "location": loc,
        "status": "planned", "total_cost": fmt(est_total, util.MONEY_PLACES),
        "note": note, "created_by": tx.actor.username, "created_at": util.iso(),
    })
    for it in items:
        tx.insert("event_items", {"event_id": eid, **it})
    tx.audit("EVENT_CREATE", "events", eid, {
        "code": code, "name": name, "company_id": comp_id, "event_date": edate, "items": len(items),
    })
    if d.get("dispatch"):
        return dispatch_event(tx, eid, movement_date=edate)
    return get_event(tx, eid)


def update_event(tx, eid: int, d: dict) -> dict:
    ev = tx.get("events", eid)
    if not ev:
        raise NotFound("Etkinlik bulunamadı")
    if ev["status"] != "planned":
        raise Conflict("Yalnızca planlanan (henüz stok düşülmemiş) etkinlikler düzenlenebilir")
    vals = {}
    if "name" in d:
        vals["name"] = text(d["name"], "Etkinlik adı", 2, 120)
    if "event_type" in d:
        et = (d["event_type"] or "").strip().lower()
        if et not in EVENT_TYPES:
            raise ValidationError(f"Etkinlik türü şunlardan biri olmalı: {', '.join(EVENT_TYPES)}")
        vals["event_type"] = et
    if "company_id" in d:
        vals["company_id"] = _resolve_event_company(tx, d)
    if "event_date" in d:
        vals["event_date"] = parse_date(d["event_date"], "Etkinlik tarihi")
    if "guest_count" in d:
        vals["guest_count"] = _guest_count(d["guest_count"])
    if "location" in d:
        vals["location"] = text(d["location"], "Mekan", 0, 160, required=False)
    if "note" in d:
        vals["note"] = text(d["note"], "Not", 0, 300, required=False)
    new_items = _prepare_event_items(tx, d["items"]) if "items" in d else None
    if new_items is not None:
        for old in tx.all("SELECT id FROM event_items WHERE event_id=?", (eid,)):
            tx.delete("event_items", old["id"])
        for it in new_items:
            tx.insert("event_items", {"event_id": eid, **it})
        vals["total_cost"] = fmt(sum((dec(x["line_cost"]) for x in new_items), util.ZERO), util.MONEY_PLACES)
    if vals:
        tx.update("events", eid, vals)
    tx.audit("EVENT_UPDATE", "events", eid, {**vals, **({"items": len(new_items)} if new_items is not None else {})})
    return get_event(tx, eid)


def add_event_item(tx, eid: int, d: dict) -> dict:
    ev = tx.get("events", eid)
    if not ev:
        raise NotFound("Etkinlik bulunamadı")
    if ev["status"] != "planned":
        raise Conflict("Yalnızca planlanan etkinliklere plan kalemi eklenebilir")
    item = _prepare_single_item(tx, d)
    iid = tx.insert("event_items", {"event_id": eid, **item})
    _recalc_planned_total(tx, eid)
    tx.audit("EVENT_ITEM_ADD", "events", eid, {"item_id": iid, "kind": item["item_kind"]})
    return get_event(tx, eid)


def remove_event_item(tx, eid: int, item_id: int) -> dict:
    ev = tx.get("events", eid)
    if not ev:
        raise NotFound("Etkinlik bulunamadı")
    if ev["status"] != "planned":
        raise Conflict("Yalnızca planlanan etkinliklerden plan kalemi silinebilir")
    row = tx.get("event_items", item_id)
    if not row or row["event_id"] != eid:
        raise NotFound("Etkinlik kalemi bulunamadı")
    tx.delete("event_items", item_id)
    _recalc_planned_total(tx, eid)
    tx.audit("EVENT_ITEM_DELETE", "events", eid, {"item_id": item_id})
    return get_event(tx, eid)


def _aggregate_needs(tx, eid: int) -> list[dict]:
    """Etkinlik kalemlerindeki (ürün + reçete) toplam taban birim ürün ihtiyaçlarını hesaplar."""
    needs: dict[int, dict] = {}
    rows = tx.all("SELECT * FROM event_items WHERE event_id=? ORDER BY id", (eid,))
    for it in rows:
        tx.verify_row("event_items", it["id"])
        if it["item_kind"] == "product":
            mid = it["material_id"]
            bqty = dec(it["base_qty"])
            entry = needs.setdefault(mid, {"base_qty": util.ZERO, "direct_tx": []})
            entry["base_qty"] += bqty
            entry["direct_tx"].append((dec(it["qty"]), it["unit"]))
        else:
            rec = tx.get("recipes", it["recipe_id"])
            if not rec:
                raise NotFound("Reçete bulunamadı")
            factor = dec(it["qty"]) / Decimal(rec["yield_portions"])
            for ri in tx.all("SELECT * FROM recipe_items WHERE recipe_id=? ORDER BY id", (rec["id"],)):
                tx.verify_row("recipe_items", ri["id"])
                need = util.q(dec(ri["base_qty"]) * factor * (1 + dec(ri["waste_pct"]) / 100), util.QTY_PLACES)
                entry = needs.setdefault(ri["material_id"], {"base_qty": util.ZERO, "direct_tx": []})
                entry["base_qty"] += need

    out = []
    for mid, info in needs.items():
        m = tx.get("materials", mid)
        req = info["base_qty"]
        avail = dec(m["stock_qty"])
        crit = dec(m["critical_stock"])
        ucost = dec(m["avg_cost"])
        after = avail - req
        single_direct = len(info["direct_tx"]) == 1 and info["direct_tx"][0][0] > 0
        if single_direct:
            cand_qty, cand_unit = info["direct_tx"][0]
            exact_match = req == units.to_base(tx, m, cand_qty, cand_unit)
            tx_qty, tx_unit = (cand_qty, cand_unit) if exact_match else (req, m["base_unit"])
        else:
            tx_qty, tx_unit = req, m["base_unit"]
        out.append({
            "material_id": mid,
            "code": m["code"],
            "name": m["name"],
            "base_unit": m["base_unit"],
            "required": req,
            "available": avail,
            "critical_stock": crit,
            "shortage": max(util.ZERO, req - avail),
            "will_be_critical": crit > 0 and max(util.ZERO, after) <= crit,
            "estimated_cost": req * ucost,
            "tx_qty": tx_qty,
            "tx_unit": tx_unit,
        })
    return out


def dispatch_event(tx, eid: int, *, movement_date: str | None = None, note: str = "") -> dict:
    """Planlanan etkinliğin ürün ihtiyaçlarını depodan atomik olarak düşer."""
    ev = tx.get("events", eid)
    if not ev:
        raise NotFound("Etkinlik bulunamadı")
    if ev["status"] != "planned":
        raise Conflict("Bu etkinlik zaten sevk edilmiş veya iptal edilmiş")
    reqs = _aggregate_needs(tx, eid)
    if not reqs:
        raise ValidationError("Etkinlikte stoktan düşülecek ürün veya reçete kalemi yok")

    shortages = [
        {"material_id": r["material_id"], "name": r["name"], "unit": r["base_unit"],
         "available": num(r["available"]), "required": num(r["required"]), "missing": num(r["shortage"])}
        for r in reqs if r["shortage"] > 0
    ]
    if shortages:
        raise ShortageError("Etkinlik için yetersiz stok", extra={"shortages": shortages})

    mdate = parse_date(movement_date, "Sevk tarihi") if movement_date else ev["event_date"]
    extra_note = text(note, "Not", 0, 160, required=False)
    mov_note = f"{ev['code']} · {ev['name']}" + (f" ({extra_note})" if extra_note else "")
    total_cost = util.ZERO
    for r in reqs:
        mv = stock.move(
            tx, r["material_id"], -r["required"], "event_out",
            tx_qty=r["tx_qty"], tx_unit=r["tx_unit"], movement_date=mdate,
            event_id=eid, company_id=ev["company_id"],
            ref_type="event", ref_id=eid, note=mov_note,
        )
        total_cost += mv["total_cost"]

    for it in tx.all("SELECT * FROM event_items WHERE event_id=? ORDER BY id", (eid,)):
        if it["item_kind"] == "product":
            m = tx.get("materials", it["material_id"])
            uc = dec(m["avg_cost"])
            tx.update("event_items", it["id"], {
                "unit_cost": fmt(uc, util.COST_PLACES),
                "line_cost": fmt(dec(it["base_qty"]) * uc, util.MONEY_PLACES),
            })
        else:
            rec = tx.get("recipes", it["recipe_id"])
            c = recipes.cost_of(tx, rec)
            uc = dec(c["cost_per_portion"])
            tx.update("event_items", it["id"], {
                "unit_cost": fmt(uc, util.COST_PLACES),
                "line_cost": fmt(dec(it["qty"]) * uc, util.MONEY_PLACES),
            })

    tx.update("events", eid, {
        "status": "completed",
        "completed_at": util.iso(),
        "total_cost": fmt(total_cost, util.MONEY_PLACES),
    })
    tx.audit("EVENT_DISPATCH", "events", eid, {
        "code": ev["code"], "items": len(reqs), "total_cost": fmt(total_cost, util.MONEY_PLACES),
    })
    return get_event(tx, eid)


def _net_dispatched_by_material(tx, eid: int) -> dict[int, Decimal]:
    rows = tx.all(
        "SELECT material_id, qty_delta FROM stock_movements WHERE event_id=? AND kind IN ('event_out','event_return')",
        (eid,),
    )
    net: dict[int, Decimal] = {}
    for r in rows:
        net[r["material_id"]] = net.get(r["material_id"], util.ZERO) - dec(r["qty_delta"])
    return net


def return_from_event(tx, eid: int, d: dict) -> dict:
    """Etkinlikten artan sağlam ürünleri depoya geri alır."""
    ev = tx.get("events", eid)
    if not ev:
        raise NotFound("Etkinlik bulunamadı")
    if ev["status"] != "completed":
        raise Conflict("Yalnızca sevkiyatı tamamlanmış etkinliklerden ürün iadesi alınabilir")
    lines = d.get("lines")
    if not isinstance(lines, list) or not lines:
        raise ValidationError("İade edilecek en az bir ürün satırı gerekli")
    rdate = parse_date(d.get("movement_date") or util.iso()[:10], "İade tarihi")
    reason = text(d.get("note") or "Etkinlik artan ürün iadesi", "Not", 2, 160)
    net_out = _net_dispatched_by_material(tx, eid)

    prepared = []
    returning_totals: dict[int, Decimal] = {}
    for i, ln in enumerate(lines, 1):
        m = materials.resolve(tx, ln)
        qty = positive(ln.get("qty"), f"Satır {i} iade miktarı")
        unit = units.normalize(ln.get("unit") or m["base_unit"])
        base_qty = units.to_base(tx, m, qty, unit)
        returning_totals[m["id"]] = returning_totals.get(m["id"], util.ZERO) + base_qty
        dispatched = net_out.get(m["id"], util.ZERO)
        if returning_totals[m["id"]] > dispatched:
            raise ValidationError(
                f"'{m['name']}' için iade miktarı ({num(returning_totals[m['id']])} {m['base_unit']}) "
                f"etkinlikte kullanılan net miktarı ({num(dispatched)} {m['base_unit']}) aşamaz"
            )
        prepared.append((m, qty, unit, base_qty))

    refund_cost = util.ZERO
    for m, qty, unit, base_qty in prepared:
        mv = stock.move(
            tx, m["id"], base_qty, "event_return",
            tx_qty=qty, tx_unit=unit, movement_date=rdate,
            event_id=eid, company_id=ev["company_id"],
            ref_type="event", ref_id=eid, note=f"{ev['code']} iade: {reason}",
        )
        refund_cost += mv["total_cost"]

    new_total = max(util.ZERO, dec(ev["total_cost"]) - refund_cost)
    tx.update("events", eid, {"total_cost": fmt(new_total, util.MONEY_PLACES)})
    tx.audit("EVENT_RETURN", "events", eid, {
        "code": ev["code"], "lines": len(prepared), "refund_cost": fmt(refund_cost, util.MONEY_PLACES),
    })
    return get_event(tx, eid)


def cancel_event(tx, eid: int, reason: str) -> dict:
    ev = tx.get("events", eid)
    if not ev:
        raise NotFound("Etkinlik bulunamadı")
    if ev["status"] == "cancelled":
        raise Conflict("Etkinlik zaten iptal edilmiş")
    reason = text(reason, "İptal gerekçesi", 3, 200)
    if ev["status"] == "completed":
        net_out = _net_dispatched_by_material(tx, eid)
        for mid, out_qty in net_out.items():
            if out_qty > 0:
                stock.move(
                    tx, mid, out_qty, "event_cancel",
                    event_id=eid, company_id=ev["company_id"],
                    ref_type="event", ref_id=eid, note=f"{ev['code']} iptal: {reason}",
                )
    tx.update("events", eid, {
        "status": "cancelled", "cancelled_at": util.iso(), "cancel_reason": reason,
        "total_cost": fmt(util.ZERO, util.MONEY_PLACES),
    })
    tx.audit("EVENT_CANCEL", "events", eid, {"code": ev["code"], "reason": reason})
    return get_event(tx, eid)


def _dispatched_summary(tx, eid: int) -> list[dict]:
    rows = tx.all(
        "SELECT s.material_id, s.kind, s.qty_delta, s.total_cost, m.code, m.name, m.base_unit "
        "FROM stock_movements s JOIN materials m ON m.id=s.material_id "
        "WHERE s.event_id=? AND s.kind IN ('event_out','event_return') ORDER BY m.name",
        (eid,),
    )
    by_mat: dict[int, dict] = {}
    for r in rows:
        b = by_mat.setdefault(r["material_id"], {
            "material_id": r["material_id"], "code": r["code"], "name": r["name"], "base_unit": r["base_unit"],
            "dispatched": util.ZERO, "returned": util.ZERO, "net_cost": util.ZERO,
        })
        delta = dec(r["qty_delta"])
        cost = dec(r["total_cost"])
        if r["kind"] == "event_out":
            b["dispatched"] += abs(delta)
            b["net_cost"] += cost
        elif r["kind"] == "event_return":
            b["returned"] += abs(delta)
            b["net_cost"] -= cost
    out = []
    for b in by_mat.values():
        net_used = max(util.ZERO, b["dispatched"] - b["returned"])
        out.append({
            "material_id": b["material_id"], "code": b["code"], "name": b["name"], "base_unit": b["base_unit"],
            "dispatched_qty": num(b["dispatched"]),
            "returned_qty": num(b["returned"]),
            "net_used_qty": num(net_used),
            "net_cost": fmt(max(util.ZERO, b["net_cost"]), util.MONEY_PLACES),
        })
    return out


def get_event(tx, eid: int) -> dict:
    ev = tx.get("events", eid)
    if not ev:
        raise NotFound("Etkinlik bulunamadı")
    comp = tx.one("SELECT name FROM companies WHERE id=?", (ev["company_id"],)) if ev.get("company_id") else None
    ev["company_name"] = comp["name"] if comp else None
    ev["event_type_label"] = EVENT_TYPES.get(ev["event_type"], ev["event_type"])

    items = tx.all(
        "SELECT ei.*, m.name material_name, m.code material_code, m.base_unit, r.name recipe_name "
        "FROM event_items ei "
        "LEFT JOIN materials m ON m.id=ei.material_id "
        "LEFT JOIN recipes r ON r.id=ei.recipe_id "
        "WHERE ei.event_id=? ORDER BY ei.id",
        (eid,),
    )
    for it in items:
        it["item_name"] = it["recipe_name"] if it["item_kind"] == "recipe" else it["material_name"]
        for k in ("qty", "base_qty", "unit_cost"):
            it[k] = num(dec(it[k]))
    ev["items"] = items

    reqs = _aggregate_needs(tx, eid) if items else []
    ev["requirements"] = [
        {
            "material_id": r["material_id"], "code": r["code"], "name": r["name"], "base_unit": r["base_unit"],
            "required": num(r["required"]), "available": num(r["available"]),
            "critical_stock": num(r["critical_stock"]), "shortage": num(r["shortage"]),
            "will_be_critical": r["will_be_critical"],
            "estimated_cost": fmt(r["estimated_cost"], util.MONEY_PLACES),
        }
        for r in reqs
    ]
    ev["dispatched_summary"] = _dispatched_summary(tx, eid)
    ev["movements"] = stock.list_movements(tx, event_id=eid, limit=300)
    ev["invoices"] = invoices.list_invoices(tx, event_id=eid, limit=100)
    ev["production_orders"] = production.list_orders(tx, event_id=eid, limit=100)
    ev["critical_alerts"] = [
        {"material_id": r["material_id"], "name": r["name"], "base_unit": r["base_unit"],
         "critical_stock": num(r["critical_stock"])}
        for r in reqs if r["will_be_critical"]
    ]
    return ev


def list_events(tx, limit: int = 100, *, status: str | None = None, event_type: str | None = None,
                company_id: int | None = None, date_from: str | None = None,
                date_to: str | None = None, search: str = "") -> list[dict]:
    limit = max(1, min(int(limit), 500))
    sql = (
        "SELECT e.*, c.name company_name, "
        "(SELECT COUNT(*) FROM event_items ei WHERE ei.event_id=e.id) item_count, "
        "(SELECT COUNT(*) FROM stock_movements sm WHERE sm.event_id=e.id) movement_count, "
        "(SELECT COUNT(*) FROM invoices iv WHERE iv.event_id=e.id AND iv.status='posted') invoice_count "
        "FROM events e LEFT JOIN companies c ON c.id=e.company_id WHERE 1=1"
    )
    params: list = []
    if status:
        sql += " AND e.status=?"
        params.append(status)
    if event_type:
        sql += " AND e.event_type=?"
        params.append(event_type)
    if company_id is not None:
        sql += " AND e.company_id=?"
        params.append(company_id)
    if date_from:
        sql += " AND e.event_date>=?"
        params.append(parse_date(date_from, "Başlangıç tarihi"))
    if date_to:
        sql += " AND e.event_date<=?"
        params.append(parse_date(date_to, "Bitiş tarihi"))
    if search:
        sql += " AND (e.code LIKE ? OR e.name LIKE ? OR e.location LIKE ? OR COALESCE(c.name,'') LIKE ?)"
        q = f"%{search[:50]}%"
        params += [q, q, q, q]
    rows = tx.all(sql + " ORDER BY e.event_date DESC, e.id DESC LIMIT ?", params + [limit])
    for r in rows:
        r["event_type_label"] = EVENT_TYPES.get(r["event_type"], r["event_type"])
    return rows


def summarize_events(tx) -> dict:
    rows = tx.all("SELECT status, total_cost FROM events")
    total_cost = sum((dec(r["total_cost"]) for r in rows if r["status"] == "completed"), util.ZERO)
    return {
        "total": len(rows),
        "planned_count": sum(1 for r in rows if r["status"] == "planned"),
        "completed_count": sum(1 for r in rows if r["status"] == "completed"),
        "cancelled_count": sum(1 for r in rows if r["status"] == "cancelled"),
        "completed_total_cost": fmt(total_cost, util.MONEY_PLACES),
    }
