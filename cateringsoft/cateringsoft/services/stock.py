"""Stok hareketleri (etkinlik ve fatura izlenebilirliğiyle): tek giriş noktası `move()` ve doğrudan hareket servisi."""
from __future__ import annotations

from decimal import Decimal

from .. import units, util
from ..util import Conflict, NotFound, ShortageError, ValidationError, dec, fmt, non_negative, num, parse_date, positive, text
from . import materials

MANUAL_KINDS = {
    "opening": ("in", "Açılış stoğu"),
    "manual_in": ("in", "Manuel stok girişi"),
    "manual_out": ("out", "Manuel stok çıkışı / sarf"),
    "waste": ("out", "Fire / zayi çıkışı"),
    "event_out": ("out", "Etkinlik ek sevkiyatı"),
    "event_return": ("in", "Etkinlik ürün iadesi"),
}


def move(tx, material_id: int, delta: Decimal, kind: str, *,
         unit_cost: Decimal | None = None, update_avg: bool = False,
         tx_qty: Decimal | None = None, tx_unit: str | None = None,
         movement_date: str | None = None,
         invoice_id: int | None = None, event_id: int | None = None, company_id: int | None = None,
         ref_type: str | None = None, ref_id: int | None = None, note: str = "") -> dict:
    """Stoğu artırır/azaltır. Negatif bakiyeye izin vermez. Satırın mührünü doğrular."""
    m = tx.get("materials", material_id)           # mühür doğrulanır
    stock_qty, avg = dec(m["stock_qty"]), dec(m["avg_cost"])
    new = stock_qty + delta
    if new < 0:
        raise ShortageError(
            f"'{m['name']}' için yetersiz stok: mevcut {num(stock_qty)} {m['base_unit']}, gereken {num(-delta)} {m['base_unit']}",
            extra={"shortages": [{"material_id": m["id"], "name": m["name"], "unit": m["base_unit"],
                                  "available": num(stock_qty), "required": num(-delta),
                                  "missing": num(-new)}]})
    vals = {"stock_qty": fmt(new, util.QTY_PLACES)}
    cost = unit_cost if (unit_cost is not None and not update_avg) else avg
    if update_avg and delta > 0 and unit_cost is not None:
        avg = (stock_qty * avg + delta * unit_cost) / new          # ağırlıklı ortalama maliyet
        vals["avg_cost"] = fmt(avg, util.COST_PLACES)
        vals["last_cost"] = fmt(unit_cost, util.COST_PLACES)
        cost = unit_cost
    tx.update("materials", material_id, vals)

    ts = util.iso()
    mdate = parse_date(movement_date, "Hareket tarihi") if movement_date else ts[:10]
    direction = "in" if delta >= 0 else "out"
    entered_qty = abs(delta) if tx_qty is None else abs(tx_qty)
    entered_unit = tx_unit or m["base_unit"]
    total_cost = abs(delta) * cost

    mov_id = tx.insert("stock_movements", {
        "material_id": material_id,
        "ts": ts,
        "movement_date": mdate,
        "direction": direction,
        "kind": kind,
        "tx_qty": fmt(entered_qty, util.QTY_PLACES),
        "tx_unit": entered_unit,
        "qty_delta": fmt(delta, util.QTY_PLACES),
        "unit_cost": fmt(cost, util.COST_PLACES),
        "total_cost": fmt(total_cost, util.MONEY_PLACES),
        "balance_after": fmt(new, util.QTY_PLACES),
        "invoice_id": invoice_id,
        "event_id": event_id,
        "company_id": company_id,
        "ref_type": ref_type,
        "ref_id": ref_id,
        "username": tx.actor.username,
        "note": note,
    })
    crit = dec(m["critical_stock"])
    is_crit = crit > 0 and new <= crit
    return {
        "movement_id": mov_id,
        "balance": new,
        "unit_cost": cost,
        "total_cost": total_cost,
        "is_critical": is_crit,
        "critical_stock": crit,
    }


def record_movements(tx, d: dict) -> dict:
    """Doğrudan (tekli veya çok satırlı) stok hareketi kaydı oluşturur (`POST /api/stock/movements`)."""
    kind = (d.get("kind") or "").strip().lower()
    if kind not in MANUAL_KINDS:
        raise ValidationError(f"Hareket türü şunlardan biri olmalı: {', '.join(MANUAL_KINDS)}")
    direction, kind_label = MANUAL_KINDS[kind]
    mdate = parse_date(d.get("movement_date") or util.iso()[:10], "Hareket tarihi")
    note = text(d.get("note") or kind_label, "Açıklama", 2, 200)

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
            raise Conflict("İptal edilmiş etkinliğe stok hareketi işlenemez")
    elif kind in ("event_out", "event_return"):
        raise ValidationError(f"'{kind_label}' hareketi için etkinlik (event_id) seçilmelidir")

    comp_id = ev["company_id"] if ev else None
    if d.get("company_id") not in (None, ""):
        try:
            cid = int(d["company_id"])
        except (TypeError, ValueError):
            raise ValidationError("Firma kimliği geçersiz") from None
        comp = tx.get("companies", cid)
        if not comp or not comp["active"]:
            raise NotFound("Firma bulunamadı veya pasif")
        comp_id = comp["id"]

    raw_lines = d.get("lines")
    if raw_lines is None:
        raw_lines = [d]
    if not isinstance(raw_lines, list) or not raw_lines:
        raise ValidationError("En az bir hareket satırı gerekli")
    if len(raw_lines) > 200:
        raise ValidationError("Tek seferde en çok 200 hareket satırı kaydedilebilir")

    # Etkinlik iadesi ise bu etkinlikteki net çıkışı aşmadığını doğrula
    net_dispatched: dict[int, Decimal] = {}
    if kind == "event_return" and ev:
        for r in tx.all(
            "SELECT material_id, qty_delta FROM stock_movements WHERE event_id=? AND kind IN ('event_out','event_return')",
            (ev["id"],),
        ):
            net_dispatched[r["material_id"]] = net_dispatched.get(r["material_id"], util.ZERO) - dec(r["qty_delta"])

    prepared = []
    outbound_needs: dict[int, Decimal] = {}
    return_totals: dict[int, Decimal] = {}
    for i, ln in enumerate(raw_lines, 1):
        try:
            m = materials.resolve(tx, ln)
            qty = positive(ln.get("qty"), "miktar")
            unit = units.normalize(ln.get("unit") or m["base_unit"])
            base_qty = units.to_base(tx, m, qty, unit)
            base_cost = None
            update_avg = False
            if direction == "in" and kind in ("manual_in", "opening"):
                if ln.get("unit_price") not in (None, ""):
                    uprice = non_negative(ln["unit_price"], "birim fiyat")
                    base_cost = (qty * uprice) / base_qty
                    update_avg = True
                elif ln.get("unit_cost") not in (None, ""):
                    base_cost = non_negative(ln["unit_cost"], "taban birim maliyeti")
                    update_avg = True
            line_note = text(ln.get("note"), "Satır notu", 0, 160, required=False) or note
        except util.AppError as e:
            raise type(e)(f"Satır {i}: {e}", extra=e.extra) from None

        if direction == "out":
            outbound_needs[m["id"]] = outbound_needs.get(m["id"], util.ZERO) + base_qty
        if kind == "event_return":
            return_totals[m["id"]] = return_totals.get(m["id"], util.ZERO) + base_qty
            allowed = net_dispatched.get(m["id"], util.ZERO)
            if return_totals[m["id"]] > allowed:
                raise ValidationError(
                    f"'{m['name']}' için iade miktarı ({num(return_totals[m['id']])} {m['base_unit']}) "
                    f"etkinlikteki net çıkış miktarını ({num(allowed)} {m['base_unit']}) aşamaz"
                )
        prepared.append((m, qty, unit, base_qty, base_cost, update_avg, line_note))

    if direction == "out":
        shortages = []
        for mid, need in outbound_needs.items():
            m = tx.get("materials", mid)
            avail = dec(m["stock_qty"])
            if avail < need:
                shortages.append({
                    "material_id": mid, "name": m["name"], "unit": m["base_unit"],
                    "available": num(avail), "required": num(need), "missing": num(need - avail),
                })
        if shortages:
            raise ShortageError("Yetersiz stok nedeniyle hareket kaydedilemedi", extra={"shortages": shortages})

    created_ids = []
    critical_alerts = []
    ev_cost_delta = util.ZERO
    for m, qty, unit, base_qty, base_cost, update_avg, line_note in prepared:
        delta = base_qty if direction == "in" else -base_qty
        res = move(
            tx, m["id"], delta, kind,
            unit_cost=base_cost, update_avg=update_avg,
            tx_qty=qty, tx_unit=unit, movement_date=mdate,
            event_id=ev["id"] if ev else None,
            company_id=comp_id,
            ref_type="event" if ev else "manual",
            ref_id=ev["id"] if ev else None,
            note=line_note,
        )
        created_ids.append(res["movement_id"])
        if ev and kind == "event_out":
            ev_cost_delta += res["total_cost"]
        elif ev and kind == "event_return":
            ev_cost_delta -= res["total_cost"]
        if res["is_critical"]:
            critical_alerts.append({
                "material_id": m["id"], "code": m["code"], "name": m["name"],
                "base_unit": m["base_unit"], "balance": num(res["balance"]),
                "critical_stock": num(res["critical_stock"]),
            })

    if ev and ev_cost_delta != 0:
        new_ev_total = max(util.ZERO, dec(ev["total_cost"]) + ev_cost_delta)
        tx.update("events", ev["id"], {"total_cost": fmt(new_ev_total, util.MONEY_PLACES)})

    tx.audit("STOCK_MOVEMENT_CREATE", "stock_movements", created_ids[0], {
        "kind": kind, "direction": direction, "lines": len(created_ids),
        "event_id": ev["id"] if ev else None, "company_id": comp_id,
    })
    items = [get_movement(tx, mid) for mid in created_ids]
    return {"items": items, "critical_alerts": critical_alerts}


def stock_report(tx, *, category_id: int | None = None, critical_only: bool = False,
                 item_type: str | None = None) -> dict:
    items = materials.list_materials(tx, category_id=category_id, critical_only=critical_only, item_type=item_type)
    total = sum((dec(i["stock_value"]) for i in items), util.ZERO)
    crit_items = [i for i in items if i["is_critical"]]
    sarf_items = [i for i in items if i.get("is_sarf_ambalaj")]
    sarf_crit = [i for i in sarf_items if i["is_critical"]]
    return {
        "items": items,
        "total_value": fmt(total, util.MONEY_PLACES),
        "critical_count": len(crit_items),
        "low_stock_count": len(crit_items),
        "out_of_stock_count": sum(1 for i in items if i["stock_status"] == "out_of_stock"),
        "critical_items": crit_items,
        "sarf_ambalaj_count": len(sarf_items),
        "sarf_ambalaj_critical_count": len(sarf_crit),
        "sarf_ambalaj_value": fmt(sum((dec(i["stock_value"]) for i in sarf_items), util.ZERO), util.MONEY_PLACES),
    }


_MOVEMENT_SELECT = (
    "SELECT s.*, m.name material_name, m.code material_code, m.item_type, m.base_unit, "
    "m.category category_name, m.category_id, m.critical_stock, "
    "co.name company_name, "
    "inv.invoice_no, inv.doc_type invoice_doc_type, "
    "ev.code event_code, ev.name event_name "
    "FROM stock_movements s "
    "JOIN materials m ON m.id=s.material_id "
    "LEFT JOIN companies co ON co.id=s.company_id "
    "LEFT JOIN invoices inv ON inv.id=s.invoice_id "
    "LEFT JOIN events ev ON ev.id=s.event_id "
)


def _format_movement(r: dict) -> dict:
    for k in ("tx_qty", "qty_delta", "unit_cost", "balance_after"):
        r[k] = num(dec(r[k]))
    itype = r.get("item_type") or "food"
    r["item_type_label"] = materials.ITEM_TYPES.get(itype, itype)
    r["is_sarf_ambalaj"] = itype in ("consumable", "packaging")
    return r


def get_movement(tx, mov_id: int) -> dict:
    tx.verify_row("stock_movements", mov_id)
    row = tx.one(_MOVEMENT_SELECT + "WHERE s.id=?", (mov_id,))
    if not row:
        raise NotFound("Stok hareketi bulunamadı")
    return _format_movement(row)


def _movement_where(material_id=None, *, category_id=None, company_id=None,
                    invoice_id=None, event_id=None, direction=None, kind=None,
                    date_from=None, date_to=None, search: str = "",
                    item_type: str | None = None) -> tuple[str, list]:
    where = "WHERE 1=1"
    params: list = []
    if material_id is not None:
        where += " AND s.material_id=?"
        params.append(material_id)
    if category_id is not None:
        where += " AND m.category_id=?"
        params.append(category_id)
    it_sql, it_params = materials._item_type_sql(item_type, "m.item_type")
    where += it_sql
    params += it_params
    if company_id is not None:
        where += " AND s.company_id=?"
        params.append(company_id)
    if invoice_id is not None:
        where += " AND s.invoice_id=?"
        params.append(invoice_id)
    if event_id is not None:
        where += " AND s.event_id=?"
        params.append(event_id)
    if direction:
        if direction not in ("in", "out"):
            raise ValidationError("Hareket yönü 'in' veya 'out' olmalı")
        where += " AND s.direction=?"
        params.append(direction)
    if kind:
        where += " AND s.kind=?"
        params.append(kind)
    if date_from:
        where += " AND s.movement_date>=?"
        params.append(parse_date(date_from, "Başlangıç tarihi"))
    if date_to:
        where += " AND s.movement_date<=?"
        params.append(parse_date(date_to, "Bitiş tarihi"))
    if search:
        where += " AND (m.name LIKE ? OR m.code LIKE ? OR s.note LIKE ? OR COALESCE(inv.invoice_no,'') LIKE ? OR COALESCE(ev.code,'') LIKE ? OR COALESCE(co.name,'') LIKE ?)"
        q = f"%{search[:50]}%"
        params += [q, q, q, q, q, q]
    return where, params


def list_movements(tx, material_id: int | None = None, limit: int = 100, *,
                   offset: int = 0, category_id: int | None = None, company_id: int | None = None,
                   invoice_id: int | None = None, event_id: int | None = None,
                   direction: str | None = None, kind: str | None = None,
                   date_from: str | None = None, date_to: str | None = None,
                   search: str = "", item_type: str | None = None) -> list[dict]:
    limit = max(1, min(int(limit), 500))
    offset = max(0, int(offset))
    where, params = _movement_where(
        material_id, category_id=category_id, company_id=company_id,
        invoice_id=invoice_id, event_id=event_id, direction=direction,
        kind=kind, date_from=date_from, date_to=date_to, search=search, item_type=item_type,
    )
    rows = tx.all(_MOVEMENT_SELECT + where + " ORDER BY s.id DESC LIMIT ? OFFSET ?", params + [limit, offset])
    return [_format_movement(r) for r in rows]


def query_movements(tx, material_id: int | None = None, limit: int = 100, *,
                    offset: int = 0, category_id: int | None = None, company_id: int | None = None,
                    invoice_id: int | None = None, event_id: int | None = None,
                    direction: str | None = None, kind: str | None = None,
                    date_from: str | None = None, date_to: str | None = None,
                    search: str = "", item_type: str | None = None) -> dict:
    where, params = _movement_where(
        material_id, category_id=category_id, company_id=company_id,
        invoice_id=invoice_id, event_id=event_id, direction=direction,
        kind=kind, date_from=date_from, date_to=date_to, search=search, item_type=item_type,
    )
    items = list_movements(
        tx, material_id, limit, offset=offset, category_id=category_id,
        company_id=company_id, invoice_id=invoice_id, event_id=event_id,
        direction=direction, kind=kind, date_from=date_from, date_to=date_to,
        search=search, item_type=item_type,
    )
    agg_rows = tx.all(
        "SELECT s.direction, s.total_cost FROM stock_movements s "
        "JOIN materials m ON m.id=s.material_id "
        "LEFT JOIN companies co ON co.id=s.company_id "
        "LEFT JOIN invoices inv ON inv.id=s.invoice_id "
        "LEFT JOIN events ev ON ev.id=s.event_id " + where,
        params,
    )
    in_cnt = sum(1 for r in agg_rows if r["direction"] == "in")
    out_cnt = len(agg_rows) - in_cnt
    in_cost = sum((dec(r["total_cost"]) for r in agg_rows if r["direction"] == "in"), util.ZERO)
    out_cost = sum((dec(r["total_cost"]) for r in agg_rows if r["direction"] == "out"), util.ZERO)
    return {
        "items": items,
        "total": len(agg_rows),
        "manual_kinds": {k: {"direction": v[0], "label": v[1]} for k, v in MANUAL_KINDS.items()},
        "summary": {
            "in_count": in_cnt,
            "out_count": out_cnt,
            "total_in_cost": fmt(in_cost, util.MONEY_PLACES),
            "total_out_cost": fmt(out_cost, util.MONEY_PLACES),
        },
    }


def adjust(tx, d: dict) -> dict:
    """Sayım düzeltmesi: stok miktarını verilen değere eşitler."""
    m = materials.resolve(tx, d)
    reason = text(d.get("reason"), "Gerekçe", 3, 200)
    target = util.non_negative(d.get("new_qty"), "Yeni miktar")
    unit = units.normalize(d.get("unit") or m["base_unit"])
    fac = units.factor(m, units.custom_units(tx, m["id"]), unit, units.standard_map(tx))
    base_target = target * fac if target > 0 else util.ZERO
    delta = base_target - dec(m["stock_qty"])
    if delta == 0:
        raise ValidationError("Sayım miktarı mevcut stokla aynı; düzeltme gerekmiyor")
    tx_qty = abs(delta) / fac
    move(tx, m["id"], delta, "adjustment", tx_qty=tx_qty, tx_unit=unit,
         ref_type="adjustment", note=reason)
    tx.audit("STOCK_ADJUST", "materials", m["id"], {"delta": str(delta), "reason": reason})
    return materials.get_material(tx, m["id"])
