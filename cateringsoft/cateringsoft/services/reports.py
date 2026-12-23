"""Firma bazlı aylık tüketim raporları (etkinlik, satış/çıkış faturası, üretim ve sarf/ambalaj kırılımlarıyla)."""
from __future__ import annotations

import csv
import io
import re
from decimal import Decimal

from .. import util
from ..util import NotFound, ValidationError, dec, fmt, num
from . import materials

MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
YEAR_RE = re.compile(r"^\d{4}$")

# Tüketim çıkış türleri ve tüketimi mahsup eden iade/iptal giriş türleri
OUT_KINDS = ("event_out", "production", "sale", "manual_out", "waste")
RETURN_KINDS = ("event_return", "event_cancel", "sale_cancel")
ALL_CONSUMPTION_KINDS = OUT_KINDS + RETURN_KINDS

UNASSIGNED_NAME = "Firma Atanmamış (İç Tüketim)"
UNASSIGNED_CODE = "IC-TUKETIM"


def _validate_period_filters(month: str | None, year: str | None) -> tuple[str | None, str | None]:
    m = (month or "").strip() or None
    y = (year or "").strip() or None
    if m and not MONTH_RE.match(m):
        raise ValidationError("Ay filtresi YYYY-AA (örn. 2026-12) biçiminde olmalı")
    if y and not YEAR_RE.match(y):
        raise ValidationError("Yıl filtresi YYYY (örn. 2026) biçiminde olmalı")
    return m, y


def monthly_company_consumption(
    tx,
    *,
    month: str | None = None,
    year: str | None = None,
    company_id: int | None = None,
    unassigned_only: bool = False,
    include_unassigned: bool = True,
    item_type: str | None = None,
    category_id: int | None = None,
) -> dict:
    month, year = _validate_period_filters(month, year)
    if company_id is not None:
        comp = tx.get("companies", company_id)
        if not comp:
            raise NotFound("Firma bulunamadı")
    if category_id is not None:
        cat = tx.get("categories", category_id)
        if not cat:
            raise NotFound("Kategori bulunamadı")

    # Mevcut tüm tüketim aylarını listele (arayüz seçicisi için)
    kind_marks = ",".join("?" * len(ALL_CONSUMPTION_KINDS))
    avail_rows = tx.all(
        f"SELECT DISTINCT SUBSTR(movement_date, 1, 7) ym FROM stock_movements "
        f"WHERE kind IN ({kind_marks}) ORDER BY ym DESC",
        ALL_CONSUMPTION_KINDS,
    )
    available_months = [r["ym"] for r in avail_rows if r["ym"]]

    where = f"WHERE s.kind IN ({kind_marks})"
    params: list = list(ALL_CONSUMPTION_KINDS)

    if month:
        where += " AND SUBSTR(s.movement_date, 1, 7)=?"
        params.append(month)
    elif year:
        where += " AND SUBSTR(s.movement_date, 1, 4)=?"
        params.append(year)

    if unassigned_only:
        where += " AND COALESCE(s.company_id, ev.company_id, inv.company_id) IS NULL"
    elif company_id is not None:
        where += " AND COALESCE(s.company_id, ev.company_id, inv.company_id)=?"
        params.append(company_id)
    elif not include_unassigned:
        where += " AND COALESCE(s.company_id, ev.company_id, inv.company_id) IS NOT NULL"

    if category_id is not None:
        where += " AND m.category_id=?"
        params.append(category_id)

    it_sql, it_params = materials._item_type_sql(item_type, "m.item_type")
    where += it_sql
    params += it_params

    mov_rows = tx.all(
        "SELECT s.id, s.material_id, s.movement_date, s.direction, s.kind, "
        "s.qty_delta, s.total_cost, s.event_id, s.invoice_id, "
        "COALESCE(s.company_id, ev.company_id, inv.company_id) eff_company_id, "
        "co.code company_code, co.name company_name, co.company_type, "
        "m.code material_code, m.name material_name, m.item_type, m.base_unit, "
        "COALESCE(cat.name, NULLIF(m.category, ''), 'Kategorisiz') category_name "
        "FROM stock_movements s "
        "JOIN materials m ON m.id=s.material_id "
        "LEFT JOIN categories cat ON cat.id=m.category_id "
        "LEFT JOIN events ev ON ev.id=s.event_id "
        "LEFT JOIN invoices inv ON inv.id=s.invoice_id "
        "LEFT JOIN companies co ON co.id=COALESCE(s.company_id, ev.company_id, inv.company_id) "
        + where + " ORDER BY s.movement_date DESC, s.id DESC",
        params,
    )

    # Etkinlik ve misafir sayılarını (ay, firma) bazında topla
    ev_where = "WHERE e.status='completed'"
    ev_params: list = []
    if month:
        ev_where += " AND SUBSTR(e.event_date, 1, 7)=?"
        ev_params.append(month)
    elif year:
        ev_where += " AND SUBSTR(e.event_date, 1, 4)=?"
        ev_params.append(year)
    if unassigned_only:
        ev_where += " AND e.company_id IS NULL"
    elif company_id is not None:
        ev_where += " AND e.company_id=?"
        ev_params.append(company_id)
    elif not include_unassigned:
        ev_where += " AND e.company_id IS NOT NULL"

    ev_rows = tx.all(
        "SELECT e.id, e.code, e.name, e.event_date, e.guest_count, e.status, e.total_cost, "
        "e.company_id, SUBSTR(e.event_date, 1, 7) ym "
        "FROM events e " + ev_where + " ORDER BY e.event_date DESC, e.id DESC",
        ev_params,
    )
    events_by_bucket: dict[tuple[str, int], list[dict]] = {}
    for e in ev_rows:
        ckey = e["company_id"] if e["company_id"] is not None else 0
        events_by_bucket.setdefault((e["ym"], ckey), []).append({
            "id": e["id"],
            "code": e["code"],
            "name": e["name"],
            "event_date": e["event_date"],
            "guest_count": e["guest_count"],
            "total_cost": e["total_cost"],
        })

    buckets: dict[tuple[str, int], dict] = {}
    for r in mov_rows:
        ym = r["movement_date"][:7]
        cid = r["eff_company_id"]
        ckey = cid if cid is not None else 0
        b = buckets.get((ym, ckey))
        if b is None:
            b = {
                "period": ym,
                "company_id": cid,
                "company_key": ckey,
                "company_code": r["company_code"] or (UNASSIGNED_CODE if cid is None else f"FRM-{cid:04d}"),
                "company_name": r["company_name"] or UNASSIGNED_NAME,
                "company_type": r["company_type"] or "internal",
                "movement_count": 0,
                "invoice_ids": set(),
                "event_ids": set(),
                "gross_out_cost": util.ZERO,
                "return_cost": util.ZERO,
                "food_gross": util.ZERO,
                "food_return": util.ZERO,
                "packaging_gross": util.ZERO,
                "packaging_return": util.ZERO,
                "consumable_gross": util.ZERO,
                "consumable_return": util.ZERO,
                "products": {},
                "categories": {},
            }
            buckets[(ym, ckey)] = b

        b["movement_count"] += 1
        if r["invoice_id"]:
            b["invoice_ids"].add(r["invoice_id"])
        if r["event_id"]:
            b["event_ids"].add(r["event_id"])

        qty = abs(dec(r["qty_delta"]))
        cost = dec(r["total_cost"])
        itype = r["item_type"] or "food"
        is_out = r["kind"] in OUT_KINDS

        if is_out:
            b["gross_out_cost"] += cost
            if itype == "packaging":
                b["packaging_gross"] += cost
            elif itype == "consumable":
                b["consumable_gross"] += cost
            else:
                b["food_gross"] += cost
        else:
            b["return_cost"] += cost
            if itype == "packaging":
                b["packaging_return"] += cost
            elif itype == "consumable":
                b["consumable_return"] += cost
            else:
                b["food_return"] += cost

        p = b["products"].get(r["material_id"])
        if p is None:
            p = {
                "material_id": r["material_id"],
                "code": r["material_code"],
                "name": r["material_name"],
                "item_type": itype,
                "item_type_label": materials.ITEM_TYPES.get(itype, itype),
                "is_sarf_ambalaj": itype in ("consumable", "packaging"),
                "category_name": r["category_name"],
                "base_unit": r["base_unit"],
                "gross_out_qty": util.ZERO,
                "returned_qty": util.ZERO,
                "gross_cost": util.ZERO,
                "return_cost": util.ZERO,
            }
            b["products"][r["material_id"]] = p

        if is_out:
            p["gross_out_qty"] += qty
            p["gross_cost"] += cost
        else:
            p["returned_qty"] += qty
            p["return_cost"] += cost

        cat_entry = b["categories"].setdefault(r["category_name"], {
            "category_name": r["category_name"],
            "gross_cost": util.ZERO,
            "return_cost": util.ZERO,
            "materials": set(),
        })
        cat_entry["materials"].add(r["material_id"])
        if is_out:
            cat_entry["gross_cost"] += cost
        else:
            cat_entry["return_cost"] += cost

    # Satırları kesinleştir (tamamen iptal edilip net tüketimi 0 olan kovaları ayıkla)
    finalized_rows = []
    grand_gross = util.ZERO
    grand_return = util.ZERO
    grand_net = util.ZERO
    grand_food = util.ZERO
    grand_sarf_amb = util.ZERO
    prod_global: dict[int, dict] = {}

    for (ym, ckey), b in buckets.items():
        net_cost = max(util.ZERO, b["gross_out_cost"] - b["return_cost"])
        food_net = max(util.ZERO, b["food_gross"] - b["food_return"])
        pack_net = max(util.ZERO, b["packaging_gross"] - b["packaging_return"])
        cons_net = max(util.ZERO, b["consumable_gross"] - b["consumable_return"])
        sarf_amb_net = pack_net + cons_net

        prod_list = []
        has_positive_qty = False
        for mid, p in b["products"].items():
            p_net_qty = max(util.ZERO, p["gross_out_qty"] - p["returned_qty"])
            p_net_cost = max(util.ZERO, p["gross_cost"] - p["return_cost"])
            if p_net_qty == 0 and p_net_cost == 0:
                continue
            has_positive_qty = True
            prod_list.append({
                "material_id": mid,
                "code": p["code"],
                "name": p["name"],
                "item_type": p["item_type"],
                "item_type_label": p["item_type_label"],
                "is_sarf_ambalaj": p["is_sarf_ambalaj"],
                "category_name": p["category_name"],
                "base_unit": p["base_unit"],
                "gross_out_qty": num(p["gross_out_qty"]),
                "returned_qty": num(p["returned_qty"]),
                "net_qty": num(p_net_qty),
                "net_cost": fmt(p_net_cost, util.MONEY_PLACES),
                "_sort_cost": p_net_cost,
            })
            gp = prod_global.get(mid)
            if gp is None:
                gp = {
                    "material_id": mid,
                    "code": p["code"],
                    "name": p["name"],
                    "item_type": p["item_type"],
                    "item_type_label": p["item_type_label"],
                    "is_sarf_ambalaj": p["is_sarf_ambalaj"],
                    "category_name": p["category_name"],
                    "base_unit": p["base_unit"],
                    "net_qty": util.ZERO,
                    "net_cost": util.ZERO,
                    "companies": set(),
                }
                prod_global[mid] = gp
            gp["net_qty"] += p_net_qty
            gp["net_cost"] += p_net_cost
            gp["companies"].add(ckey)

        if not has_positive_qty and net_cost == 0:
            continue

        prod_list.sort(key=lambda x: (-x["_sort_cost"], x["name"]))
        for x in prod_list:
            del x["_sort_cost"]

        cat_list = []
        for c_entry in b["categories"].values():
            c_net = max(util.ZERO, c_entry["gross_cost"] - c_entry["return_cost"])
            if c_net > 0 or c_entry["materials"]:
                cat_list.append({
                    "category_name": c_entry["category_name"],
                    "product_count": len(c_entry["materials"]),
                    "net_cost": fmt(c_net, util.MONEY_PLACES),
                    "_sort_cost": c_net,
                })
        cat_list.sort(key=lambda x: (-x["_sort_cost"], x["category_name"]))
        for x in cat_list:
            del x["_sort_cost"]

        bucket_events = events_by_bucket.get((ym, ckey), [])
        ev_ids_union = {e["id"] for e in bucket_events} | b["event_ids"]
        guests = sum(int(e["guest_count"]) for e in bucket_events)
        per_guest = (net_cost / Decimal(guests)) if guests > 0 else None

        grand_gross += b["gross_out_cost"]
        grand_return += b["return_cost"]
        grand_net += net_cost
        grand_food += food_net
        grand_sarf_amb += sarf_amb_net

        finalized_rows.append({
            "period": ym,
            "company_id": b["company_id"],
            "company_code": b["company_code"],
            "company_name": b["company_name"],
            "company_type": b["company_type"],
            "event_count": len(ev_ids_union),
            "guest_count": guests,
            "invoice_count": len(b["invoice_ids"]),
            "movement_count": b["movement_count"],
            "product_variety": len(prod_list),
            "gross_out_cost": fmt(b["gross_out_cost"], util.MONEY_PLACES),
            "return_cost": fmt(b["return_cost"], util.MONEY_PLACES),
            "food_net_cost": fmt(food_net, util.MONEY_PLACES),
            "packaging_net_cost": fmt(pack_net, util.MONEY_PLACES),
            "consumable_net_cost": fmt(cons_net, util.MONEY_PLACES),
            "sarf_ambalaj_net_cost": fmt(sarf_amb_net, util.MONEY_PLACES),
            "net_cost": fmt(net_cost, util.MONEY_PLACES),
            "cost_per_guest": fmt(per_guest, util.MONEY_PLACES) if per_guest is not None else None,
            "products": prod_list,
            "categories": cat_list,
            "events": bucket_events,
            "_net": net_cost,
            "_food": food_net,
            "_sarf": sarf_amb_net,
            "_ckey": ckey,
        })

    finalized_rows.sort(key=lambda r: (r["period"], r["_net"]), reverse=True)
    for r in finalized_rows:
        r["share_pct"] = fmt(r["_net"] / grand_net * 100, 2) if grand_net > 0 else "0.00"

    # Firma bazlı genel toplamlar
    comp_agg: dict[int, dict] = {}
    month_agg: dict[str, dict] = {}
    for r in finalized_rows:
        ckey = r["_ckey"]
        ca = comp_agg.get(ckey)
        if ca is None:
            ca = {
                "company_id": r["company_id"],
                "company_code": r["company_code"],
                "company_name": r["company_name"],
                "company_type": r["company_type"],
                "months": set(),
                "event_count": 0,
                "guest_count": 0,
                "movement_count": 0,
                "food_net": util.ZERO,
                "sarf_net": util.ZERO,
                "net": util.ZERO,
            }
            comp_agg[ckey] = ca
        ca["months"].add(r["period"])
        ca["event_count"] += r["event_count"]
        ca["guest_count"] += r["guest_count"]
        ca["movement_count"] += r["movement_count"]
        ca["food_net"] += r["_food"]
        ca["sarf_net"] += r["_sarf"]
        ca["net"] += r["_net"]

        ma = month_agg.get(r["period"])
        if ma is None:
            ma = {
                "period": r["period"],
                "companies": set(),
                "event_count": 0,
                "guest_count": 0,
                "movement_count": 0,
                "food_net": util.ZERO,
                "sarf_net": util.ZERO,
                "net": util.ZERO,
            }
            month_agg[r["period"]] = ma
        ma["companies"].add(ckey)
        ma["event_count"] += r["event_count"]
        ma["guest_count"] += r["guest_count"]
        ma["movement_count"] += r["movement_count"]
        ma["food_net"] += r["_food"]
        ma["sarf_net"] += r["_sarf"]
        ma["net"] += r["_net"]

    by_company = []
    for ca in sorted(comp_agg.values(), key=lambda x: (-x["net"], x["company_name"])):
        cpg = (ca["net"] / Decimal(ca["guest_count"])) if ca["guest_count"] > 0 else None
        by_company.append({
            "company_id": ca["company_id"],
            "company_code": ca["company_code"],
            "company_name": ca["company_name"],
            "company_type": ca["company_type"],
            "months_active": len(ca["months"]),
            "event_count": ca["event_count"],
            "guest_count": ca["guest_count"],
            "movement_count": ca["movement_count"],
            "food_net_cost": fmt(ca["food_net"], util.MONEY_PLACES),
            "sarf_ambalaj_net_cost": fmt(ca["sarf_net"], util.MONEY_PLACES),
            "net_cost": fmt(ca["net"], util.MONEY_PLACES),
            "cost_per_guest": fmt(cpg, util.MONEY_PLACES) if cpg is not None else None,
            "share_pct": fmt(ca["net"] / grand_net * 100, 2) if grand_net > 0 else "0.00",
        })

    by_month = []
    for ma in sorted(month_agg.values(), key=lambda x: x["period"], reverse=True):
        by_month.append({
            "period": ma["period"],
            "company_count": len(ma["companies"]),
            "event_count": ma["event_count"],
            "guest_count": ma["guest_count"],
            "movement_count": ma["movement_count"],
            "food_net_cost": fmt(ma["food_net"], util.MONEY_PLACES),
            "sarf_ambalaj_net_cost": fmt(ma["sarf_net"], util.MONEY_PLACES),
            "net_cost": fmt(ma["net"], util.MONEY_PLACES),
        })

    top_products = [
        {
            "material_id": gp["material_id"],
            "code": gp["code"],
            "name": gp["name"],
            "item_type": gp["item_type"],
            "item_type_label": gp["item_type_label"],
            "is_sarf_ambalaj": gp["is_sarf_ambalaj"],
            "category_name": gp["category_name"],
            "base_unit": gp["base_unit"],
            "company_count": len(gp["companies"]),
            "net_qty": num(gp["net_qty"]),
            "net_cost": fmt(gp["net_cost"], util.MONEY_PLACES),
        }
        for gp in sorted(prod_global.values(), key=lambda x: (-x["net_cost"], x["name"]))
    ]

    total_events = sum(r["event_count"] for r in finalized_rows)
    total_guests = sum(r["guest_count"] for r in finalized_rows)
    for r in finalized_rows:
        del r["_net"], r["_food"], r["_sarf"], r["_ckey"]

    return {
        "filters": {
            "month": month,
            "year": year,
            "company_id": company_id,
            "include_unassigned": include_unassigned,
            "item_type": item_type,
            "category_id": category_id,
        },
        "available_months": available_months,
        "summary": {
            "active_company_count": len(by_company),
            "month_count": len(by_month),
            "row_count": len(finalized_rows),
            "total_events": total_events,
            "total_guests": total_guests,
            "gross_out_cost": fmt(grand_gross, util.MONEY_PLACES),
            "return_cost": fmt(grand_return, util.MONEY_PLACES),
            "food_net_cost": fmt(grand_food, util.MONEY_PLACES),
            "sarf_ambalaj_net_cost": fmt(grand_sarf_amb, util.MONEY_PLACES),
            "sarf_ambalaj_share_pct": fmt(grand_sarf_amb / grand_net * 100, 2) if grand_net > 0 else "0.00",
            "total_net_cost": fmt(grand_net, util.MONEY_PLACES),
            "avg_cost_per_guest": fmt(grand_net / Decimal(total_guests), util.MONEY_PLACES) if total_guests > 0 else None,
        },
        "rows": finalized_rows,
        "by_company": by_company,
        "by_month": by_month,
        "top_products": top_products,
    }


def monthly_company_consumption_csv(tx, **kwargs) -> bytes:
    """Firma bazlı aylık ürün tüketim raporunu UTF-8 BOM'lu CSV olarak üretir."""
    rep = monthly_company_consumption(tx, **kwargs)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "Ay", "Firma Kodu", "Firma Adı", "Etkinlik Sayısı", "Misafir Sayısı",
        "Ürün Kodu", "Ürün Adı", "Ürün Türü", "Kategori", "Birim",
        "Brüt Çıkış", "İade", "Net Tüketim Miktarı", "Net Tüketim Maliyeti (TL)",
    ])
    for row in rep["rows"]:
        for p in row["products"]:
            writer.writerow([
                row["period"],
                row["company_code"],
                row["company_name"],
                row["event_count"],
                row["guest_count"],
                p["code"],
                p["name"],
                p["item_type_label"],
                p["category_name"],
                p["base_unit"],
                p["gross_out_qty"],
                p["returned_qty"],
                p["net_qty"],
                p["net_cost"],
            ])
    return ("\ufeff" + buf.getvalue()).encode("utf-8")
