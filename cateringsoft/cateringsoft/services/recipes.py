"""Reçete yönetimi ve porsiyon maliyeti."""
from __future__ import annotations

from decimal import Decimal

from .. import units, util
from ..util import Conflict, NotFound, ValidationError, dec, fmt, non_negative, num, positive, text
from . import materials


def _prepare_items(tx, d: dict) -> list[dict]:
    items = d.get("items")
    if not isinstance(items, list) or not items:
        raise ValidationError("Reçetede en az bir malzeme olmalı")
    if len(items) > 100:
        raise ValidationError("Reçetede en çok 100 malzeme olabilir")
    out, seen = [], set()
    for i, it in enumerate(items, 1):
        try:
            m = materials.resolve(tx, it)
            qty = positive(it.get("qty"), "miktar")
            unit = units.normalize(it.get("unit") or m["base_unit"])
            waste = non_negative(it.get("waste_pct", 0), "fire %")
            if waste >= 100:
                raise ValidationError("fire % 100'den küçük olmalı")
            base_qty = units.to_base(tx, m, qty, unit)
        except util.AppError as e:
            raise type(e)(f"Kalem {i}: {e}", extra=e.extra) from None
        if m["id"] in seen:
            raise ValidationError(f"Kalem {i}: '{m['name']}' reçetede birden fazla kez var")
        seen.add(m["id"])
        out.append({"material_id": m["id"], "qty": fmt(qty, util.QTY_PLACES), "unit": unit,
                    "waste_pct": fmt(waste, 2), "base_qty": fmt(base_qty, util.QTY_PLACES)})
    return out


def _portions(v) -> int:
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise ValidationError("Porsiyon sayısı tam sayı olmalı") from None
    if not 1 <= n <= 100000:
        raise ValidationError("Porsiyon sayısı 1-100000 arası olmalı")
    return n


def create_recipe(tx, d: dict) -> dict:
    name = text(d.get("name"), "Reçete adı", 2, 100)
    if tx.one("SELECT 1 FROM recipes WHERE name=?", (name,)):
        raise Conflict("Bu isimde reçete zaten var")
    portions = _portions(d.get("yield_portions"))
    items = _prepare_items(tx, d)
    rid = tx.insert("recipes", {
        "name": name, "yield_portions": portions,
        "sale_price": fmt(non_negative(d.get("sale_price", 0), "Satış fiyatı"), util.MONEY_PLACES),
        "notes": text(d.get("notes"), "Not", 0, 500, required=False), "active": 1, "created_at": util.iso(),
    })
    for it in items:
        tx.insert("recipe_items", {"recipe_id": rid, **it})
    tx.audit("RECIPE_CREATE", "recipes", rid, {"name": name, "portions": portions, "items": len(items)})
    return get_recipe(tx, rid)


def update_recipe(tx, rid: int, d: dict) -> dict:
    r = tx.get("recipes", rid)
    if not r:
        raise NotFound("Reçete bulunamadı")
    vals = {}
    if "name" in d:
        vals["name"] = text(d["name"], "Reçete adı", 2, 100)
        if tx.one("SELECT 1 FROM recipes WHERE name=? AND id<>?", (vals["name"], rid)):
            raise Conflict("Bu isimde reçete zaten var")
    if "yield_portions" in d:
        vals["yield_portions"] = _portions(d["yield_portions"])
    if "sale_price" in d:
        vals["sale_price"] = fmt(non_negative(d["sale_price"], "Satış fiyatı"), util.MONEY_PLACES)
    if "notes" in d:
        vals["notes"] = text(d["notes"], "Not", 0, 500, required=False)
    if "active" in d:
        vals["active"] = int(bool(d["active"]))
    new_items = _prepare_items(tx, d) if "items" in d else None
    if vals:
        tx.update("recipes", rid, vals)
    if new_items is not None:
        for old in tx.all("SELECT id FROM recipe_items WHERE recipe_id=?", (rid,)):
            tx.delete("recipe_items", old["id"])
        for it in new_items:
            tx.insert("recipe_items", {"recipe_id": rid, **it})
    tx.audit("RECIPE_UPDATE", "recipes", rid, {**vals, **({"items": len(new_items)} if new_items else {})})
    return get_recipe(tx, rid)


def cost_of(tx, recipe: dict) -> dict:
    """Güncel ağırlıklı ortalama maliyetlerle reçete / porsiyon maliyeti."""
    rows = tx.all("SELECT i.*, m.name, m.code, m.base_unit, m.avg_cost FROM recipe_items i "
                  "JOIN materials m ON m.id=i.material_id WHERE i.recipe_id=? ORDER BY i.id", (recipe["id"],))
    lines, total = [], util.ZERO
    for r in rows:
        gross_base = dec(r["base_qty"]) * (1 + dec(r["waste_pct"]) / 100)
        cost = gross_base * dec(r["avg_cost"])
        total += cost
        lines.append({
            "material_id": r["material_id"], "name": r["name"], "code": r["code"], "qty": num(dec(r["qty"])),
            "unit": r["unit"], "waste_pct": num(dec(r["waste_pct"])), "base_qty": num(dec(r["base_qty"])),
            "gross_base_qty": num(util.q(gross_base, util.QTY_PLACES)), "base_unit": r["base_unit"],
            "unit_cost": num(dec(r["avg_cost"])), "cost": fmt(cost, util.MONEY_PLACES),
        })
    portions = Decimal(recipe["yield_portions"])
    per_portion = total / portions
    sale = dec(recipe["sale_price"])
    return {
        "lines": lines, "total_cost": fmt(total, util.MONEY_PLACES),
        "cost_per_portion": fmt(per_portion, util.MONEY_PLACES),
        "food_cost_pct": fmt(per_portion / sale * 100, 2) if sale > 0 else None,
    }


def get_recipe(tx, rid: int) -> dict:
    r = tx.get("recipes", rid)
    if not r:
        raise NotFound("Reçete bulunamadı")
    return {**r, **cost_of(tx, r)}


def list_recipes(tx) -> list[dict]:
    out = []
    for r in tx.all("SELECT * FROM recipes ORDER BY name"):
        c = cost_of(tx, r)
        out.append({**r, "total_cost": c["total_cost"], "cost_per_portion": c["cost_per_portion"],
                    "food_cost_pct": c["food_cost_pct"]})
    return out
