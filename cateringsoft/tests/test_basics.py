import random
import unittest

from cateringsoft import barcode, security, units
from cateringsoft.util import D, ValidationError, RateLimited
from decimal import Decimal


class BarcodeTests(unittest.TestCase):
    def test_known_valid_codes(self):
        for code in ("4006381333931", "5901234123457"):
            self.assertTrue(barcode.is_valid_ean13(code), code)

    def test_check_digit(self):
        self.assertEqual(barcode.check_digit("400638133393"), 1)
        self.assertEqual(barcode.check_digit("590123412345"), 7)

    def test_invalid_codes(self):
        self.assertFalse(barcode.is_valid_ean13("4006381333932"))      # yanlış kontrol hanesi
        self.assertFalse(barcode.is_valid_ean13("400638133393"))       # 12 hane
        self.assertFalse(barcode.is_valid_ean13("40063813339A1"))
        with self.assertRaises(ValidationError):
            barcode.validate("4006381333932")

    def test_scanner_suffix_is_stripped(self):
        self.assertEqual(barcode.validate("4006381333931\r\n"), "4006381333931")

    def test_generate_is_valid(self):
        rng = random.Random(1)
        for _ in range(200):
            self.assertTrue(barcode.is_valid_ean13(barcode.generate(rng=rng)))


class UnitTests(unittest.TestCase):
    mat = {"id": 1, "name": "Mercimek", "base_unit": "kg"}

    def test_standard_and_custom(self):
        self.assertEqual(units.factor(self.mat, {}, "g"), Decimal("0.001"))
        self.assertEqual(units.factor(self.mat, {"koli": Decimal(10)}, "koli"), 10)
        self.assertEqual(units.factor(self.mat, {}, "kg"), 1)

    def test_incompatible_unit_rejected(self):
        with self.assertRaises(ValidationError):
            units.factor(self.mat, {}, "ml")          # kg malzemesine lt birimi
        with self.assertRaises(ValidationError):
            units.factor(self.mat, {}, "koli")        # tanımsız özel birim

    def test_bad_unit_name(self):
        with self.assertRaises(ValidationError):
            units.normalize("kg; drop")


class PasswordTests(unittest.TestCase):
    def test_hash_verify(self):
        h = security.hash_password("Abc!defgh12", n=2 ** 10)
        self.assertTrue(h.startswith("scrypt$1024$8$1$"))
        self.assertTrue(security.verify_password("Abc!defgh12", h))
        self.assertFalse(security.verify_password("Abc!defgh13", h))
        self.assertNotEqual(h, security.hash_password("Abc!defgh12", n=2 ** 10))   # tuzlu

    def test_verify_garbage(self):
        self.assertFalse(security.verify_password("x", "garbage"))
        self.assertFalse(security.verify_password("x", "scrypt$99999999$8$1$AA==$AA=="))

    def test_policy(self):
        security.validate_password_policy("Gizli!Parola9", "ali")
        for bad in ("kisa1!A", "tamamenkucukharf1!", "TAMAMENBUYUK1!", "BuyukKucuk!!!", "BuyukKucuk1234", "Ali!Parola999"):
            with self.assertRaises(ValidationError, msg=bad):
                security.validate_password_policy(bad, "ali")


class RateLimiterTests(unittest.TestCase):
    def test_sliding_window(self):
        from cateringsoft import util
        t = [1000.0]
        orig = util.now
        util.now = lambda: t[0]
        try:
            rl = security.RateLimiter()
            for _ in range(3):
                rl.hit("ip1", 3, 10)
            with self.assertRaises(RateLimited):
                rl.hit("ip1", 3, 10)
            rl.hit("ip2", 3, 10)                     # başka IP etkilenmez
            t[0] += 11
            rl.hit("ip1", 3, 10)                     # pencere geçti
        finally:
            util.now = orig


class DecimalTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(D("1,5"), Decimal("1.5"))
        for bad in ("abc", "NaN", "Infinity", None, "", True):
            with self.assertRaises(ValidationError):
                D(bad)


class ConfigTests(unittest.TestCase):
    def test_settings_from_config_json_and_override(self):
        import json
        import tempfile
        from pathlib import Path
        from cateringsoft.config import Settings

        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "settings.json"
            cfg.write_text(json.dumps({
                "_aciklama": "test",
                "home": str(Path(tmp) / "custom_data"),
                "port": 9123,
                "max_failed_logins": 3,
            }), encoding="utf-8")
            s = Settings.from_config(config_path=cfg)
            self.assertEqual(s.port, 9123)
            self.assertEqual(s.max_failed_logins, 3)
            self.assertEqual(s.home, Path(tmp) / "custom_data")
            s2 = Settings.from_config(config_path=cfg, home=Path(tmp) / "override_data")
            self.assertEqual(s2.home, Path(tmp) / "override_data")


if __name__ == "__main__":
    unittest.main()
