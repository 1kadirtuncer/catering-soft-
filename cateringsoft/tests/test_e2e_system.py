"""Uçtan uca (E2E) sistem testi, 6 rol × tüm modüller RBAC matrisi ve çoklu firma (multi-tenant) izolasyon doğrulaması."""
from __future__ import annotations

import os
import sqlite3
from decimal import Decimal

from cateringsoft import barcode, integrity
from tests.helpers import PW_A, PW_B, AppTestCase, Client


def _ean(n: int) -> str:
    body = f"869111222{n:03d}"
    return body + str(barcode.check_digit(body))


class EndToEndSystemRbacAndIsolationTests(AppTestCase):
    def setUp(self):
        super().setUp()
        self.ta = self.make_tenant("firma_a", "Firma A Catering A.Ş.", PW_A)
        self.tb = self.make_tenant("firma_b", "Firma B Yemek Ltd.", PW_B)
        self.admin_a = self.admin_client("firma_a", PW_A, ip="10.20.0.1")
        self.admin_b = self.admin_client("firma_b", PW_B, ip="10.30.0.1")

        # Firma A içinde tüm rolleri aç
        self.roles_a: dict[str, Client] = {"admin": self.admin_a}
        for idx, role in enumerate(("operations", "purchasing", "kitchen", "warehouse", "auditor"), 2):
            uname = f"u_{role}"
            pw = f"Rol!Parola2026_{idx}"
            st, u = self.admin_a.post("/api/users", {
                "username": uname, "full_name": role.capitalize(), "role": role, "password": pw,
            })
            self.assertEqual(st, 201, u)
            cl = Client(self.app, f"10.20.0.{idx}")
            st, _ = cl.login("firma_a", uname, pw)
            self.assertEqual(st, 200)
            self.roles_a[role] = cl

    # =========================================================================
    # 1) UÇTAN UCA (E2E) İŞ AKIŞI VE KRİPTOGRAFİK BÜTÜNLÜK TESTİ
    # =========================================================================
    def test_full_catering_lifecycle_across_roles_end_to_end(self):
        pur = self.roles_a["purchasing"]
        kit = self.roles_a["kitchen"]
        ops = self.roles_a["operations"]
        wh = self.roles_a["warehouse"]
        aud = self.roles_a["auditor"]

        # 1. Satın alma: kategoriler, özel birim, tedarikçi firma ve gıda + sarf/ambalaj ürünlerini açar
        st, cat_gida = pur.post("/api/categories", {"code": "KAT-G1", "name": "Tahıl & Bakliyat"})
        self.assertEqual(st, 201)
        st, cat_amb = pur.post("/api/categories", {"code": "KAT-A1", "name": "Tek Kullanımlık Ambalaj"})
        self.assertEqual(st, 201)

        st, sup = pur.post("/api/companies", {
            "code": "TED-01", "name": "Ege Toptan Gıda & Ambalaj", "company_type": "supplier", "tax_no": "1112223334",
        })
        self.assertEqual(st, 201)

        bc_pirinc = _ean(1)
        bc_kap = _ean(2)
        bc_set = _ean(3)
        st, pirinc = pur.post("/api/products", {
            "code": "URN-PIR", "name": "Osmancık Pirinç", "item_type": "food",
            "category_id": cat_gida["id"], "base_unit": "kg", "barcode": bc_pirinc,
            "critical_stock": 20, "units": [{"unit": "cuval", "factor": 25}],
        })
        self.assertEqual(st, 201, pirinc)
        st, kap = pur.post("/api/products", {
            "code": "URN-KAP", "name": "Sızdırmaz Yemek Kabı", "item_type": "packaging",
            "category_id": cat_amb["id"], "base_unit": "adet", "barcode": bc_kap,
            "critical_stock": 150, "units": [{"unit": "koli", "factor": 200}],
        })
        self.assertEqual(st, 201, kap)
        st, servis_set = pur.post("/api/products", {
            "code": "URN-SET", "name": "Çatal-Kaşık-Peçete Seti", "item_type": "consumable",
            "category_id": cat_amb["id"], "base_unit": "adet", "barcode": bc_set,
            "critical_stock": 150, "units": [{"unit": "paket", "factor": 100}],
        })
        self.assertEqual(st, 201, servis_set)

        # Stok girişi öncesi 3 ürün de kritik stokta (tükendi) olmalı
        self.assertEqual(pur.get("/api/stock/critical")[1]["critical_count"], 3)
        self.assertEqual(pur.get("/api/stock/consumables?critical=1")[1]["critical_count"], 2)

        # 2. Satın alma: gıda alış faturası + GİB UBL-TR XML e-Fatura ile sarf/ambalaj girişi yapar
        st, inv_food = pur.post("/api/invoices", {
            "doc_type": "invoice", "invoice_no": "EGE-2026-01", "invoice_date": "2026-12-01",
            "company_id": sup["id"],
            "lines": [{"barcode": bc_pirinc, "qty": 4, "unit": "cuval", "unit_price": 1250, "vat_rate": 1}],  # 100 kg @ 50 TL/kg
        })
        self.assertEqual(st, 201, inv_food)

        xml_sarf = f"""<?xml version="1.0" encoding="UTF-8"?>
        <Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"
                 xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2"
                 xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2">
          <cbc:ID>GIB2026999000111</cbc:ID>
          <cbc:IssueDate>2026-12-02</cbc:IssueDate>
          <cac:AccountingSupplierParty><cac:Party>
            <cac:PartyIdentification><cbc:ID schemeID="VKN">1112223334</cbc:ID></cac:PartyIdentification>
            <cac:PartyName><cbc:Name>Ege Toptan Gıda &amp; Ambalaj</cbc:Name></cac:PartyName>
          </cac:Party></cac:AccountingSupplierParty>
          <cac:InvoiceLine>
            <cbc:ID>1</cbc:ID>
            <cbc:InvoicedQuantity unitCode="BX">2</cbc:InvoicedQuantity>
            <cac:TaxTotal><cac:TaxSubtotal><cbc:Percent>20</cbc:Percent></cac:TaxSubtotal></cac:TaxTotal>
            <cac:Item><cac:SellersItemIdentification><cbc:ID>URN-KAP</cbc:ID></cac:SellersItemIdentification></cac:Item>
            <cac:Price><cbc:PriceAmount currencyID="TRY">800</cbc:PriceAmount></cac:Price>
          </cac:InvoiceLine>
          <cac:InvoiceLine>
            <cbc:ID>2</cbc:ID>
            <cbc:InvoicedQuantity unitCode="PK">3</cbc:InvoicedQuantity>
            <cac:TaxTotal><cac:TaxSubtotal><cbc:Percent>20</cbc:Percent></cac:TaxSubtotal></cac:TaxTotal>
            <cac:Item><cac:StandardItemIdentification><cbc:ID>{bc_set}</cbc:ID></cac:StandardItemIdentification></cac:Item>
            <cac:Price><cbc:PriceAmount currencyID="TRY">300</cbc:PriceAmount></cac:Price>
          </cac:InvoiceLine>
        </Invoice>"""
        st, imp = pur.post("/api/invoices/import", {"xml": xml_sarf})
        self.assertEqual(st, 201, imp)
        self.assertEqual(len(imp["summary"]["resolved_critical"]), 2)
        self.assertEqual(pur.get("/api/stock/critical")[1]["critical_count"], 0)

        # 3. Mutfak şefi: reçete tanımlar (50 porsiyon pilav = 10 kg pirinç -> porsiyon başı 0.2 kg = 10 TL)
        st, rec = kit.post("/api/recipes", {
            "name": "Sade Pilav", "yield_portions": 50, "sale_price": 35,
            "items": [{"product_id": pirinc["id"], "qty": 10, "unit": "kg"}],
        })
        self.assertEqual(st, 201, rec)
        self.assertEqual(Decimal(rec["cost_per_portion"]), Decimal("10"))

        # 4. Etkinlik sorumlusu: müşteri firma açar ve 100 kişilik etkinlik planlar (sevk yetkisi yoktur)
        st, cust = ops.post("/api/companies", {
            "code": "MUS-01", "name": "Zirve Teknoloji A.Ş.", "company_type": "customer", "tax_no": "9998887776",
        })
        self.assertEqual(st, 201, cust)
        st, ev = ops.post("/api/events", {
            "code": "ETK-E2E-1", "name": "Zirve Lansman Yemeği", "event_type": "kurumsal",
            "company_id": cust["id"], "event_date": "2026-12-15", "guest_count": 100,
            "items": [
                {"item_kind": "recipe", "recipe_id": rec["id"], "qty": 100},                 # 20 kg pirinç = 1000 TL
                {"item_kind": "product", "product_id": kap["id"], "qty": 120, "unit": "adet"},       # 120 * 4 TL = 480 TL
                {"item_kind": "product", "product_id": servis_set["id"], "qty": 120, "unit": "adet"},  # 120 * 3 TL = 360 TL
            ],
        })
        self.assertEqual(st, 201, ev)
        self.assertEqual(ev["status"], "planned")

        # 5. Depocu: etkinliği sevk eder, ardından etkinlikten artan 20 kap ve 20 set iadesini alır ve sayım/fire işler
        st, disp = wh.post(f"/api/events/{ev['id']}/dispatch", {"note": "Araç 34ABC12 ile sevk"})
        self.assertEqual(st, 200, disp)
        self.assertEqual(Decimal(disp["total_cost"]), Decimal("1840"))   # 1000 + 480 + 360

        st, ret = wh.post(f"/api/events/{ev['id']}/return", {
            "movement_date": "2026-12-15",
            "lines": [
                {"product_id": kap["id"], "qty": 20, "unit": "adet"},         # -80 TL
                {"product_id": servis_set["id"], "qty": 20, "unit": "adet"},  # -60 TL
            ],
            "note": "Açılmamış paketler döndü",
        })
        self.assertEqual(st, 200, ret)
        self.assertEqual(Decimal(ret["total_cost"]), Decimal("1700"))    # 1000 gıda + 700 sarf/ambalaj

        # Depocu barkod okutur ve sayım düzeltmesi yapar
        st, scan = wh.post("/api/barcode/scan", {"barcode": bc_kap})
        self.assertEqual(st, 200)
        self.assertEqual(Decimal(scan["product"]["stock_qty"]), Decimal("300"))  # 400 - 120 + 20

        # 6. Denetçi (salt okunur): aylık firma tüketim raporunu, denetim zincirini ve veri mühürlerini doğrular
        st, rep = aud.get("/api/reports/monthly-consumption?month=2026-12")
        self.assertEqual(st, 200, rep)
        self.assertEqual(len(rep["rows"]), 1)
        row = rep["rows"][0]
        self.assertEqual(row["company_name"], "Zirve Teknoloji A.Ş.")
        self.assertEqual(Decimal(row["food_net_cost"]), Decimal("1000"))
        self.assertEqual(Decimal(row["sarf_ambalaj_net_cost"]), Decimal("700"))
        self.assertEqual(Decimal(row["net_cost"]), Decimal("1700"))
        self.assertEqual(Decimal(row["cost_per_guest"]), Decimal("17"))

        st, ver = aud.get("/api/audit/verify")
        self.assertEqual(st, 200)
        self.assertTrue(ver["ok"], ver)
        self.assertEqual(ver["data_issues"], [])

    # =========================================================================
    # 2) EKSİKSİZ 6 ROL × TÜM UÇ NOKTALAR RBAC YETKİ MATRİSİ DOĞRULAMASI
    # =========================================================================
    def test_exhaustive_rbac_permission_matrix_for_all_six_roles(self):
        # Hazırlık: admin ile temel kayıtları aç
        _, sup = self.admin_a.post("/api/companies", {"name": "RBAC Tedarik", "company_type": "supplier"})
        _, cus = self.admin_a.post("/api/companies", {"name": "RBAC Müşteri", "company_type": "customer"})
        _, prod = self.admin_a.post("/api/products", {
            "code": "RBAC-P", "name": "RBAC Ürün", "item_type": "packaging", "base_unit": "adet",
            "initial_stock": 100, "initial_cost": 5,
        })
        _, inv = self.admin_a.post("/api/invoices", {
            "invoice_no": "RBAC-F1", "invoice_date": "2026-12-01", "company_id": sup["id"],
            "lines": [{"product_id": prod["id"], "qty": 50, "unit_price": 5}],
        })
        _, ev = self.admin_a.post("/api/events", {
            "name": "RBAC Etkinlik", "company_id": cus["id"], "event_date": "2026-12-10",
            "items": [{"product_id": prod["id"], "qty": 10}],
        })

        # Kimliksiz istemci hiçbir korumalı uç noktaya erişemez (401)
        anon = Client(self.app, "10.20.9.9")
        for ep in ("/api/me", "/api/products", "/api/categories", "/api/units", "/api/companies",
                   "/api/events", "/api/invoices", "/api/stock", "/api/stock/consumables",
                   "/api/stock/movements", "/api/reports/monthly-consumption",
                   "/api/reports/monthly-consumption.csv", "/api/users", "/api/rbac", "/api/audit"):
            self.assertEqual(anon.get(ep)[0], 401, ep)

        # Her rolün okuma/yazma matrisini sistematik doğrula
        expected_get = {
            "/api/products":                    {"admin": 200, "operations": 200, "purchasing": 200, "kitchen": 200, "warehouse": 200, "auditor": 200},
            "/api/companies":                   {"admin": 200, "operations": 200, "purchasing": 200, "kitchen": 403, "warehouse": 200, "auditor": 200},
            "/api/events":                      {"admin": 200, "operations": 200, "purchasing": 200, "kitchen": 200, "warehouse": 200, "auditor": 200},
            "/api/invoices":                    {"admin": 200, "operations": 200, "purchasing": 200, "kitchen": 403, "warehouse": 200, "auditor": 200},
            "/api/stock/consumables":           {"admin": 200, "operations": 200, "purchasing": 200, "kitchen": 200, "warehouse": 200, "auditor": 200},
            "/api/reports/monthly-consumption": {"admin": 200, "operations": 200, "purchasing": 200, "kitchen": 403, "warehouse": 200, "auditor": 200},
            "/api/users":                       {"admin": 200, "operations": 403, "purchasing": 403, "kitchen": 403, "warehouse": 403, "auditor": 403},
            "/api/rbac":                        {"admin": 200, "operations": 403, "purchasing": 403, "kitchen": 403, "warehouse": 403, "auditor": 403},
            "/api/audit":                       {"admin": 200, "operations": 403, "purchasing": 403, "kitchen": 403, "warehouse": 403, "auditor": 200},
            "/api/audit/verify":                {"admin": 200, "operations": 403, "purchasing": 403, "kitchen": 403, "warehouse": 403, "auditor": 200},
        }
        for path, role_map in expected_get.items():
            for role, exp_status in role_map.items():
                st, body = self.roles_a[role].get(path)
                self.assertEqual(st, exp_status, f"GET {path} role={role} got={st} body={body}")

        # Yazma / kritik aksiyon izinleri
        # 1) Ürün oluşturma: yalnız admin & purchasing
        for idx, (role, exp) in enumerate([("admin", 201), ("purchasing", 201), ("operations", 403),
                                           ("kitchen", 403), ("warehouse", 403), ("auditor", 403)]):
            st, _ = self.roles_a[role].post("/api/products", {"code": f"RP-{idx}", "name": f"Ürün {idx}", "base_unit": "adet"})
            self.assertEqual(st, exp, f"POST /api/products role={role}")

        # 2) Doğrudan stok hareketi: yalnız admin, kitchen, warehouse
        for role, exp in (("admin", 201), ("kitchen", 201), ("warehouse", 201),
                          ("operations", 403), ("purchasing", 403), ("auditor", 403)):
            st, _ = self.roles_a[role].post("/api/stock/movements", {
                "kind": "manual_out", "note": "Sarf test", "product_id": prod["id"], "qty": 1,
            })
            self.assertEqual(st, exp, f"POST /api/stock/movements role={role}")

        # 3) Fatura iptali ve etkinlik iptali: yalnız admin
        for role in ("operations", "purchasing", "kitchen", "warehouse", "auditor"):
            self.assertEqual(self.roles_a[role].post(f"/api/invoices/{inv['id']}/cancel", {"reason": "Yetkisiz"})[0], 403, role)
            self.assertEqual(self.roles_a[role].post(f"/api/events/{ev['id']}/cancel", {"reason": "Yetkisiz"})[0], 403, role)

    # =========================================================================
    # 3) ÇOKLU FİRMA (MULTI-TENANT) TAM VERİ VE BÜTÜNLÜK İZOLASYONU
    # =========================================================================
    def test_strict_multi_tenant_isolation_across_all_modules(self):
        # Firma A içinde tüm varlık türlerinden oluştur
        bc_a = _ean(77)
        _, cat_a = self.admin_a.post("/api/categories", {"code": "A-KAT", "name": "Firma A Özel Kategori"})
        _, unit_a = self.admin_a.post("/api/units", {"code": "akoli", "name": "A Özel Koli", "dimension": "package"})
        _, sup_a = self.admin_a.post("/api/companies", {"code": "A-TED", "name": "Firma A Tedarikçisi", "company_type": "supplier", "tax_no": "1010101010"})
        _, cus_a = self.admin_a.post("/api/companies", {"code": "A-MUS", "name": "Firma A Müşterisi", "company_type": "customer"})
        _, prod_a = self.admin_a.post("/api/products", {
            "code": "A-URN", "name": "Firma A Gizli Ambalaj", "item_type": "packaging",
            "category_id": cat_a["id"], "base_unit": "adet", "barcode": bc_a, "critical_stock": 50,
            "units": [{"unit": "akoli", "factor": 100}],
        })
        _, inv_a = self.admin_a.post("/api/invoices", {
            "invoice_no": "A-FAT-01", "invoice_date": "2026-12-01", "company_id": sup_a["id"],
            "lines": [{"product_id": prod_a["id"], "qty": 3, "unit": "akoli", "unit_price": 500, "vat_rate": 20}],
        })
        _, rec_a = self.admin_a.post("/api/recipes", {
            "name": "Firma A Gizli Reçete", "yield_portions": 10,
            "items": [{"product_id": prod_a["id"], "qty": 10, "unit": "adet"}],
        })
        _, ev_a = self.admin_a.post("/api/events", {
            "code": "A-ETK-01", "name": "Firma A Gizli Lansman", "company_id": cus_a["id"],
            "event_date": "2026-12-10", "guest_count": 40,
            "items": [{"product_id": prod_a["id"], "qty": 40, "unit": "adet"}],
            "dispatch": True,
        })

        # 1) Fiziksel veritabanı ve HMAC anahtarı ayrımı
        self.assertNotEqual(self.ta.path, self.tb.path)
        self.assertNotEqual(self.ta.key, self.tb.key)
        self.assertTrue(os.path.isfile(self.ta.path) and os.path.isfile(self.tb.path))

        # 2) Firma B hiçbir liste veya rapor uç noktasında Firma A verisini göremez
        spoof_headers = {"x-tenant": "firma_a", "x-company": "firma_a"}
        for list_ep in (
            "/api/products?tenant=firma_a",
            "/api/categories?tenant=firma_a",
            "/api/companies?tenant=firma_a",
            "/api/events?tenant=firma_a",
            "/api/invoices?tenant=firma_a",
            "/api/recipes?tenant=firma_a",
            "/api/production?tenant=firma_a",
            "/api/stock/movements?tenant=firma_a",
        ):
            st, data = self.admin_b.get(list_ep, headers=spoof_headers)
            self.assertEqual(st, 200, list_ep)
            self.assertEqual(data["items"], [], f"Sızıntı tespit edildi: {list_ep}")

        # Birimler: A'nın özel tanımladığı 'akoli' B'de görünmemeli
        b_units = {u["code"] for u in self.admin_b.get("/api/units")[1]["items"]}
        self.assertNotIn("akoli", b_units)

        # Sarf/ambalaj kontrolü ve aylık firma tüketim raporu Firma B'de tamamen boş olmalı
        self.assertEqual(self.admin_b.get("/api/stock/consumables")[1]["items"], [])
        rep_b = self.admin_b.get("/api/reports/monthly-consumption")[1]
        self.assertEqual(rep_b["rows"], [])
        self.assertEqual(Decimal(rep_b["summary"]["total_net_cost"]), Decimal("0"))
        csv_b = self.admin_b.get("/api/reports/monthly-consumption.csv")[1].decode("utf-8")
        self.assertNotIn("Firma A Müşterisi", csv_b)
        self.assertNotIn("A-MUS", csv_b)
        self.assertNotIn("A-URN", csv_b)
        self.assertEqual(len(csv_b.strip().splitlines()), 1)

        # 3) Firma B doğrudan ID veya barkod ile Firma A varlıklarını okuyamaz / değiştiremez / iptal edemez
        self.assertEqual(self.admin_b.get(f"/api/products/{prod_a['id']}")[0], 404)
        self.assertEqual(self.admin_b.put(f"/api/products/{prod_a['id']}", {"name": "Sızma"})[0], 404)
        self.assertEqual(self.admin_b.get(f"/api/companies/{sup_a['id']}")[0], 404)
        self.assertEqual(self.admin_b.get(f"/api/events/{ev_a['id']}")[0], 404)
        self.assertEqual(self.admin_b.post(f"/api/events/{ev_a['id']}/cancel", {"reason": "Saldırı"})[0], 404)
        self.assertEqual(self.admin_b.get(f"/api/invoices/{inv_a['id']}")[0], 404)
        self.assertEqual(self.admin_b.post(f"/api/invoices/{inv_a['id']}/cancel", {"reason": "Saldırı"})[0], 404)
        self.assertEqual(self.admin_b.get(f"/api/recipes/{rec_a['id']}")[0], 404)
        self.assertIsNone(self.admin_b.post("/api/barcode/scan", {"barcode": bc_a})[1]["product"])

        # e-Fatura VKN eşleştirmesi Firma A'nın tedarikçisini Firma B'de bulamaz
        self.assertEqual(self.admin_b.post("/api/invoices/import", {
            "invoice_no": "CROSS-1", "invoice_date": "2026-12-12", "company_tax_no": "1010101010",
            "lines": [{"product_code": "A-URN", "qty": 1, "unit_price": 10}],
        })[0], 404)

        # 4) Bütünlük ihlali izolasyonu: Firma A'nın DB'sine dışarıdan müdahale edildiğinde yalnız Firma A alarm verir, Firma B etkilenmez
        conn = sqlite3.connect(self.ta.path)
        conn.execute("UPDATE materials SET stock_qty='777777' WHERE id=?", (prod_a["id"],))
        conn.commit()
        conn.close()

        checks = self.app.check_integrity()
        self.assertFalse(checks["firma_a"]["ok"])
        self.assertTrue(checks["firma_b"]["ok"])
        self.assertIsNotNone(self.admin_a.get("/api/me")[1]["integrity_alarm"])
        self.assertIsNone(self.admin_b.get("/api/me")[1]["integrity_alarm"])
