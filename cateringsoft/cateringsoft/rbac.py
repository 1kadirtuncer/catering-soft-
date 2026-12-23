"""Rol tabanlı erişim kontrolü (RBAC) ve izin matrisi."""
from __future__ import annotations

from .util import PermissionDenied, ValidationError

PERMISSIONS = {
    "material.read": "Ürün, kategori ve birimleri görüntüle",
    "material.write": "Ürün, kategori, birim ve kritik stok oluştur/düzenle",
    "supplier.read": "Firmaları (tedarikçi/müşteri) görüntüle",
    "supplier.write": "Firma oluştur/düzenle",
    "event.read": "Etkinlikleri, ihtiyaç analizini ve hareketlerini görüntüle",
    "event.write": "Etkinlik oluştur ve planlanan etkinliği düzenle",
    "event.dispatch": "Etkinlik depo sevkiyatı ve artan ürün iadesi işle",
    "event.cancel": "Etkinliği iptal et (stok hareketlerini geri al)",
    "invoice.read": "Fatura / mal kabul görüntüle",
    "invoice.create": "Fatura / mal kabul gir",
    "invoice.cancel": "Fatura iptal et",
    "recipe.read": "Reçeteleri ve maliyetleri görüntüle",
    "recipe.write": "Reçete oluştur/düzenle",
    "production.read": "Üretim kayıtlarını görüntüle",
    "production.run": "Üretim yap (stoktan düş)",
    "stock.read": "Stok durumu, kritik stok ve hareketleri görüntüle",
    "stock.move": "Stok hareketi kaydet (giriş / çıkış / fire / etkinlik sarfı)",
    "stock.adjust": "Stok sayım düzeltmesi yap",
    "report.read": "Firma bazlı aylık tüketim raporlarını görüntüle",
    "barcode.use": "Barkod okut / doğrula",
    "user.manage": "Kullanıcı yönetimi",
    "rbac.manage": "İzin matrisini değiştir",
    "audit.read": "Denetim logu ve bütünlük kontrolü",
}

ROLES = {
    "admin": "Yönetici",
    "operations": "Etkinlik sorumlusu",
    "purchasing": "Satın alma",
    "kitchen": "Mutfak şefi",
    "warehouse": "Depocu",
    "auditor": "Denetçi (salt okunur)",
}

DEFAULT_MATRIX = {
    "operations": [
        "material.read", "supplier.read", "supplier.write",
        "event.read", "event.write", "invoice.read",
        "recipe.read", "production.read", "stock.read", "report.read", "barcode.use",
    ],
    "purchasing": [
        "material.read", "material.write", "supplier.read", "supplier.write",
        "event.read", "invoice.read", "invoice.create", "recipe.read",
        "stock.read", "report.read", "barcode.use",
    ],
    "kitchen": [
        "material.read", "event.read", "event.write", "event.dispatch",
        "recipe.read", "recipe.write", "production.read", "production.run",
        "stock.read", "stock.move", "barcode.use",
    ],
    "warehouse": [
        "material.read", "supplier.read", "event.read", "event.dispatch",
        "invoice.read", "invoice.create", "stock.read", "stock.move",
        "stock.adjust", "report.read", "barcode.use",
    ],
    "auditor": [
        "material.read", "supplier.read", "event.read", "invoice.read",
        "recipe.read", "production.read", "stock.read", "report.read", "audit.read",
    ],
}


def seed_permissions(tx) -> None:
    for role, perms in DEFAULT_MATRIX.items():
        for p in perms:
            if not tx.one("SELECT 1 FROM role_permissions WHERE role=? AND permission=?", (role, p)):
                tx.insert("role_permissions", {"role": role, "permission": p})


def permissions_for(tx, role: str) -> set[str]:
    if role == "admin":              # yönetici her zaman tüm izinlere sahiptir (kilitlenmeyi önler)
        return set(PERMISSIONS)
    return {r["permission"] for r in tx.all("SELECT permission FROM role_permissions WHERE role=?", (role,))}


def matrix(tx) -> dict:
    out = {role: sorted(permissions_for(tx, role)) for role in ROLES}
    return {"roles": ROLES, "permissions": PERMISSIONS, "matrix": out}


def set_matrix(tx, new: dict) -> dict:
    """new: {role: [perm,...]} (admin yok sayılır). Yalnızca değişen satırlar yazılır."""
    changes = {}
    for role, perms in new.items():
        if role == "admin":
            continue
        if role not in ROLES:
            raise ValidationError(f"Bilinmeyen rol: {role}")
        if not isinstance(perms, list) or any(p not in PERMISSIONS for p in perms):
            raise ValidationError("Geçersiz izin listesi")
        want, have = set(perms), permissions_for(tx, role)
        for p in want - have:
            tx.insert("role_permissions", {"role": role, "permission": p})
        for p in have - want:
            row = tx.one("SELECT id FROM role_permissions WHERE role=? AND permission=?", (role, p))
            tx.delete("role_permissions", row["id"])
        if want != have:
            changes[role] = {"added": sorted(want - have), "removed": sorted(have - want)}
    if changes:
        tx.audit("RBAC_UPDATE", "role_permissions", None, changes)
    return changes


def require(perms: set[str], perm: str) -> None:
    if perm not in perms:
        raise PermissionDenied("Bu işlem için yetkiniz yok")
