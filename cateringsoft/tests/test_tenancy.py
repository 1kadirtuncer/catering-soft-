import os
import sqlite3

from cateringsoft.db import Actor
from tests.helpers import PW_A, PW_B, AppTestCase, Client


class TenantIsolationTests(AppTestCase):
    def setUp(self):
        super().setUp()
        self.make_tenant("alfa", "Alfa", PW_A)
        self.make_tenant("beta", "Beta", PW_B)
        self.a = self.admin_client("alfa", PW_A)
        self.b = self.admin_client("beta", PW_B, ip="10.0.0.2")
        st, m = self.a.post("/api/materials", {"code": "A-SECRET", "name": "Alfa Gizli Malzeme", "base_unit": "kg", "barcode": "4006381333931"})
        self.assertEqual(st, 201, m)
        self.a_mid = m["id"]
        st, s = self.a.post("/api/suppliers", {"name": "Alfa Tedarikçi"})
        self.assertEqual(st, 201)

    def test_separate_database_files(self):
        files = sorted(os.listdir(self.settings.tenants_dir))
        self.assertIn("alfa.db", files)
        self.assertIn("beta.db", files)
        conn = sqlite3.connect(self.settings.tenants_dir / "beta.db")
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM materials").fetchone()[0], 0)
        conn.close()
        conn = sqlite3.connect(self.settings.tenants_dir / "alfa.db")
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM materials").fetchone()[0], 1)
        conn.close()

    def test_b_cannot_list_a_data(self):
        st, d = self.b.get("/api/materials")
        self.assertEqual((st, d["items"]), (200, []))
        st, d = self.b.get("/api/suppliers")
        self.assertEqual(d["items"], [])
        self.assertEqual(self.b.get("/api/stock")[1]["items"], [])

    def test_b_cannot_access_a_by_id(self):
        # aynı numaralı kayıt B'de yok -> 404, A'nın verisi sızmaz
        st, d = self.b.get(f"/api/materials/{self.a_mid}")
        self.assertEqual(st, 404)
        st, _ = self.b.put(f"/api/materials/{self.a_mid}", {"name": "Hacklendi"})
        self.assertEqual(st, 404)
        self.assertEqual(self.a.get(f"/api/materials/{self.a_mid}")[1]["name"], "Alfa Gizli Malzeme")

    def test_b_cannot_find_a_barcode(self):
        st, d = self.b.post("/api/barcode/scan", {"barcode": "4006381333931"})
        self.assertTrue(d["valid"])
        self.assertIsNone(d["material"])
        st, d = self.a.post("/api/barcode/scan", {"barcode": "4006381333931"})
        self.assertEqual(d["material"]["name"], "Alfa Gizli Malzeme")

    def test_tenant_in_request_is_ignored(self):
        """İstemci tenant parametresi/başlığı yollasa bile oturumdaki şirket kullanılır."""
        st, d = self.b.get("/api/materials?tenant=alfa", headers={"x-tenant": "alfa"})
        self.assertEqual(d["items"], [])
        st, d = self.b.get("/api/me")
        self.assertEqual(d["tenant"]["slug"], "beta")

    def test_audit_logs_are_separate(self):
        a = self.a.get("/api/audit?limit=200")[1]
        b = self.b.get("/api/audit?limit=200")[1]
        self.assertTrue(any(e["action"] == "MATERIAL_CREATE" for e in a["items"]))
        self.assertFalse(any(e["action"] == "MATERIAL_CREATE" for e in b["items"]))

    def test_same_username_in_two_tenants_do_not_collide(self):
        # ikisinde de 'admin' var; parolalar farklı, çapraz giriş olmamalı
        c = Client(self.app, "10.0.0.9")
        self.assertEqual(c.login("alfa", "admin", PW_B)[0], 401)
        self.assertEqual(c.login("beta", "admin", PW_A)[0], 401)

    def test_session_cannot_be_moved_between_tenants(self):
        """A'nın çerezi B'nin kullanıcı kimliğiyle eşleşse bile B verisine ulaşamaz."""
        c = Client(self.app, "10.0.0.3")
        c.cookie, c.csrf = self.a.cookie, self.a.csrf
        self.assertEqual(c.get("/api/me")[1]["tenant"]["slug"], "alfa")

    def test_path_traversal_in_tenant_code(self):
        c = Client(self.app, "10.0.0.4")
        for evil in ("../alfa", "alfa/../beta", "alfa.db", "ALFA\x00", "a" * 80):
            self.assertEqual(c.login(evil, "admin", PW_A)[0], 401, evil)

    def test_invoice_cannot_use_other_tenant_supplier(self):
        st, d = self.b.post("/api/invoices", {"invoice_no": "X", "invoice_date": "2026-12-01", "supplier_id": 1,
                                              "lines": [{"material_id": 1, "qty": 1, "unit_price": 1}]})
        self.assertEqual(st, 404)
