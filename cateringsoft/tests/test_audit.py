import sqlite3

from cateringsoft import audit as audit_mod
from cateringsoft import integrity
from cateringsoft.db import Actor
from cateringsoft.services import invoices, materials
from cateringsoft.util import IntegrityViolation
from tests.helpers import AppTestCase

ACTOR = Actor(1, "admin", "admin", "127.0.0.1")


class AuditTests(AppTestCase):
    def setUp(self):
        super().setUp()
        self.t = self.make_tenant()
        with self.t.tx(ACTOR) as tx:
            self.m = materials.create_material(tx, {"code": "UN", "name": "Un", "base_unit": "kg"})
            self.s = materials.create_supplier(tx, {"name": "Toptan"})
            invoices.create_invoice(tx, {"invoice_no": "F1", "invoice_date": "2026-12-01", "supplier_id": self.s["id"],
                                         "lines": [{"material_id": self.m["id"], "qty": 5, "unit_price": 10}]})

    def check(self):
        return integrity.full_check(self.t, self.mgr.get_anchor(self.t.slug))

    def raw(self, sql, params=(), drop_triggers=False):
        conn = self.t.connect()
        if drop_triggers:
            for tr in ("audit_no_update", "audit_no_delete", "mov_no_update", "mov_no_delete"):
                conn.execute(f"DROP TRIGGER IF EXISTS {tr}")
        conn.execute(sql, params)
        conn.close()

    def test_clean_database_verifies(self):
        r = self.check()
        self.assertTrue(r["ok"], r)
        self.assertGreater(r["audit"]["entries"], 3)

    def test_audit_triggers_block_update_and_delete(self):
        for sql in ("UPDATE audit_log SET username='x'", "DELETE FROM audit_log"):
            with self.assertRaises(sqlite3.DatabaseError):
                self.raw(sql)
        self.assertTrue(self.check()["ok"])

    def test_modified_audit_entry_detected(self):
        self.raw("UPDATE audit_log SET details='{\"hacked\":1}' WHERE id=3", drop_triggers=True)
        r = self.check()
        self.assertFalse(r["ok"])
        self.assertTrue(any(i["id"] == 3 for i in r["audit"]["issues"]))

    def test_deleted_middle_entry_detected(self):
        self.raw("DELETE FROM audit_log WHERE id=3", drop_triggers=True)
        self.assertFalse(self.check()["audit"]["ok"])

    def test_truncated_tail_detected_by_anchor(self):
        """Son kayıtları silmek zinciri bozmaz; ama master'daki çapa yakalar."""
        n = self.check()["audit"]["entries"]
        self.raw("DELETE FROM audit_log WHERE id>?", (n - 2,), drop_triggers=True)
        r = self.check()
        self.assertFalse(r["audit"]["ok"])
        self.assertTrue(any("kuyruğu" in i["problem"] or "Çapa" in i["problem"] for i in r["audit"]["issues"]))

    def test_tampered_stock_quantity_detected(self):
        self.raw("UPDATE materials SET stock_qty='9999' WHERE id=?", (self.m["id"],))
        r = self.check()
        self.assertFalse(r["ok"])
        self.assertEqual(r["data_issues"][0]["table"], "materials")
        self.assertIn("değiştirilmiş", r["data_issues"][0]["problem"])

    def test_tampered_invoice_total_detected(self):
        self.raw("UPDATE invoices SET grand_total='1' WHERE id=1")
        self.assertFalse(self.check()["ok"])

    def test_privilege_escalation_detected(self):
        with self.t.tx(ACTOR) as tx:
            from cateringsoft.services import users
            uid = users.create_user(tx, self.settings, "ali", "Gizli!Parola9", "kitchen")
        self.raw("UPDATE users SET role='admin' WHERE id=?", (uid,))
        r = self.check()
        self.assertTrue(any(i["table"] == "users" for i in r["data_issues"]))
        # ayrıca bu kullanıcı artık giriş yapamaz / istek yapamaz
        from cateringsoft import auth
        with self.assertRaises(IntegrityViolation):
            auth.login(self.app, "alfa", "ali", "Gizli!Parola9", "1.1.1.1")

    def test_inserted_and_deleted_rows_detected(self):
        self.raw("INSERT INTO materials(code,name,base_unit,stock_qty,created_at) VALUES('EVIL','Sahte','kg','500','x')")
        r = self.check()
        self.assertTrue(any("mühürsüz" in i["problem"] for i in r["data_issues"]))
        conn = self.t.connect(); conn.execute("DELETE FROM materials WHERE code='EVIL'")
        conn.execute("PRAGMA foreign_keys=OFF"); conn.execute("DELETE FROM companies"); conn.close()
        self.assertTrue(any("silinmiş" in i["problem"] for i in self.check()["data_issues"]))

    def test_app_refuses_to_operate_on_tampered_row(self):
        self.raw("UPDATE materials SET stock_qty='9999' WHERE id=?", (self.m["id"],))
        with self.assertRaises(IntegrityViolation):
            with self.t.tx(ACTOR) as tx:
                invoices.create_invoice(tx, {"invoice_no": "F2", "invoice_date": "2026-12-02", "supplier_id": self.s["id"],
                                             "lines": [{"material_id": self.m["id"], "qty": 1, "unit_price": 1}]})
        with self.t.reader(ACTOR) as tx:     # işlem geri alındı
            self.assertEqual(tx.one("SELECT COUNT(*) n FROM invoices")["n"], 1)

    def test_chain_links_every_entry(self):
        conn = self.t.connect()
        rows = conn.execute("SELECT prev_hash, hash FROM audit_log ORDER BY id").fetchall()
        conn.close()
        self.assertEqual(rows[0]["prev_hash"], audit_mod.GENESIS)
        for a, b in zip(rows, rows[1:]):
            self.assertEqual(b["prev_hash"], a["hash"])

    def test_failed_transaction_leaves_no_audit_entry(self):
        before = self.check()["audit"]["entries"]
        try:
            with self.t.tx(ACTOR) as tx:
                tx.audit("SHOULD_ROLL_BACK")
                raise RuntimeError("boom")
        except RuntimeError:
            pass
        self.assertEqual(self.check()["audit"]["entries"], before)
        self.assertTrue(self.check()["ok"])

    def test_watcher_raises_alarm_once(self):
        self.assertEqual(self.app.check_integrity()["alfa"]["ok"], True)
        self.raw("UPDATE materials SET stock_qty='5555' WHERE id=?", (self.m["id"],))
        self.app.check_integrity()
        self.assertIn("alfa", self.app.alarms)
        self.app.check_integrity()           # ikinci tarama yeni alarm kaydı üretmemeli
        ev = [e for e in self.mgr.events() if e["kind"] == "INTEGRITY_ALARM"]
        self.assertEqual(len(ev), 1)
        with self.t.reader(ACTOR) as tx:
            n = tx.one("SELECT COUNT(*) n FROM audit_log WHERE action='INTEGRITY_ALARM'")["n"]
        self.assertEqual(n, 1)
