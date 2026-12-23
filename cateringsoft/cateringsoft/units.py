"""Birim tanımları (`units` tablosu) ve ürün birim dönüşümleri.

Her ürünün bir taban birimi vardır (kg, lt, adet veya tanımlı taban birim).
Stok ve ağırlıklı ortalama maliyet daima taban birimde tutulur.
* Standart birimler: `units` tablosunda `base_code` ve `factor_to_base` ile tanımlıdır (g->kg, ml->lt, duzine->adet, ton->kg...).
* Ambalaj / ürüne özel birimler: `dimension='package'` (`koli`, `cuval`, `paket` vb.) olup katsayısı ürün kartında
  `material_units` tablosunda tanımlanır (ör. 1 koli yağ = 18 lt, 1 koli süt = 12 adet).
"""
from __future__ import annotations

import re
from decimal import Decimal

from . import util
from .util import Conflict, NotFound, ValidationError, dec, fmt, num, positive, text

BASE_UNITS = ("kg", "lt", "adet")
DIMENSIONS = ("mass", "volume", "count", "package")

STANDARD = {
    "kg": ("kg", Decimal("1")),
    "g": ("kg", Decimal("0.001")),
    "lt": ("lt", Decimal("1")),
    "ml": ("lt", Decimal("0.001")),
    "cl": ("lt", Decimal("0.01")),
    "adet": ("adet", Decimal("1")),
    "duzine": ("adet", Decimal("12")),
}

DEFAULT_UNITS = (
    # (code, name, dimension, base_code, factor_to_base, is_base)
    ("kg", "Kilogram", "mass", "kg", "1", 1),
    ("g", "Gram", "mass", "kg", "0.001", 0),
    ("lt", "Litre", "volume", "lt", "1", 1),
    ("ml", "Mililitre", "volume", "lt", "0.001", 0),
    ("cl", "Santilitre", "volume", "lt", "0.01", 0),
    ("adet", "Adet", "count", "adet", "1", 1),
    ("duzine", "Düzine", "count", "adet", "12", 0),
    ("koli", "Koli", "package", None, None, 0),
    ("cuval", "Çuval", "package", None, None, 0),
    ("paket", "Paket", "package", None, None, 0),
    ("kasa", "Kasa", "package", None, None, 0),
    ("file", "File", "package", None, None, 0),
    ("teneke", "Teneke", "package", None, None, 0),
)

_UNIT_RE = re.compile(r"^[a-z0-9_çğıöşü]{1,16}$")


def normalize(unit) -> str:
    u = str(unit or "").strip().lower()
    if not _UNIT_RE.match(u):
        raise ValidationError("Birim adı geçersiz (en çok 16 karakter, harf/rakam)")
    return u


def seed_units(tx) -> None:
    ts = util.iso()
    for code, name, dim, base_code, fac, is_base in DEFAULT_UNITS:
        if not tx.one("SELECT 1 FROM units WHERE code=?", (code,)):
            tx.insert("units", {
                "code": code, "name": name, "dimension": dim,
                "base_code": base_code, "factor_to_base": fac,
                "is_base": is_base, "active": 1, "created_at": ts,
            })


def ensure_package_unit(tx, code: str) -> dict:
    """Ürüne özel bir birim (ör. 'bidon') tabloda yoksa ambalaj birimi olarak kaydeder."""
    code = normalize(code)
    row = tx.one("SELECT * FROM units WHERE code=?", (code,))
    if row:
        return row
    uid = tx.insert("units", {
        "code": code, "name": code.capitalize(), "dimension": "package",
        "base_code": None, "factor_to_base": None, "is_base": 0, "active": 1,
        "created_at": util.iso(),
    })
    return tx.get("units", uid)


def create_unit(tx, d: dict) -> dict:
    code = normalize(d.get("code"))
    name = text(d.get("name") or code.capitalize(), "Birim adı", 1, 40)
    if tx.one("SELECT 1 FROM units WHERE code=?", (code,)):
        raise Conflict(f"'{code}' birimi zaten tanımlı")
    dim = (d.get("dimension") or "package").strip().lower()
    if dim not in DIMENSIONS:
        raise ValidationError(f"Birim boyutu şunlardan biri olmalı: {', '.join(DIMENSIONS)}")
    base_code = None
    fac_str = None
    if dim != "package":
        base_code = normalize(d.get("base_code") or ("kg" if dim == "mass" else "lt" if dim == "volume" else "adet"))
        if base_code not in BASE_UNITS:
            raise ValidationError(f"Taban birim şunlardan biri olmalı: {', '.join(BASE_UNITS)}")
        fac = positive(d.get("factor_to_base"), "Taban birim katsayısı")
        fac_str = fmt(fac, util.QTY_PLACES)
    elif d.get("factor_to_base") not in (None, ""):
        raise ValidationError("Ambalaj birimlerinde sabit katsayı olmaz; katsayı ürün kartında tanımlanır")
    uid = tx.insert("units", {
        "code": code, "name": name, "dimension": dim, "base_code": base_code,
        "factor_to_base": fac_str, "is_base": 0, "active": 1, "created_at": util.iso(),
    })
    tx.audit("UNIT_CREATE", "units", uid, {"code": code, "name": name, "dimension": dim,
                                           "base_code": base_code, "factor_to_base": fac_str})
    return _view_unit(tx.get("units", uid))


def update_unit(tx, uid: int, d: dict) -> dict:
    u = tx.get("units", uid)
    if not u:
        raise NotFound("Birim bulunamadı")
    vals = {}
    if "name" in d:
        vals["name"] = text(d["name"], "Birim adı", 1, 40)
    if "active" in d:
        if u["is_base"] and not d["active"]:
            raise Conflict("Taban birimler pasifleştirilemez")
        vals["active"] = int(bool(d["active"]))
    if vals:
        tx.update("units", uid, vals)
        tx.audit("UNIT_UPDATE", "units", uid, vals)
    return _view_unit(tx.get("units", uid))


def _view_unit(u: dict) -> dict:
    return {
        **u,
        "factor_to_base": num(dec(u["factor_to_base"])) if u["factor_to_base"] is not None else None,
    }


def list_units(tx, include_inactive: bool = False) -> list[dict]:
    sql = "SELECT * FROM units" + ("" if include_inactive else " WHERE active=1") + " ORDER BY is_base DESC, dimension, code"
    return [_view_unit(r) for r in tx.all(sql)]


def standard_map(tx=None) -> dict[str, tuple[str, Decimal]]:
    """Tablodaki tüm sabit dönüşümlü birimleri {code: (base_code, factor)} olarak döndürür."""
    out = dict(STANDARD)
    if tx is not None:
        for r in tx.all("SELECT code, base_code, factor_to_base FROM units WHERE active=1 AND base_code IS NOT NULL AND factor_to_base IS NOT NULL"):
            out[r["code"]] = (r["base_code"], Decimal(r["factor_to_base"]))
    return out


def factor(material: dict, custom_units: dict[str, Decimal], unit: str, std_map: dict | None = None) -> Decimal:
    """1 <unit> kaç taban birim eder?"""
    unit = normalize(unit)
    if unit == material["base_unit"]:
        return Decimal(1)
    if unit in custom_units:
        return custom_units[unit]
    std = (std_map or STANDARD).get(unit)
    if std and std[0] == material["base_unit"]:
        return std[1]
    raise ValidationError(
        f"'{unit}' birimi '{material['name']}' için tanımlı değil (taban birim: {material['base_unit']}). "
        "Önce ürün kartına birim dönüşümü ekleyin."
    )


def custom_units(tx, material_id: int) -> dict[str, Decimal]:
    return {r["unit"]: Decimal(r["factor"]) for r in
            tx.all("SELECT unit,factor FROM material_units WHERE material_id=?", (material_id,))}


def to_base(tx, material: dict, qty: Decimal, unit: str) -> Decimal:
    return qty * factor(material, custom_units(tx, material["id"]), unit, standard_map(tx))
