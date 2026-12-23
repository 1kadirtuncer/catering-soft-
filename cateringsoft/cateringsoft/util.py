"""Ortak yardımcılar: zaman, hata sınıfları, Decimal işlemleri, doğrulama."""
from __future__ import annotations

import re
import time
from datetime import date, datetime, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation


def now() -> float:
    """Tek zaman kaynağı (testlerde monkeypatch edilebilsin diye)."""
    return time.time()


def iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(now() if ts is None else ts, timezone.utc).isoformat(timespec="seconds")


# ----------------------------------------------------------------- hatalar
class AppError(Exception):
    status = 400
    code = "bad_request"

    def __init__(self, message: str, status: int | None = None, code: str | None = None, extra: dict | None = None):
        super().__init__(message)
        if status is not None:
            self.status = status
        if code is not None:
            self.code = code
        self.extra = extra or {}


class ValidationError(AppError):
    status, code = 400, "validation_error"


class AuthError(AppError):
    status, code = 401, "unauthorized"


class PermissionDenied(AppError):
    status, code = 403, "forbidden"


class NotFound(AppError):
    status, code = 404, "not_found"


class Conflict(AppError):
    status, code = 409, "conflict"


class ShortageError(Conflict):
    code = "insufficient_stock"


class IntegrityViolation(AppError):
    """Veritabanı satırı uygulama dışında değiştirilmiş."""
    status, code = 409, "integrity_violation"


class RateLimited(AppError):
    status, code = 429, "rate_limited"


# ------------------------------------------------------------------ sayılar
ZERO = Decimal("0")
QTY_PLACES = 6
COST_PLACES = 6
MONEY_PLACES = 4


def D(value, field: str = "değer") -> Decimal:
    if isinstance(value, bool) or value is None or value == "":
        raise ValidationError(f"{field}: sayısal değer gerekli")
    try:
        d = Decimal(str(value).strip().replace(",", "."))
    except (InvalidOperation, ValueError):
        raise ValidationError(f"{field}: geçersiz sayı") from None
    if not d.is_finite():
        raise ValidationError(f"{field}: geçersiz sayı")
    if abs(d) > Decimal("1e12"):
        raise ValidationError(f"{field}: değer çok büyük")
    return d


def q(x: Decimal, places: int) -> Decimal:
    return x.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


def fmt(x: Decimal, places: int) -> str:
    return format(q(x, places), "f")


def dec(row_value) -> Decimal:
    """Veritabanındaki TEXT sayıyı Decimal'e çevirir."""
    return Decimal(row_value) if row_value not in (None, "") else ZERO


def num(x: Decimal) -> str:
    """Okunabilir çıktı: gereksiz sıfırları at."""
    s = format(x.normalize(), "f")
    return s


# ---------------------------------------------------------------- doğrulama
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_date(s, field="tarih") -> str:
    s = str(s or "").strip()
    if not _DATE_RE.match(s):
        raise ValidationError(f"{field}: YYYY-AA-GG biçiminde olmalı")
    try:
        date.fromisoformat(s)
    except ValueError:
        raise ValidationError(f"{field}: geçersiz tarih") from None
    return s


def text(value, field: str, min_len=1, max_len=120, required=True) -> str:
    s = "" if value is None else str(value).strip()
    if not s and not required:
        return ""
    if len(s) < min_len or len(s) > max_len:
        raise ValidationError(f"{field}: {min_len}-{max_len} karakter olmalı")
    if any(ord(c) < 32 for c in s):
        raise ValidationError(f"{field}: geçersiz karakter")
    return s


def positive(value, field: str) -> Decimal:
    d = D(value, field)
    if d <= 0:
        raise ValidationError(f"{field}: sıfırdan büyük olmalı")
    return d


def non_negative(value, field: str) -> Decimal:
    d = D(value, field)
    if d < 0:
        raise ValidationError(f"{field}: negatif olamaz")
    return d
