from decimal import Decimal

from cateringsoft.db import Actor
from cateringsoft.services import invoices, materials, production, recipes, stock
from cateringsoft.util import Conflict, NotFound, ShortageError, ValidationError
from tests.helpers import AppTestCase

ACTOR = Actor(1, "admin", "admin", "127.0.0.1")


class InventoryTests(AppTestCase):
    def setUp(self):
        super().setUp()
        self.t = self.make_tenant()
        with self.t.tx(ACTOR) as tx:
            self.un = materials.create_material(tx, {"code": "UN", "name": "Un", "base_unit": "kg",
                                                     "units": [{"unit": "cuval", "factor": 25}]})
            self.sut = materials.create_material(tx, {"code": "SUT", "name": "Süt", "base_unit": "lt"})
            self.yag = materials.create_material(tx, {"code": "YAG", "name": "Yağ", "base_unit": "adet",
                                                      "units": [{"unit": "koli", "factor": 12}]})
            self.sup = materials.create_supplier(tx, {"name": "Toptan A"})

    def inv(self, no, lines, date="2026-12-01", **kw):
        with self.t.tx(ACTOR) as tx:
            return invoices.create_invoice(tx, {"invoice_no": no, "invoice_date": date,
                                                "supplier_id": self.sup["id"], "lines": lines, **kw})

    def mat(self, mid):
        with self.t.reader(ACTOR) as tx:
            return materials.get_material(tx, mid)

    # ---- fatura -> stok artışı
    def test_invoice_increases_stock_with_unit_conversion(self):
        self.inv("F1", [{"material_id": self.un["id"], "qty": 2, "unit": "cuval", "unit_price": 500, "vat_rate": 1}])
        m = self.mat(self.un["id"])
        self.assertEqual(Decimal(m["stock_qty"]), 50)                 # 2 çuval * 25 kg
        self.assertEqual(Decimal(m["avg_cost"]), 20)                  # 500/25
    
    def test_totals_and_vat(self):
        inv = self.inv("F2", [{"material_id": self.un["id"], "qty": 10, "unit": "kg", "unit_price": "12.50", "vat_rate": 10}])
        self.assertEqual(Decimal(inv["net_total"]), Decimal("125"))
        self.assertEqual(Decimal(inv["vat_total"]), Decimal("12.5"))
        self.assertEqual(Decimal(inv["grand_total"]), Decimal("137.5"))

    def test_weighted_average_cost(self):
        self.inv("F1", [{"material_id": self.un["id"], "qty": 10, "unit": "kg", "unit_price": 10}])
        self.inv("F2", [{"material_id": self.un["id"], "qty": 30, "unit": "kg", "unit_price": 20}])
        m = self.mat(self.un["id"])
        self.assertEqual(Decimal(m["stock_qty"]), 40)
        self.assertEqual(Decimal(m["avg_cost"]), Decimal("17.5"))     # (100+600)/40

    def test_invoice_by_barcode(self):
        with self.t.tx(ACTOR) as tx:
            m = materials.create_material(tx, {"code": "B1", "name": "Barkodlu", "base_unit": "adet", "barcode": "4006381333931"})
        self.inv("F9", [{"barcode": "4006381333931", "qty": 5, "unit_price": 3}])
        self.assertEqual(Decimal(self.mat(m["id"])["stock_qty"]), 5)

    def test_duplicate_invoice_number_rejected(self):
        line = [{"material_id": self.un["id"], "qty": 1, "unit": "kg", "unit_price": 1}]
        self.inv("DUP", line)
        with self.assertRaises(Conflict):
            self.inv("DUP", line)
        self.assertEqual(Decimal(self.mat(self.un["id"])["stock_qty"]), 1)       # ikinci kez eklenmedi

    def test_invalid_invoice_is_atomic(self):
        """İkinci satır geçersiz -> birinci satırın stoğu da işlenmemeli."""
        with self.assertRaises(ValidationError):
            self.inv("BAD", [{"material_id": self.un["id"], "qty": 5, "unit": "kg", "unit_price": 1},
                             {"material_id": self.sut["id"], "qty": 5, "unit": "kg", "unit_price": 1}])   # lt malzemesine kg
        self.assertEqual(Decimal(self.mat(self.un["id"])["stock_qty"]), 0)
        with self.t.reader(ACTOR) as tx:
            self.assertEqual(tx.one("SELECT COUNT(*) n FROM invoices")["n"], 0)

    def test_invoice_validation(self):
        base = {"material_id": self.un["id"], "qty": 1, "unit": "kg", "unit_price": 1}
        for bad_lines in ([], [{**base, "qty": 0}], [{**base, "qty": -2}], [{**base, "unit_price": -1}],
                          [{**base, "vat_rate": 150}], [{**base, "unit": "koli"}]):
            with self.assertRaises(ValidationError, msg=str(bad_lines)):
                self.inv("V", bad_lines)
        with self.assertRaises(ValidationError):
            self.inv("V", [base], date="2026-13-45")
        with self.assertRaises(ValidationError):
            self.inv("V", [{"barcode": "4006381333932", "qty": 1, "unit_price": 1}])

    def test_cancel_invoice_reverses_stock(self):
        inv = self.inv("C1", [{"material_id": self.un["id"], "qty": 10, "unit": "kg", "unit_price": 5}])
        with self.t.tx(ACTOR) as tx:
            invoices.cancel_invoice(tx, inv["id"], "hatalı giriş")
        self.assertEqual(Decimal(self.mat(self.un["id"])["stock_qty"]), 0)
        with self.t.tx(ACTOR) as tx, self.assertRaises(Conflict):
            invoices.cancel_invoice(tx, inv["id"], "tekrar")

    def test_cancel_blocked_when_stock_already_used(self):
        inv = self.inv("C2", [{"material_id": self.un["id"], "qty": 10, "unit": "kg", "unit_price": 5}])
        with self.t.tx(ACTOR) as tx:
            stock.adjust(tx, {"material_id": self.un["id"], "new_qty": 3, "reason": "sayım"})
        with self.assertRaises(ShortageError):
            with self.t.tx(ACTOR) as tx:
                invoices.cancel_invoice(tx, inv["id"], "iptal")
        self.assertEqual(self.get_inv_status(inv["id"]), "posted")

    def get_inv_status(self, iid):
        with self.t.reader(ACTOR) as tx:
            return tx.one("SELECT status FROM invoices WHERE id=?", (iid,))["status"]

    # ---- reçete & maliyet
    def make_recipe(self, **kw):
        with self.t.tx(ACTOR) as tx:
            return recipes.create_recipe(tx, {"name": "Kek", "yield_portions": 10, "sale_price": 20, "items": [
                {"material_id": self.un["id"], "qty": 2, "unit": "kg", "waste_pct": 10},
                {"material_id": self.sut["id"], "qty": 500, "unit": "ml"}], **kw})

    def test_recipe_cost_per_portion(self):
        self.inv("F1", [{"material_id": self.un["id"], "qty": 10, "unit": "kg", "unit_price": 20},       # 20 TL/kg
                        {"material_id": self.sut["id"], "qty": 20, "unit": "lt", "unit_price": 30}])    # 30 TL/lt
        r = self.make_recipe()
        # un: 2 kg * 1.10 * 20 = 44 ; süt: 0.5 lt * 30 = 15 ; toplam 59 ; porsiyon 5.9
        self.assertEqual(Decimal(r["total_cost"]), Decimal("59"))
        self.assertEqual(Decimal(r["cost_per_portion"]), Decimal("5.9"))
        self.assertEqual(Decimal(r["food_cost_pct"]), Decimal("29.50"))

    def test_recipe_rejects_duplicate_material_and_bad_waste(self):
        with self.t.tx(ACTOR) as tx, self.assertRaises(ValidationError):
            recipes.create_recipe(tx, {"name": "X", "yield_portions": 1, "items": [
                {"material_id": self.un["id"], "qty": 1}, {"material_id": self.un["id"], "qty": 2}]})
        with self.t.tx(ACTOR) as tx, self.assertRaises(ValidationError):
            recipes.create_recipe(tx, {"name": "Y", "yield_portions": 0, "items": [{"material_id": self.un["id"], "qty": 1}]})
        with self.t.tx(ACTOR) as tx, self.assertRaises(ValidationError):
            recipes.create_recipe(tx, {"name": "Z", "yield_portions": 1, "items": [{"material_id": self.un["id"], "qty": 1, "waste_pct": 100}]})

    # ---- üretim
    def produce(self, portions, rid):
        with self.t.tx(ACTOR) as tx:
            return production.produce(tx, {"recipe_id": rid, "portions": portions, "production_date": "2026-12-05"})

    def test_production_deducts_by_recipe_ratio(self):
        self.inv("F1", [{"material_id": self.un["id"], "qty": 10, "unit": "kg", "unit_price": 20},
                        {"material_id": self.sut["id"], "qty": 20, "unit": "lt", "unit_price": 30}])
        r = self.make_recipe()                       # 10 porsiyon: 2 kg un (+%10 fire), 0.5 lt süt
        o = self.produce(30, r["id"])                # 3 kat
        self.assertEqual(Decimal(self.mat(self.un["id"])["stock_qty"]), Decimal("10") - Decimal("6.6"))
        self.assertEqual(Decimal(self.mat(self.sut["id"])["stock_qty"]), Decimal("20") - Decimal("1.5"))
        self.assertEqual(Decimal(o["total_cost"]), Decimal("177"))             # 59 * 3
        self.assertEqual(Decimal(o["unit_cost"]), Decimal("5.9"))

    def test_production_shortage_is_all_or_nothing(self):
        self.inv("F1", [{"material_id": self.un["id"], "qty": 10, "unit": "kg", "unit_price": 20},
                        {"material_id": self.sut["id"], "qty": 1, "unit": "lt", "unit_price": 30}])
        r = self.make_recipe()
        with self.assertRaises(ShortageError) as cm:
            self.produce(100, r["id"])               # süt 5 lt gerekir, 1 lt var; un 22 kg gerekir, 10 var
        names = {s["name"] for s in cm.exception.extra["shortages"]}
        self.assertEqual(names, {"Un", "Süt"})        # tüm eksikler raporlanır
        self.assertEqual(Decimal(self.mat(self.un["id"])["stock_qty"]), 10)     # hiçbiri düşmedi
        self.assertEqual(Decimal(self.mat(self.sut["id"])["stock_qty"]), 1)

    def test_production_exact_stock_then_empty(self):
        self.inv("F1", [{"material_id": self.un["id"], "qty": 2.2, "unit": "kg", "unit_price": 20},
                        {"material_id": self.sut["id"], "qty": 0.5, "unit": "lt", "unit_price": 30}])
        r = self.make_recipe()
        self.produce(10, r["id"])
        self.assertEqual(Decimal(self.mat(self.un["id"])["stock_qty"]), 0)
        with self.assertRaises(ShortageError):
            self.produce(1, r["id"])

    def test_stock_never_negative_and_movements_are_logged(self):
        self.inv("F1", [{"material_id": self.un["id"], "qty": 5, "unit": "kg", "unit_price": 1}])
        with self.t.tx(ACTOR) as tx, self.assertRaises(ShortageError):
            stock.move(tx, self.un["id"], Decimal("-6"), "adjustment")
        with self.t.reader(ACTOR) as tx:
            mv = stock.list_movements(tx, self.un["id"])
        self.assertEqual(len(mv), 1)
        self.assertEqual(mv[0]["kind"], "purchase")

    def test_movements_are_append_only(self):
        self.inv("F1", [{"material_id": self.un["id"], "qty": 5, "unit": "kg", "unit_price": 1}])
        import sqlite3
        conn = self.t.connect()
        with self.assertRaises(sqlite3.DatabaseError):
            conn.execute("UPDATE stock_movements SET qty_delta='999'")
        with self.assertRaises(sqlite3.DatabaseError):
            conn.execute("DELETE FROM stock_movements")
        conn.close()

    def test_material_constraints(self):
        with self.t.tx(ACTOR) as tx, self.assertRaises(Conflict):
            materials.create_material(tx, {"code": "UN", "name": "Başka", "base_unit": "kg"})
        with self.t.tx(ACTOR) as tx, self.assertRaises(ValidationError):
            materials.create_material(tx, {"code": "Z", "name": "Zzz", "base_unit": "litre"})
        with self.t.tx(ACTOR) as tx, self.assertRaises(ValidationError):
            materials.create_material(tx, {"code": "Z", "name": "Zzz", "base_unit": "kg", "barcode": "1234567890123"})
        with self.t.tx(ACTOR) as tx:
            materials.create_material(tx, {"code": "Y1", "name": "Y1x", "base_unit": "kg", "barcode": "4006381333931"})
        with self.t.tx(ACTOR) as tx, self.assertRaises(Conflict):
            materials.create_material(tx, {"code": "Y2", "name": "Y2x", "base_unit": "kg", "barcode": "4006381333931"})
