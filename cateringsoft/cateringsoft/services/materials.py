"""Kategoriler, ürünler (malzeme kartları), kritik stok seviyeleri ve firmalar (tedarikçi/müşteri)."""
from __future__ import annotations

import re

from .. import barcode, units, util
from ..util import Conflict, NotFound, ValidationError, dec, fmt, non_negative, num, positive, text

CODE_RE = re.compile(r"^[A-Za-z0-9._-]{1,32}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
COMPANY_TYPES = ("supplier", "customer", "both")
ITEM_TYPES = {
    "food": "Gıda / Hammadde",
    "packaging": "Ambalaj Malzemesi",
    "consumable": "Sarf / Hijyen Malzemesi",
}


# --------------------------------------------------------------- kategoriler
def _next_cat_code(tx) -> str:
    n = tx.one("SELECT COALESCE(MAX(id), 0) + 1 n FROM categories")["n"]
    while tx.one("SELECT 1 FROM categories WHERE code=?", (f"KAT-{n:03d}",)):
        n += 1
    return f"KAT-{n:03d}"


def create_category(tx, d: dict, *, audit: bool = True) -> dict:
    name = text(d.get("name"), "Kategori adı", 2, 60)
    if tx.one("SELECT 1 FROM categories WHERE name=?", (name,)):
        raise Conflict("Bu kategori zaten tanımlı")
    raw_code = text(d.get("code"), "Kategori kodu", 1, 32, required=False)
    code = raw_code or _next_cat_code(tx)
    if not CODE_RE.match(code):
        raise ValidationError("Kategori kodu: harf/rakam/. _ - içermeli")
    if tx.one("SELECT 1 FROM categories WHERE code=?", (code,)):
        raise Conflict("Bu kategori kodu zaten var")
    desc = text(d.get("description"), "Açıklama", 0, 200, required=False)
    cid = tx.insert("categories", {
        "code": code, "name": name, "description": desc, "active": 1, "created_at": util.iso(),
    })
    if audit:
        tx.audit("CATEGORY_CREATE", "categories", cid, {"code": code, "name": name})
    return get_category(tx, cid)


def update_category(tx, cid: int, d: dict) -> dict:
    c = tx.get("categories", cid)
    if not c:
        raise NotFound("Kategori bulunamadı")
    vals = {}
    if "name" in d:
        nm = text(d["name"], "Kategori adı", 2, 60)
        if tx.one("SELECT 1 FROM categories WHERE name=? AND id<>?", (nm, cid)):
            raise Conflict("Bu kategori adı zaten kullanımda")
        vals["name"] = nm
    if "description" in d:
        vals["description"] = text(d["description"], "Açıklama", 0, 200, required=False)
    if "active" in d:
        vals["active"] = int(bool(d["active"]))
    if vals:
        tx.update("categories", cid, vals)
        if "name" in vals:
            for m in tx.all("SELECT id FROM materials WHERE category_id=?", (cid,)):
                tx.update("materials", m["id"], {"category": vals["name"]})
        tx.audit("CATEGORY_UPDATE", "categories", cid, vals)
    return get_category(tx, cid)


def get_category(tx, cid: int) -> dict:
    c = tx.get("categories", cid)
    if not c:
        raise NotFound("Kategori bulunamadı")
    stats = tx.one(
        "SELECT COUNT(*) total FROM materials WHERE category_id=? AND active=1",
        (cid,),
    )
    return {**c, "product_count": stats["total"]}


def list_categories(tx, include_inactive: bool = False) -> list[dict]:
    where = "" if include_inactive else "WHERE c.active=1"
    rows = tx.all(
        f"SELECT c.*, COUNT(m.id) product_count FROM categories c "
        f"LEFT JOIN materials m ON m.category_id=c.id AND m.active=1 "
        f"{where} GROUP BY c.id ORDER BY c.name"
    )
    return rows


def _resolve_category(tx, d: dict) -> tuple[int | None, str]:
    if d.get("category_id") not in (None, ""):
        try:
            cid = int(d["category_id"])
        except (TypeError, ValueError):
            raise ValidationError("category_id geçersiz") from None
        c = tx.get("categories", cid)
        if not c or not c["active"]:
            raise NotFound("Kategori bulunamadı veya pasif")
        return c["id"], c["name"]
    cname = text(d.get("category"), "Kategori", 0, 60, required=False)
    if not cname:
        return None, ""
    existing = tx.one("SELECT * FROM categories WHERE name=?", (cname,))
    if existing:
        tx.verify_row("categories", existing["id"])
        return existing["id"], existing["name"]
    created = create_category(tx, {"name": cname}, audit=False)
    return created["id"], created["name"]


# ------------------------------------------------------- ürünler / malzemeler
def is_critical_level(stock_qty, critical_stock) -> bool:
    sq, cs = dec(stock_qty), dec(critical_stock)
    return cs > 0 and sq <= cs


def _view(tx, m: dict) -> dict:
    cu = tx.all("SELECT id,unit_id,unit,factor FROM material_units WHERE material_id=? ORDER BY unit", (m["id"],))
    std_map = units.standard_map(tx)
    std = [u for u, (b, _) in std_map.items() if b == m["base_unit"] and u != m["base_unit"]]
    sq = dec(m["stock_qty"])
    cs = dec(m["critical_stock"])
    crit = cs > 0 and sq <= cs
    status = "out_of_stock" if (cs > 0 and sq == 0) else ("critical" if crit else "ok")
    deficit = max(util.ZERO, cs - sq) if crit else util.ZERO
    cat_name = m["category"]
    if m.get("category_id"):
        crow = tx.one("SELECT name FROM categories WHERE id=?", (m["category_id"],))
        if crow:
            cat_name = crow["name"]
    crit_str = num(cs)
    itype = m.get("item_type") or "food"
    return {
        **m,
        "item_type": itype,
        "item_type_label": ITEM_TYPES.get(itype, itype),
        "is_sarf_ambalaj": itype in ("consumable", "packaging"),
        "category": cat_name,
        "category_name": cat_name,
        "stock_qty": num(sq),
        "avg_cost": num(dec(m["avg_cost"])),
        "last_cost": num(dec(m["last_cost"])),
        "critical_stock": crit_str,
        "min_stock": crit_str,
        "is_critical": crit,
        "low_stock": crit,
        "stock_status": status,
        "critical_deficit": num(deficit),
        "stock_value": fmt(sq * dec(m["avg_cost"]), util.MONEY_PLACES),
        "units": [{"id": u["id"], "unit_id": u["unit_id"], "unit": u["unit"], "factor": num(dec(u["factor"]))} for u in cu],
        "standard_units": std,
    }


def _resolve_base_unit(tx, raw_unit) -> tuple[int | None, str]:
    base = units.normalize(raw_unit)
    if base not in units.BASE_UNITS:
        raise ValidationError(f"Taban birim şunlardan biri olmalı: {', '.join(units.BASE_UNITS)}")
    urow = tx.one("SELECT id FROM units WHERE code=?", (base,))
    if not urow:
        units.seed_units(tx)
        urow = tx.one("SELECT id FROM units WHERE code=?", (base,))
    return (urow["id"] if urow else None), base


def _validate_item_type(raw) -> str:
    it = (raw or "food").strip().lower()
    if it not in ITEM_TYPES:
        raise ValidationError(f"Ürün türü şunlardan biri olmalı: {', '.join(ITEM_TYPES)}")
    return it


def create_material(tx, d: dict) -> dict:
    from . import stock
    code = text(d.get("code"), "Kod", 1, 32)
    if not CODE_RE.match(code):
        raise ValidationError("Kod: harf/rakam/. _ - içermeli")
    name = text(d.get("name"), "Ad", 2, 100)
    itype = _validate_item_type(d.get("item_type"))
    unit_id, base = _resolve_base_unit(tx, d.get("base_unit"))
    bc = barcode.validate(d["barcode"]) if d.get("barcode") else None
    raw_crit = d.get("critical_stock", d.get("min_stock", 0))
    crit = non_negative(raw_crit, "Kritik stok seviyesi")
    if tx.one("SELECT 1 FROM materials WHERE code=?", (code,)):
        raise Conflict("Bu ürün/malzeme kodu zaten var")
    if bc and tx.one("SELECT 1 FROM materials WHERE barcode=?", (bc,)):
        raise Conflict("Bu barkod başka bir ürüne ait")
    cat_id, cat_name = _resolve_category(tx, d)
    mid = tx.insert("materials", {
        "code": code, "name": name, "item_type": itype,
        "category_id": cat_id, "category": cat_name,
        "unit_id": unit_id, "base_unit": base, "barcode": bc,
        "critical_stock": fmt(crit, util.QTY_PLACES),
        "stock_qty": fmt(util.ZERO, util.QTY_PLACES),
        "avg_cost": fmt(util.ZERO, util.COST_PLACES),
        "last_cost": fmt(util.ZERO, util.COST_PLACES),
        "active": 1, "created_at": util.iso(),
    })
    for u in d.get("units") or []:
        add_unit(tx, mid, u.get("unit"), u.get("factor"), audit=False)

    # Opsiyonel açılış stoğu
    if d.get("initial_stock") not in (None, "", 0, "0"):
        init_qty = non_negative(d["initial_stock"], "Açılış stoğu")
        if init_qty > 0:
            m_row = tx.get("materials", mid)
            init_unit = units.normalize(d.get("initial_unit") or base)
            base_qty = units.to_base(tx, m_row, init_qty, init_unit)
            init_cost = non_negative(d.get("initial_cost", 0), "Açılış birim maliyeti")
            stock.move(
                tx, mid, base_qty, "opening",
                unit_cost=init_cost, update_avg=True,
                tx_qty=init_qty, tx_unit=init_unit,
                ref_type="opening", ref_id=mid, note="Açılış stoğu",
            )

    tx.audit("MATERIAL_CREATE", "materials", mid, {
        "code": code, "name": name, "category_id": cat_id, "base_unit": base, "critical_stock": str(crit),
    })
    return get_material(tx, mid)


def update_material(tx, mid: int, d: dict) -> dict:
    m = tx.get("materials", mid)
    if not m:
        raise NotFound("Ürün bulunamadı")
    vals = {}
    if "code" in d:
        code = text(d["code"], "Kod", 1, 32)
        if not CODE_RE.match(code):
            raise ValidationError("Kod: harf/rakam/. _ - içermeli")
        if tx.one("SELECT 1 FROM materials WHERE code=? AND id<>?", (code, mid)):
            raise Conflict("Bu ürün/malzeme kodu zaten var")
        vals["code"] = code
    if "name" in d:
        vals["name"] = text(d["name"], "Ad", 2, 100)
    if "item_type" in d:
        vals["item_type"] = _validate_item_type(d["item_type"])
    if "category_id" in d or "category" in d:
        cid, cname = _resolve_category(tx, d)
        vals["category_id"] = cid
        vals["category"] = cname
    if "critical_stock" in d or "min_stock" in d:
        raw_crit = d["critical_stock"] if "critical_stock" in d else d["min_stock"]
        vals["critical_stock"] = fmt(non_negative(raw_crit, "Kritik stok seviyesi"), util.QTY_PLACES)
    if "active" in d:
        vals["active"] = int(bool(d["active"]))
    if "barcode" in d:
        bc = barcode.validate(d["barcode"]) if d["barcode"] else None
        if bc and tx.one("SELECT 1 FROM materials WHERE barcode=? AND id<>?", (bc, mid)):
            raise Conflict("Bu barkod başka bir ürüne ait")
        vals["barcode"] = bc
    if vals:
        tx.update("materials", mid, vals)
        tx.audit("MATERIAL_UPDATE", "materials", mid, vals)
    return get_material(tx, mid)


def add_unit(tx, mid: int, unit, factor, audit=True) -> None:
    m = tx.get("materials", mid)
    if not m:
        raise NotFound("Ürün bulunamadı")
    u = units.normalize(unit)
    f = positive(factor, "Dönüşüm katsayısı")
    std_map = units.standard_map(tx)
    if u == m["base_unit"] or u in std_map:
        raise ValidationError(f"'{u}' standart/taban birimdir; özel dönüşüm tanımlanamaz")
    if tx.one("SELECT 1 FROM material_units WHERE material_id=? AND unit=?", (mid, u)):
        raise Conflict("Bu birim zaten tanımlı")
    urow = units.ensure_package_unit(tx, u)
    tx.insert("material_units", {
        "material_id": mid, "unit_id": urow["id"], "unit": u, "factor": fmt(f, util.QTY_PLACES),
    })
    if audit:
        tx.audit("MATERIAL_UNIT_ADD", "materials", mid, {"unit": u, "factor": str(f), "base": m["base_unit"]})


def remove_unit(tx, mid: int, unit: str) -> dict:
    m = tx.get("materials", mid)
    if not m:
        raise NotFound("Ürün bulunamadı")
    u = units.normalize(unit)
    row = tx.one("SELECT id FROM material_units WHERE material_id=? AND unit=?", (mid, u))
    if not row:
        raise NotFound("Birim dönüşümü bulunamadı")
    tx.delete("material_units", row["id"])
    tx.audit("MATERIAL_UNIT_DELETE", "materials", mid, {"unit": u})
    return get_material(tx, mid)


def get_material(tx, mid: int, verify: bool = True, *, with_movements: bool = False) -> dict:
    m = tx.get("materials", mid, verify)
    if not m:
        raise NotFound("Ürün bulunamadı")
    out = _view(tx, m)
    if with_movements:
        from . import stock
        out["recent_movements"] = stock.list_movements(tx, material_id=mid, limit=25)
        out["movement_count"] = tx.one("SELECT COUNT(*) n FROM stock_movements WHERE material_id=?", (mid,))["n"]
    return out


def _item_type_sql(item_type: str | None, col: str = "item_type") -> tuple[str, list]:
    if not item_type:
        return "", []
    it = item_type.strip().lower()
    if it == "sarf_ambalaj":
        return f" AND {col} IN ('consumable','packaging')", []
    if it in ITEM_TYPES:
        return f" AND {col}=?", [it]
    raise ValidationError(f"Geçersiz ürün türü filtresi: {item_type}")


def list_materials(tx, search: str = "", include_inactive: bool = False,
                   category_id: int | None = None, critical_only: bool = False,
                   base_unit: str | None = None, status: str | None = None,
                   item_type: str | None = None) -> list[dict]:
    sql, params = "SELECT * FROM materials WHERE 1=1", []
    if status == "inactive":
        sql += " AND active=0"
    elif status == "all" or include_inactive:
        pass
    else:
        sql += " AND active=1"
    if category_id is not None:
        sql += " AND category_id=?"
        params.append(category_id)
    if base_unit:
        sql += " AND base_unit=?"
        params.append(units.normalize(base_unit))
    it_sql, it_params = _item_type_sql(item_type)
    sql += it_sql
    params += it_params
    if search:
        sql += " AND (name LIKE ? OR code LIKE ? OR barcode LIKE ? OR category LIKE ?)"
        s = f"%{search[:50]}%"
        params += [s, s, s, s]
    items = [_view(tx, m) for m in tx.all(sql + " ORDER BY name", params)]
    if critical_only:
        items = [i for i in items if i["is_critical"]]
    return items


def summarize_materials(items: list[dict]) -> dict:
    total_val = sum((dec(i["stock_value"]) for i in items), util.ZERO)
    sarf_items = [i for i in items if i.get("is_sarf_ambalaj")]
    sarf_val = sum((dec(i["stock_value"]) for i in sarf_items), util.ZERO)
    return {
        "total": len(items),
        "critical_count": sum(1 for i in items if i["is_critical"]),
        "out_of_stock_count": sum(1 for i in items if i["stock_status"] == "out_of_stock"),
        "total_stock_value": fmt(total_val, util.MONEY_PLACES),
        "sarf_ambalaj_count": len(sarf_items),
        "sarf_ambalaj_critical_count": sum(1 for i in sarf_items if i["is_critical"]),
        "sarf_ambalaj_value": fmt(sarf_val, util.MONEY_PLACES),
    }


def find_by_barcode(tx, raw) -> dict | None:
    code = barcode.normalize(raw)
    m = tx.one("SELECT * FROM materials WHERE barcode=?", (code,))
    return _view(tx, m) if m else None


def resolve(tx, ref: dict) -> dict:
    """{'material_id'/'product_id': n}, {'barcode': '...'} veya {'code'/'product_code': '...'} -> doğrulanmış ürün satırı."""
    raw_id = ref.get("material_id") if ref.get("material_id") not in (None, "") else ref.get("product_id")
    raw_code = ref.get("product_code") if ref.get("product_code") not in (None, "") else ref.get("code")
    if raw_id not in (None, ""):
        try:
            mid = int(raw_id)
        except (TypeError, ValueError):
            raise ValidationError("Ürün kimliği geçersiz") from None
        m = tx.get("materials", mid)
    elif ref.get("barcode"):
        code = barcode.validate(ref["barcode"])
        row = tx.one("SELECT id FROM materials WHERE barcode=?", (code,))
        m = tx.get("materials", row["id"]) if row else None
    elif raw_code:
        cstr = text(raw_code, "Ürün kodu", 1, 32)
        row = tx.one("SELECT id FROM materials WHERE code=?", (cstr,))
        m = tx.get("materials", row["id"]) if row else None
    else:
        raise ValidationError("Ürün (material_id/product_id, product_code veya barcode) belirtilmeli")
    if not m:
        raise NotFound("Ürün bulunamadı")
    if not m["active"]:
        raise ValidationError(f"'{m['name']}' pasif ürün")
    return m


# ----------------------------------------- firmalar (tedarikçi / müşteri / her ikisi)
def _next_company_code(tx) -> str:
    n = tx.one("SELECT COALESCE(MAX(id), 0) + 1 n FROM companies")["n"]
    while tx.one("SELECT 1 FROM companies WHERE code=?", (f"FRM-{n:04d}",)):
        n += 1
    return f"FRM-{n:04d}"


def _validate_company_fields(d: dict, *, partial: bool = False, default_type: str = "supplier") -> dict:
    vals = {}
    if not partial or "name" in d:
        vals["name"] = text(d.get("name"), "Firma adı", 2, 100)
    if not partial or "company_type" in d:
        ctype = (d.get("company_type") or default_type).strip().lower()
        if ctype not in COMPANY_TYPES:
            raise ValidationError(f"Firma türü şunlardan biri olmalı: {', '.join(COMPANY_TYPES)}")
        vals["company_type"] = ctype
    if "code" in d and d.get("code"):
        c = text(d.get("code"), "Firma kodu", 1, 32)
        if not CODE_RE.match(c):
            raise ValidationError("Firma kodu: harf/rakam/. _ - içermeli")
        vals["code"] = c
    if not partial or "tax_no" in d:
        tax = text(d.get("tax_no"), "Vergi no", 0, 20, required=False)
        if tax and not re.fullmatch(r"\d{10,11}", tax):
            raise ValidationError("Vergi no 10 veya 11 haneli rakam olmalı")
        vals["tax_no"] = tax
    for k, lbl, mx in (("tax_office", "Vergi dairesi", 60), ("contact_name", "Yetkili kişi", 80),
                       ("phone", "Telefon", 30), ("address", "Adres", 200)):
        if not partial or k in d:
            vals[k] = text(d.get(k), lbl, 0, mx, required=False)
    if not partial or "email" in d:
        em = text(d.get("email"), "E-posta", 0, 100, required=False)
        if em and not EMAIL_RE.match(em):
            raise ValidationError("Geçersiz e-posta adresi")
        vals["email"] = em
    if "active" in d:
        vals["active"] = int(bool(d["active"]))
    return vals


def create_company(tx, d: dict, *, default_type: str = "supplier") -> dict:
    vals = _validate_company_fields(d, partial=False, default_type=default_type)
    if tx.one("SELECT 1 FROM companies WHERE name=?", (vals["name"],)):
        raise Conflict("Bu firma zaten kayıtlı")
    code = vals.pop("code", None) or _next_company_code(tx)
    if tx.one("SELECT 1 FROM companies WHERE code=?", (code,)):
        raise Conflict("Bu firma kodu zaten kayıtlı")
    cid = tx.insert("companies", {
        "code": code, **vals, "active": 1, "created_at": util.iso(),
    })
    tx.audit("COMPANY_CREATE", "companies", cid, {"code": code, "name": vals["name"], "type": vals["company_type"]})
    return tx.get("companies", cid)


def update_company(tx, cid: int, d: dict) -> dict:
    c = tx.get("companies", cid)
    if not c:
        raise NotFound("Firma bulunamadı")
    vals = _validate_company_fields(d, partial=True)
    if "name" in vals and tx.one("SELECT 1 FROM companies WHERE name=? AND id<>?", (vals["name"], cid)):
        raise Conflict("Bu firma adı kullanımda")
    if "code" in vals and tx.one("SELECT 1 FROM companies WHERE code=? AND id<>?", (vals["code"], cid)):
        raise Conflict("Bu firma kodu kullanımda")
    if vals:
        tx.update("companies", cid, vals)
        tx.audit("COMPANY_UPDATE", "companies", cid, vals)
    return tx.get("companies", cid)


def get_company(tx, cid: int) -> dict:
    c = tx.get("companies", cid)
    if not c:
        raise NotFound("Firma bulunamadı")
    return c


def list_companies(tx, company_type: str | None = None, search: str = "", include_inactive: bool = True) -> list[dict]:
    sql, params = "SELECT * FROM companies WHERE 1=1", []
    if not include_inactive:
        sql += " AND active=1"
    if company_type:
        if company_type == "supplier":
            sql += " AND company_type IN ('supplier','both')"
        elif company_type == "customer":
            sql += " AND company_type IN ('customer','both')"
        elif company_type == "both":
            sql += " AND company_type='both'"
        else:
            raise ValidationError("Geçersiz firma türü filtresi")
    if search:
        sql += " AND (name LIKE ? OR code LIKE ? OR tax_no LIKE ?)"
        s = f"%{search[:50]}%"
        params += [s, s, s]
    return tx.all(sql + " ORDER BY name", params)


# Geriye dönük tedarikçi yardımcıları (`companies` tablosunu kullanır)
def create_supplier(tx, d: dict) -> dict:
    return create_company(tx, d, default_type="supplier")


def update_supplier(tx, sid: int, d: dict) -> dict:
    return update_company(tx, sid, d)


def list_suppliers(tx) -> list[dict]:
    return list_companies(tx, company_type="supplier", include_inactive=True)
