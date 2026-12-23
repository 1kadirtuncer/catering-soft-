"""Kullanıcı yönetimi."""
from __future__ import annotations

import re

from .. import rbac, security, util
from ..util import Conflict, NotFound, ValidationError

USERNAME_RE = re.compile(r"^[A-Za-z0-9._-]{3,32}$")


def _check_username(u: str) -> str:
    u = (u or "").strip()
    if not USERNAME_RE.match(u):
        raise ValidationError("Kullanıcı adı: 3-32 karakter, harf/rakam/. _ - olmalı")
    return u


def create_user(tx, settings, username, password, role, full_name="", must_change=False) -> int:
    username = _check_username(username)
    if role not in rbac.ROLES:
        raise ValidationError("Geçersiz rol")
    security.validate_password_policy(password, username)
    if tx.one("SELECT 1 FROM users WHERE username=?", (username,)):
        raise Conflict("Bu kullanıcı adı zaten kayıtlı")
    ph = security.hash_password(password, settings.scrypt_n, settings.scrypt_r, settings.scrypt_p)
    uid = tx.insert("users", {
        "username": username, "full_name": util.text(full_name, "Ad soyad", 0, 80, required=False),
        "role": role, "password_hash": ph, "active": 1, "must_change_password": int(must_change),
        "created_at": util.iso(),
    })
    tx.audit("USER_CREATE", "users", uid, {"username": username, "role": role})
    return uid


def public(u: dict) -> dict:
    return {k: u[k] for k in ("id", "username", "full_name", "role", "active", "must_change_password",
                              "locked_until", "last_login", "created_at")}


def list_users(tx) -> list[dict]:
    return [public(u) for u in tx.all("SELECT * FROM users ORDER BY username")]


def _active_admins(tx) -> int:
    return tx.one("SELECT COUNT(*) n FROM users WHERE role='admin' AND active=1")["n"]


def update_user(tx, uid: int, data: dict) -> dict:
    u = tx.get("users", uid)
    if not u:
        raise NotFound("Kullanıcı bulunamadı")
    vals, changes = {}, {}
    if "role" in data and data["role"] != u["role"]:
        if data["role"] not in rbac.ROLES:
            raise ValidationError("Geçersiz rol")
        vals["role"] = data["role"]
    if "active" in data and int(bool(data["active"])) != u["active"]:
        vals["active"] = int(bool(data["active"]))
    if "full_name" in data:
        vals["full_name"] = util.text(data["full_name"], "Ad soyad", 0, 80, required=False)
    if vals.get("role", u["role"]) != "admin" or not vals.get("active", u["active"]):
        if u["role"] == "admin" and u["active"] and _active_admins(tx) <= 1:
            raise Conflict("Son aktif yönetici pasifleştirilemez veya rolü düşürülemez")
    if "role" in vals or "active" in vals:
        changes = {k: vals[k] for k in ("role", "active") if k in vals}
    if vals:
        tx.update("users", uid, vals)
        tx.audit("USER_UPDATE", "users", uid, {"username": u["username"], **changes})
    return public(tx.get("users", uid))


def admin_reset_password(tx, settings, uid: int, new_password: str) -> None:
    u = tx.get("users", uid)
    if not u:
        raise NotFound("Kullanıcı bulunamadı")
    security.validate_password_policy(new_password, u["username"])
    ph = security.hash_password(new_password, settings.scrypt_n, settings.scrypt_r, settings.scrypt_p)
    tx.update("users", uid, {"password_hash": ph, "must_change_password": 1})
    tx.update("users", uid, {"failed_attempts": 0, "lock_count": 0, "locked_until": 0})
    tx.audit("PASSWORD_RESET", "users", uid, {"username": u["username"]})


def change_own_password(tx, settings, uid: int, old: str, new: str) -> None:
    u = tx.get("users", uid)
    if not security.verify_password(old or "", u["password_hash"]):
        raise ValidationError("Mevcut parola hatalı")
    security.validate_password_policy(new, u["username"])
    if security.verify_password(new, u["password_hash"]):
        raise ValidationError("Yeni parola eskisiyle aynı olamaz")
    ph = security.hash_password(new, settings.scrypt_n, settings.scrypt_r, settings.scrypt_p)
    tx.update("users", uid, {"password_hash": ph, "must_change_password": 0})
    tx.audit("PASSWORD_CHANGE", "users", uid, {"username": u["username"]})
