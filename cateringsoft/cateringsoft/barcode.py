"""Barkod: EAN-13 doğrulama/üretme ve okuyucu girdisi normalizasyonu.

USB/Bluetooth barkod okuyucular çoğunlukla "klavye" gibi davranır: rakamları hızla yazıp
Enter gönderir. Bu yüzden hem fiziksel okuyucu hem de elle giriş aynı fonksiyondan geçer.
"""
from __future__ import annotations

import random
import re

from .util import ValidationError


def check_digit(first12: str) -> int:
    if not re.fullmatch(r"\d{12}", first12):
        raise ValidationError("EAN-13 için ilk 12 hane rakam olmalı")
    total = sum(int(c) * (3 if i % 2 else 1) for i, c in enumerate(first12))
    return (10 - total % 10) % 10


def normalize(raw) -> str:
    """Okuyucunun eklediği CR/LF/TAB/boşlukları temizler."""
    return re.sub(r"[\s\x00-\x1f]", "", str(raw or ""))


def is_valid_ean13(code: str) -> bool:
    return bool(re.fullmatch(r"\d{13}", code)) and check_digit(code[:12]) == int(code[12])


def validate(raw) -> str:
    code = normalize(raw)
    if not re.fullmatch(r"\d{13}", code):
        raise ValidationError("Barkod 13 haneli rakam olmalı (EAN-13)")
    exp = check_digit(code[:12])
    if exp != int(code[12]):
        raise ValidationError(f"Geçersiz EAN-13 kontrol hanesi (beklenen: {exp})")
    return code


def generate(prefix: str = "869", rng: random.Random | None = None) -> str:
    """Geçerli rastgele EAN-13 (varsayılan 869 = Türkiye öneki) — simülasyon için."""
    rng = rng or random.SystemRandom()
    body = prefix + "".join(str(rng.randrange(10)) for _ in range(12 - len(prefix)))
    return body + str(check_digit(body))
