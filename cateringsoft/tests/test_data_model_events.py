import secrets
import sqlite3
from decimal import Decimal

from cateringsoft import audit as audit_mod
from cateringsoft import db, integrity, rbac
from cateringsoft.db import Actor
from cateringsoft.demo import seed_demo
from cateringsoft.util import IntegrityViolation
from tests.helpers import PW_A, PW_B, AppTestCase, Client


class DataModelAndEventTests(AppTestCase):
    def setUp(self):
        super().setUp()
        self.t = self.make_tenant("alfa", "Alfa Catering", PW_A)
        self.c = self.admin_client("alfa", PW_A)

    # ------------------------------------------------- kategoriler & birimler
    def test_categories_crud_and_product_linking(self):
        st, cat = self.c.post("/api/categories", {"code": "KAT-ICE", "name": "İçecekler", "description": "Soğuk içecek"})
        self.assertEqual(st, 201, cat)
        st, prod = self.c.post("/api/products", {
            "code": "SU-05", "name": "Su 0.5L", "category_id": cat["id"],
            "base_unit": "adet", "critical_stock": 24, "units": [{"unit": "koli", "factor": 24}],
        })
        self.assertEqual(st, 201, prod)
        self.assertEqual(prod["category_id"], cat["id"])
        self.assertEqual(prod["category_name"], "İçecekler")
        self.assertIsNotNone(prod["unit_id"])
        self.assertIsNotNone(prod["units"][0]["unit_id"])

        # Kategori adı güncellendiğinde ürünlere yansır ve mühürler sağlam kalır
        st, ucat = self.c.put(f"/api/categories/{cat['id']}", {"name": "Meşrubat & Su"})
        self.assertEqual(st, 200)
        self.assertEqual(ucat["product_count"], 1)
        st, p2 = self.c.get(f"/api/products/{prod['id']}")
        self.assertEqual(p2["category_name"], "Meşrubat & Su")

        # Metinle kategori verildiğinde otomatik kategori oluşturulup bağlanır
        st, p3 = self.c.post("/api/products", {"code": "BAK-1", "name": "Nohut", "category": "Bakliyat", "base_unit": "kg"})
        self.assertEqual(st, 201)
        self.assertIsNotNone(p3["category_id"])
        cats = self.c.get("/api/categories")[1]["items"]
        self.assertEqual({x["name"] for x in cats}, {"Meşrubat & Su", "Bakliyat"})

        # Kategori filtresi
        filtered = self.c.get(f"/api/products?category_id={cat['id']}")[1]["items"]
        self.assertEqual([x["code"] for x in filtered], ["SU-05"])
        self.assertTrue(self.c.get("/api/audit/verify")[1]["ok"])

    def test_units_table_and_custom_standard_unit(self):
        st, udata = self.c.get("/api/units")
        self.assertEqual(st, 200)
        codes = {u["code"] for u in udata["items"]}
        self.assertTrue({"kg", "g", "lt", "ml", "adet", "koli", "cuval"}.issubset(codes))

        # Taban birim pasifleştirilemez
        kg_row = next(u for u in udata["items"] if u["code"] == "kg")
        self.assertEqual(self.c.put(f"/api/units/{kg_row['id']}", {"active": False})[0], 409)

        # Yeni sabit katsayılı birim tanımla: 1 ton = 1000 kg
        st, ton = self.c.post("/api/units", {"code": "ton", "name": "Ton", "dimension": "mass", "factor_to_base": 1000})
        self.assertEqual(st, 201, ton)

        # Yeni birim ürün kartına ayrıca eklenmeden doğrudan faturada kullanılabilir
        _, sup = self.c.post("/api/companies", {"name": "Un Toptan", "company_type": "supplier"})
        _, un = self.c.post("/api/products", {"code": "UN-T", "name": "Un", "base_unit": "kg"})
        st, inv = self.c.post("/api/invoices", {
            "invoice_no": "TON-1", "invoice_date": "2026-12-01", "company_id": sup["id"],
            "lines": [{"product_id": un["id"], "qty": "0.5", "unit": "ton", "unit_price": 10000}],
        })
        self.assertEqual(st, 201, inv)
        self.assertEqual(Decimal(self.c.get(f"/api/products/{un['id']}")[1]["stock_qty"]), Decimal("500"))

    # ------------------------------------------ firmalar ve kritik stok seviyesi
    def test_company_types_and_role_enforcement(self):
        st, sup = self.c.post("/api/companies", {"name": "Sadece Tedarikçi", "company_type": "supplier", "tax_no": "1234567890"})
        self.assertEqual(st, 201)
        st, cus = self.c.post("/api/companies", {"name": "Sadece Müşteri", "company_type": "customer", "email": "info@musteri.com"})
        self.assertEqual(st, 201)
        st, both = self.c.post("/api/companies", {"name": "Karma Firma", "company_type": "both"})
        self.assertEqual(st, 201)

        # Filtreler: customer sorgusu customer + both döndürür; supplier sorgusu supplier + both döndürür
        cust_names = {x["name"] for x in self.c.get("/api/companies?type=customer")[1]["items"]}
        self.assertEqual(cust_names, {"Sadece Müşteri", "Karma Firma"})
        sup_names = {x["name"] for x in self.c.get("/api/suppliers")[1]["items"]}
        self.assertEqual(sup_names, {"Sadece Tedarikçi", "Karma Firma"})

        _, prod = self.c.post("/api/products", {"code": "P1", "name": "Ürün 1", "base_unit": "adet"})

        # Müşteri firmasından alış faturası girilemez
        st, _ = self.c.post("/api/invoices", {
            "doc_type": "invoice", "invoice_no": "A1", "invoice_date": "2026-12-01",
            "company_id": cus["id"], "lines": [{"material_id": prod["id"], "qty": 10, "unit_price": 5}],
        })
        self.assertEqual(st, 400)

        # Tedarikçiden alış yapılır, sonra tedarikçiye satış faturası kesilemez ama müşteriye ve karma firmaya kesilebilir
        self.assertEqual(self.c.post("/api/invoices", {
            "doc_type": "invoice", "invoice_no": "A2", "invoice_date": "2026-12-01",
            "company_id": sup["id"], "lines": [{"material_id": prod["id"], "qty": 10, "unit_price": 5}],
        })[0], 201)
        self.assertEqual(self.c.post("/api/invoices", {
            "doc_type": "sale", "invoice_no": "S1", "invoice_date": "2026-12-02",
            "company_id": sup["id"], "lines": [{"material_id": prod["id"], "qty": 2, "unit_price": 9}],
        })[0], 400)
        self.assertEqual(self.c.post("/api/invoices", {
            "doc_type": "sale", "invoice_no": "S2", "invoice_date": "2026-12-02",
            "company_id": cus["id"], "lines": [{"material_id": prod["id"], "qty": 2, "unit_price": 9}],
        })[0], 201)
        self.assertEqual(self.c.post("/api/invoices", {
            "doc_type": "sale", "invoice_no": "S3", "invoice_date": "2026-12-02",
            "company_id": both["id"], "lines": [{"material_id": prod["id"], "qty": 2, "unit_price": 9}],
        })[0], 201)

        # Tedarikçi-sadece firmaya etkinlik açılamaz
        self.assertEqual(self.c.post("/api/events", {
            "name": "Yanlış Firma Etkinliği", "company_id": sup["id"], "event_date": "2026-12-10",
        })[0], 400)

    def test_critical_stock_thresholds_and_alerts(self):
        _, p_zero_crit = self.c.post("/api/products", {"code": "C0", "name": "Eşiksiz", "base_unit": "kg", "critical_stock": 0})
        self.assertFalse(p_zero_crit["is_critical"])
        self.assertEqual(p_zero_crit["stock_status"], "ok")

        _, p = self.c.post("/api/products", {"code": "C1", "name": "Kritik Ürün", "base_unit": "kg", "critical_stock": 15})
        self.assertTrue(p["is_critical"])
        self.assertEqual(p["stock_status"], "out_of_stock")
        self.assertEqual(Decimal(p["critical_deficit"]), Decimal("15"))

        _, sup = self.c.post("/api/companies", {"name": "Tedarik", "company_type": "supplier"})
        _, cus = self.c.post("/api/companies", {"name": "Müşteri", "company_type": "customer"})

        # 25 kg giriş -> kritik değil
        self.c.post("/api/invoices", {
            "invoice_no": "G1", "invoice_date": "2026-12-01", "company_id": sup["id"],
            "lines": [{"material_id": p["id"], "qty": 25, "unit_price": 10}],
        })
        p_ok = self.c.get(f"/api/products/{p['id']}")[1]
        self.assertFalse(p_ok["is_critical"])
        self.assertEqual(p_ok["stock_status"], "ok")
        self.assertEqual(self.c.get("/api/stock/critical")[1]["critical_count"], 0)

        # 10 kg çıkış -> bakiye 15 == critical_stock -> kritik uyarı aktif!
        self.c.post("/api/invoices", {
            "doc_type": "sale", "invoice_no": "C-10", "invoice_date": "2026-12-02", "company_id": cus["id"],
            "lines": [{"material_id": p["id"], "qty": 10, "unit_price": 18}],
        })
        p_at = self.c.get(f"/api/products/{p['id']}")[1]
        self.assertTrue(p_at["is_critical"])
        self.assertEqual(p_at["stock_status"], "critical")
        self.assertEqual(Decimal(p_at["critical_deficit"]), Decimal("0"))

        # 5 kg daha çıkış -> bakiye 10 < 15 -> eksik 5 kg
        self.c.post("/api/invoices", {
            "doc_type": "sale", "invoice_no": "C-5", "invoice_date": "2026-12-03", "company_id": cus["id"],
            "lines": [{"material_id": p["id"], "qty": 5, "unit_price": 18}],
        })
        crit_rep = self.c.get("/api/stock/critical")[1]
        self.assertEqual(crit_rep["critical_count"], 1)
        self.assertEqual(Decimal(crit_rep["items"][0]["critical_deficit"]), Decimal("5"))

    # ------------------------------ etkinlikler, faturalar ve stok hareketleri
    def test_event_lifecycle_dispatch_return_cancel_and_movements(self):
        _, sup = self.c.post("/api/companies", {"name": "Gıda Toptan", "company_type": "supplier"})
        _, cus = self.c.post("/api/companies", {"name": "Holding A.Ş.", "company_type": "customer"})
        _, pir = self.c.post("/api/products", {"code": "PIR", "name": "Pirinç", "base_unit": "kg", "critical_stock": 5})
        _, su = self.c.post("/api/products", {
            "code": "SU", "name": "Su 0.5L", "base_unit": "adet", "critical_stock": 24,
            "units": [{"unit": "koli", "factor": 24}],
        })

        # Alış faturası: 20 kg pirinç (50 TL/kg), 5 koli = 120 adet su (48 TL/koli -> 2 TL/adet)
        st, inv_in = self.c.post("/api/invoices", {
            "invoice_no": "ALIS-1", "invoice_date": "2026-12-01", "company_id": sup["id"],
            "lines": [
                {"material_id": pir["id"], "qty": 20, "unit": "kg", "unit_price": 50},
                {"material_id": su["id"], "qty": 5, "unit": "koli", "unit_price": 48},
            ],
        })
        self.assertEqual(st, 201)

        # Reçete: 50 porsiyon pilav için 5 kg pirinç (%10 fire -> 5.5 kg)
        _, rec = self.c.post("/api/recipes", {
            "name": "Pilav", "yield_portions": 50,
            "items": [{"material_id": pir["id"], "qty": 5, "unit": "kg", "waste_pct": 10}],
        })

        # 1) Planlanan etkinlik oluştur (stok henüz düşmemeli)
        st, ev = self.c.post("/api/events", {
            "code": "ETK-100", "name": "Holding Yılsonu Yemeği", "event_type": "kurumsal",
            "company_id": cus["id"], "event_date": "2026-12-10", "guest_count": 100,
            "items": [
                {"item_kind": "recipe", "recipe_id": rec["id"], "qty": 100},        # 11 kg pirinç gerekir
                {"item_kind": "product", "material_id": su["id"], "qty": 4, "unit": "koli"},  # 96 adet su gerekir
            ],
        })
        self.assertEqual(st, 201, ev)
        self.assertEqual(ev["status"], "planned")
        self.assertEqual(Decimal(self.c.get(f"/api/products/{pir['id']}")[1]["stock_qty"]), Decimal("20"))
        self.assertEqual(Decimal(self.c.get(f"/api/products/{su['id']}")[1]["stock_qty"]), Decimal("120"))
        # 120 - 96 = 24 <= critical_stock(24) -> kritik uyarısı öngörülmeli
        su_req = next(r for r in ev["requirements"] if r["material_id"] == su["id"])
        self.assertTrue(su_req["will_be_critical"])

        # 2) Aşırı miktara güncellersek sevkiyat atomik olarak reddedilir
        self.c.put(f"/api/events/{ev['id']}", {"items": [
            {"item_kind": "recipe", "recipe_id": rec["id"], "qty": 500},            # 55 kg gerekir > 20 kg
            {"item_kind": "product", "material_id": su["id"], "qty": 4, "unit": "koli"},
        ]})
        st, err = self.c.post(f"/api/events/{ev['id']}/dispatch", {})
        self.assertEqual(st, 409)
        self.assertEqual(err["shortages"][0]["name"], "Pirinç")
        self.assertEqual(Decimal(self.c.get(f"/api/products/{su['id']}")[1]["stock_qty"]), Decimal("120"))

        # 3) Geçerli kalemlere döndür ve sevk et
        self.c.put(f"/api/events/{ev['id']}", {"items": [
            {"item_kind": "recipe", "recipe_id": rec["id"], "qty": 100},            # 11 kg * 50 = 550 TL
            {"item_kind": "product", "material_id": su["id"], "qty": 4, "unit": "koli"},  # 96 * 2 = 192 TL
        ]})
        st, dispatched = self.c.post(f"/api/events/{ev['id']}/dispatch", {})
        self.assertEqual(st, 200, dispatched)
        self.assertEqual(dispatched["status"], "completed")
        self.assertEqual(Decimal(dispatched["total_cost"]), Decimal("742"))
        self.assertEqual(Decimal(self.c.get(f"/api/products/{pir['id']}")[1]["stock_qty"]), Decimal("9"))
        self.assertEqual(Decimal(self.c.get(f"/api/products/{su['id']}")[1]["stock_qty"]), Decimal("24"))

        # Sevk edilmiş etkinlik düzenlenemez
        self.assertEqual(self.c.put(f"/api/events/{ev['id']}", {"name": "Değişmez"})[0], 409)

        # 4) Etkinlikten artan 1 koli (24 adet) suyu depoya iade al; fazlasını reddet
        self.assertEqual(self.c.post(f"/api/events/{ev['id']}/return", {
            "lines": [{"material_id": su["id"], "qty": 5, "unit": "koli"}],
        })[0], 400)
        st, after_ret = self.c.post(f"/api/events/{ev['id']}/return", {
            "lines": [{"material_id": su["id"], "qty": 1, "unit": "koli"}],
            "note": "Açılmamış 1 koli su döndü",
        })
        self.assertEqual(st, 200, after_ret)
        self.assertEqual(Decimal(self.c.get(f"/api/products/{su['id']}")[1]["stock_qty"]), Decimal("48"))
        self.assertEqual(Decimal(after_ret["total_cost"]), Decimal("694"))          # 742 - 48

        # 5) Etkinliğe bağlı satış faturası ve hareket filtreleri
        st, sale_inv = self.c.post("/api/invoices", {
            "doc_type": "sale", "invoice_no": "SAT-100", "invoice_date": "2026-12-10",
            "due_date": "2026-12-25", "company_id": cus["id"], "event_id": ev["id"],
            "lines": [{"material_id": su["id"], "qty": 10, "unit": "adet", "unit_price": 15, "vat_rate": 10}],
        })
        self.assertEqual(st, 201, sale_inv)
        self.assertEqual(sale_inv["event_code"], "ETK-100")
        self.assertEqual(Decimal(self.c.get(f"/api/products/{su['id']}")[1]["stock_qty"]), Decimal("38"))

        # Hareket sorguları: event_id, invoice_id, company_id, direction
        ev_movs = self.c.get(f"/api/stock/movements?event_id={ev['id']}")[1]["items"]
        self.assertEqual(len(ev_movs), 4)   # 2 event_out + 1 event_return + 1 sale
        inv_movs = self.c.get(f"/api/stock/movements?invoice_id={inv_in['id']}")[1]["items"]
        self.assertEqual(len(inv_movs), 2)
        self.assertTrue(all(m["direction"] == "in" and m["invoice_no"] == "ALIS-1" for m in inv_movs))
        out_movs = self.c.get(f"/api/stock/movements?company_id={cus['id']}&direction=out")[1]["items"]
        self.assertEqual(len(out_movs), 3)

        # Satış faturasını iptal et -> 10 adet su depoya geri döner (38 -> 48)
        st, _ = self.c.post(f"/api/invoices/{sale_inv['id']}/cancel", {"reason": "Fatura revizyonu"})
        self.assertEqual(st, 200)
        self.assertEqual(Decimal(self.c.get(f"/api/products/{su['id']}")[1]["stock_qty"]), Decimal("48"))

        # Etkinliği iptal et -> kalan net etkinlik çıkışları (11 kg pirinç, 72 adet su) depoya geri döner
        st, cancelled_ev = self.c.post(f"/api/events/{ev['id']}/cancel", {"reason": "Organizasyon iptali"})
        self.assertEqual(st, 200)
        self.assertEqual(cancelled_ev["status"], "cancelled")
        self.assertEqual(Decimal(self.c.get(f"/api/products/{pir['id']}")[1]["stock_qty"]), Decimal("20"))
        self.assertEqual(Decimal(self.c.get(f"/api/products/{su['id']}")[1]["stock_qty"]), Decimal("120"))
        self.assertTrue(self.c.get("/api/audit/verify")[1]["ok"])

    def test_event_linked_production_and_tenant_isolation(self):
        self.make_tenant("beta", "Beta Catering", PW_B)
        b = self.admin_client("beta", PW_B, ip="10.0.0.5")

        _, sup = self.c.post("/api/companies", {"name": "Alfa Tedarik", "company_type": "supplier"})
        _, cus = self.c.post("/api/companies", {"name": "Alfa Müşteri", "company_type": "customer"})
        _, m = self.c.post("/api/products", {"code": "ET-1", "name": "Kuşbaşı Et", "category": "Et", "base_unit": "kg", "critical_stock": 5})
        self.c.post("/api/invoices", {
            "invoice_no": "ET-F1", "invoice_date": "2026-12-01", "company_id": sup["id"],
            "lines": [{"material_id": m["id"], "qty": 20, "unit_price": 400}],
        })
        _, rec = self.c.post("/api/recipes", {
            "name": "Tas Kebabı", "yield_portions": 10,
            "items": [{"material_id": m["id"], "qty": 2, "unit": "kg"}],
        })
        _, ev = self.c.post("/api/events", {
            "code": "ETK-PROD", "name": "Düğün Yemeği", "event_type": "dugun",
            "company_id": cus["id"], "event_date": "2026-12-15", "guest_count": 50,
        })
        st, po = self.c.post("/api/production", {
            "recipe_id": rec["id"], "event_id": ev["id"], "portions": 50, "production_date": "2026-12-15",
        })
        self.assertEqual(st, 201, po)
        self.assertEqual(po["event_code"], "ETK-PROD")
        ev_detail = self.c.get(f"/api/events/{ev['id']}")[1]
        self.assertEqual(len(ev_detail["production_orders"]), 1)
        self.assertEqual(len(ev_detail["movements"]), 1)
        self.assertEqual(ev_detail["movements"][0]["company_name"], "Alfa Müşteri")

        # Beta şirketi Alfa'nın kategorilerini, firmalarını, etkinliklerini veya hareketlerini göremez
        self.assertEqual(b.get("/api/categories")[1]["items"], [])
        self.assertEqual(b.get("/api/companies")[1]["items"], [])
        self.assertEqual(b.get("/api/events")[1]["items"], [])
        self.assertEqual(b.get(f"/api/events/{ev['id']}")[0], 404)
        self.assertEqual(b.get("/api/stock/movements")[1]["items"], [])

    def test_demo_seed_verifies_cleanly(self):
        seed_demo(self.mgr)
        res = self.app.check_integrity()
        self.assertTrue(res["alfa"]["ok"], res["alfa"])
        self.assertTrue(res["beta"]["ok"], res["beta"])

    def test_sarf_ambalaj_stock_control_and_efatura_xml_json_import(self):
        _, cat = self.c.post("/api/categories", {"code": "KAT-AMB", "name": "Sarf & Ambalaj"})
        _, gida = self.c.post("/api/products", {"code": "G-01", "name": "Pirinç", "item_type": "food", "base_unit": "kg", "critical_stock": 10})
        _, kap = self.c.post("/api/products", {
            "code": "AMB-10", "name": "Sızdırmaz Yemek Kabı", "item_type": "packaging",
            "category_id": cat["id"], "base_unit": "adet", "critical_stock": 300,
            "units": [{"unit": "koli", "factor": 200}],
        })
        _, catal = self.c.post("/api/products", {
            "code": "SRF-10", "name": "Çatal-Kaşık-Peçete Seti", "item_type": "consumable",
            "category_id": cat["id"], "base_unit": "adet", "barcode": "4006381333931", "critical_stock": 250,
            "units": [{"unit": "paket", "factor": 100}],
        })
        _, sup = self.c.post("/api/companies", {
            "code": "FRM-AMB", "name": "Özkan Ambalaj A.Ş.", "company_type": "supplier", "tax_no": "3332221110",
        })

        # Başlangıçta sarf/ambalaj stokları 0 -> kritik kontrol uç noktası 2 kritik ürün döndürür
        sarf_rep = self.c.get("/api/stock/consumables")[1]
        self.assertEqual(sarf_rep["sarf_ambalaj_count"], 2)
        self.assertEqual(sarf_rep["sarf_ambalaj_critical_count"], 2)
        self.assertEqual(len(self.c.get("/api/products?item_type=sarf_ambalaj")[1]["items"]), 2)
        self.assertEqual(len(self.c.get("/api/products?item_type=packaging")[1]["items"]), 1)
        self.assertEqual(len(self.c.get("/api/products?item_type=consumable")[1]["items"]), 1)

        # 1) UBL-TR XML e-Fatura entegrasyonu ile sarf/ambalaj stok girişi (VKN + ürün kodu + EAN-13 barkod)
        ubl_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"
                 xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2"
                 xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2">
          <cbc:ID>GIB2026000000123</cbc:ID>
          <cbc:IssueDate>2026-12-20</cbc:IssueDate>
          <cac:AccountingSupplierParty><cac:Party>
            <cac:PartyIdentification><cbc:ID schemeID="VKN">3332221110</cbc:ID></cac:PartyIdentification>
            <cac:PartyName><cbc:Name>Özkan Ambalaj A.Ş.</cbc:Name></cac:PartyName>
          </cac:Party></cac:AccountingSupplierParty>
          <cac:InvoiceLine>
            <cbc:ID>1</cbc:ID>
            <cbc:InvoicedQuantity unitCode="BX">2</cbc:InvoicedQuantity>
            <cac:TaxTotal><cac:TaxSubtotal><cbc:Percent>20</cbc:Percent></cac:TaxSubtotal></cac:TaxTotal>
            <cac:Item><cac:SellersItemIdentification><cbc:ID>AMB-10</cbc:ID></cac:SellersItemIdentification></cac:Item>
            <cac:Price><cbc:PriceAmount currencyID="TRY">600</cbc:PriceAmount></cac:Price>
          </cac:InvoiceLine>
          <cac:InvoiceLine>
            <cbc:ID>2</cbc:ID>
            <cbc:InvoicedQuantity unitCode="PK">3</cbc:InvoicedQuantity>
            <cac:TaxTotal><cac:TaxSubtotal><cbc:Percent>20</cbc:Percent></cac:TaxSubtotal></cac:TaxTotal>
            <cac:Item><cac:StandardItemIdentification><cbc:ID>4006381333931</cbc:ID></cac:StandardItemIdentification></cac:Item>
            <cac:Price><cbc:PriceAmount currencyID="TRY">250</cbc:PriceAmount></cac:Price>
          </cac:InvoiceLine>
        </Invoice>"""
        st, imp = self.c.post("/api/invoices/import", {"xml": ubl_xml})
        self.assertEqual(st, 201, imp)
        self.assertEqual(imp["imported_count"], 1)
        self.assertEqual(imp["summary"]["sarf_ambalaj_lines"], 2)
        self.assertEqual(len(imp["summary"]["resolved_critical"]), 2)

        # Stoklar paket/koli dönüşümüyle arttı ve kritik eşikten çıktı: AMB-10 = 400 adet, SRF-10 = 300 adet
        self.assertEqual(Decimal(self.c.get(f"/api/products/{kap['id']}")[1]["stock_qty"]), Decimal("400"))
        self.assertEqual(Decimal(self.c.get(f"/api/products/{catal['id']}")[1]["stock_qty"]), Decimal("300"))
        self.assertEqual(self.c.get("/api/stock/consumables")[1]["sarf_ambalaj_critical_count"], 0)

        # Güvenlik: XML DOCTYPE / ENTITY (XXE) saldırı yükü reddedilir
        evil_xml = '<!DOCTYPE foo [<!ENTITY xxe "bar">]><Invoice><ID>1</ID></Invoice>'
        self.assertEqual(self.c.post("/api/invoices/import", {"xml": evil_xml})[0], 400)

        # 2) JSON toplu e-Fatura aktarımı + auto_create_company RBAC kontrolü
        _, wh_user = self.c.post("/api/users", {"username": "depo2", "password": "Gizli!Parola9", "role": "warehouse"})
        wh = Client(self.app, "10.9.9.9")
        wh.login("alfa", "depo2", "Gizli!Parola9")
        # Depocu fatura girebilir (invoice.create) ama yeni firma otomatik açamaz (supplier.write yok -> 403)
        self.assertEqual(wh.post("/api/invoices/import", {
            "auto_create_company": True,
            "invoice_no": "EFAT-NEW-1", "invoice_date": "2026-12-21",
            "company_name": "Yeni Ambalaj Ltd.", "company_tax_no": "8887776665",
            "lines": [{"product_code": "AMB-10", "qty": 1, "unit": "koli", "unit_price": 620, "vat_rate": 20}],
        })[0], 403)

        # Yönetici auto_create_company=True ile kayıtsız tedarikçiden JSON e-Fatura aktarabilir
        st, imp2 = self.c.post("/api/invoices/import", {
            "auto_create_company": True,
            "invoices": [{
                "invoice_no": "EFAT-NEW-1", "invoice_date": "2026-12-21",
                "company_name": "Yeni Ambalaj Ltd.", "company_tax_no": "8887776665",
                "lines": [{"product_code": "AMB-10", "qty": 1, "unit": "koli", "unit_price": 620, "vat_rate": 20}],
            }],
        })
        self.assertEqual(st, 201, imp2)
        self.assertEqual(Decimal(self.c.get(f"/api/products/{kap['id']}")[1]["stock_qty"]), Decimal("600"))

        # Fatura ve stok hareketlerinde sarf_ambalaj filtreleri
        sarf_invs = self.c.get("/api/invoices?item_type=sarf_ambalaj")[1]["items"]
        self.assertEqual(len(sarf_invs), 2)
        sarf_movs = self.c.get("/api/stock/movements?item_type=sarf_ambalaj")[1]["items"]
        self.assertEqual(len(sarf_movs), 3)
        self.assertEqual(len(self.c.get("/api/stock/movements?item_type=food")[1]["items"]), 0)
        self.assertTrue(self.c.get("/api/audit/verify")[1]["ok"])

    def test_monthly_company_consumption_report_and_csv(self):
        _, sup = self.c.post("/api/companies", {"name": "Toptancı Tedarik", "company_type": "supplier"})
        _, cus_a = self.c.post("/api/companies", {"code": "FRM-A", "name": "Alfa Holding", "company_type": "customer"})
        _, cus_b = self.c.post("/api/companies", {"code": "FRM-B", "name": "Beta Kongre", "company_type": "both"})

        _, pir = self.c.post("/api/products", {"code": "G-PIR", "name": "Pirinç", "item_type": "food", "category": "Bakliyat", "base_unit": "kg"})
        _, kap = self.c.post("/api/products", {
            "code": "A-KAP", "name": "Yemek Kabı", "item_type": "packaging", "category": "Sarf & Ambalaj",
            "base_unit": "adet", "units": [{"unit": "koli", "factor": 100}],
        })

        # Tedarikçi alışı ve alış iadesi müşteri tüketimine karışmamalı!
        self.c.post("/api/invoices", {
            "invoice_no": "AL-1", "invoice_date": "2026-11-05", "company_id": sup["id"],
            "lines": [
                {"product_id": pir["id"], "qty": 100, "unit": "kg", "unit_price": 40},         # 40 TL/kg
                {"product_id": kap["id"], "qty": 10, "unit": "koli", "unit_price": 500},       # 5 TL/adet (1000 adet)
            ],
        })
        self.c.post("/api/invoices", {
            "doc_type": "purchase_return", "invoice_no": "ALIADE-1", "invoice_date": "2026-11-06", "company_id": sup["id"],
            "lines": [{"product_id": pir["id"], "qty": 5, "unit": "kg", "unit_price": 40}],
        })

        # 1) Kasım 2026: Alfa Holding etkinliği (10 kg pirinç = 400 TL, 2 koli=200 kap = 1000 TL) -> 50 kap iade (-250 TL) => Net: 400 gıda + 750 ambalaj = 1150 TL
        _, ev_nov = self.c.post("/api/events", {
            "code": "ETK-NOV", "name": "Kasım Zirvesi", "company_id": cus_a["id"],
            "event_date": "2026-11-15", "guest_count": 50,
            "items": [
                {"product_id": pir["id"], "qty": 10, "unit": "kg"},
                {"product_id": kap["id"], "qty": 2, "unit": "koli"},
            ],
            "dispatch": True,
        })
        self.c.post(f"/api/events/{ev_nov['id']}/return", {
            "movement_date": "2026-11-15",
            "lines": [{"product_id": kap["id"], "qty": 50, "unit": "adet"}],
            "note": "Artan kap iadesi",
        })

        # 2) Aralık 2026: Beta Kongre etkinliği (5 kg pirinç = 200 TL, 100 kap = 500 TL => 700 TL, 70 kişi -> kişi başı 10 TL)
        self.c.post("/api/events", {
            "code": "ETK-DEC", "name": "Aralık Semineri", "company_id": cus_b["id"],
            "event_date": "2026-12-10", "guest_count": 70,
            "items": [
                {"product_id": pir["id"], "qty": 5, "unit": "kg"},
                {"product_id": kap["id"], "qty": 100, "unit": "adet"},
            ],
            "dispatch": True,
        })

        # 3) Aralık 2026: İptal edilen etkinlik (net tüketim 0 olmalı, raporda hayalet satır bırakmamalı)
        _, ev_canc = self.c.post("/api/events", {
            "code": "ETK-CANC", "name": "İptal Edilecek", "company_id": cus_a["id"],
            "event_date": "2026-12-12", "guest_count": 30,
            "items": [{"product_id": pir["id"], "qty": 4, "unit": "kg"}],
            "dispatch": True,
        })
        self.c.post(f"/api/events/{ev_canc['id']}/cancel", {"reason": "Müşteri iptali"})

        # 4) Aralık 2026: Firma atanmamış mutfak firesi (2 kg pirinç = 80 TL)
        self.c.post("/api/stock/movements", {
            "kind": "waste", "movement_date": "2026-12-18", "note": "Mutfak firesi",
            "product_id": pir["id"], "qty": 2, "unit": "kg",
        })

        # Genel rapor kontrolü (Kasım: Alfa 1150, Aralık: Beta 700 + İç Tüketim 80 => Toplam 1930 TL)
        st, rep = self.c.get("/api/reports/monthly-consumption")
        self.assertEqual(st, 200, rep)
        self.assertEqual(rep["available_months"], ["2026-12", "2026-11"])
        self.assertEqual(Decimal(rep["summary"]["total_net_cost"]), Decimal("1930"))
        self.assertEqual(Decimal(rep["summary"]["food_net_cost"]), Decimal("680"))             # 400 + 200 + 80
        self.assertEqual(Decimal(rep["summary"]["sarf_ambalaj_net_cost"]), Decimal("1250"))    # 750 + 500

        # include_unassigned=0 -> yalnızca müşteri firmalar (1150 + 700 = 1850 TL)
        rep_assigned = self.c.get("/api/reports/monthly-consumption?include_unassigned=0")[1]
        self.assertEqual(Decimal(rep_assigned["summary"]["total_net_cost"]), Decimal("1850"))
        self.assertEqual(rep_assigned["summary"]["active_company_count"], 2)

        # Ay filtresi: 2026-11 -> yalnızca Alfa Holding (1150 TL, 50 kişi -> kişi başı 23 TL)
        rep_nov = self.c.get("/api/reports/monthly-consumption?month=2026-11")[1]
        self.assertEqual(len(rep_nov["rows"]), 1)
        r0 = rep_nov["rows"][0]
        self.assertEqual(r0["company_name"], "Alfa Holding")
        self.assertEqual(Decimal(r0["net_cost"]), Decimal("1150"))
        self.assertEqual(Decimal(r0["cost_per_guest"]), Decimal("23"))
        kap_line = next(p for p in r0["products"] if p["code"] == "A-KAP")
        self.assertEqual((Decimal(kap_line["gross_out_qty"]), Decimal(kap_line["returned_qty"]), Decimal(kap_line["net_qty"])),
                         (Decimal("200"), Decimal("50"), Decimal("150")))

        # Sarf & Ambalaj filtresi: yalnızca A-KAP tüketimleri (750 + 500 = 1250 TL)
        rep_sarf = self.c.get("/api/reports/monthly-consumption?item_type=sarf_ambalaj")[1]
        self.assertEqual(Decimal(rep_sarf["summary"]["total_net_cost"]), Decimal("1250"))
        self.assertEqual(Decimal(rep_sarf["summary"]["food_net_cost"]), Decimal("0"))

        # Geçersiz ay formatı reddedilir
        self.assertEqual(self.c.get("/api/reports/monthly-consumption?month=2026-13")[0], 400)

        # CSV dışa aktarım kontrolü
        st, csv_body = self.c.get("/api/reports/monthly-consumption.csv?month=2026-11")
        self.assertEqual(st, 200)
        csv_txt = csv_body.decode("utf-8") if isinstance(csv_body, (bytes, bytearray)) else str(csv_body)
        self.assertTrue(csv_txt.startswith("\ufeffAy,Firma Kodu,Firma Adı"))
        self.assertIn("Alfa Holding", csv_txt)
        self.assertIn("A-KAP", csv_txt)

        # RBAC ve kiracı izolasyonu: mutfak şefi (kitchen) varsayılan olarak report.read yetkisine sahip değildir -> 403
        self.c.post("/api/users", {"username": "sef_r", "password": "Gizli!Parola9", "role": "kitchen"})
        self.c.post("/api/users", {"username": "ops_r", "password": "Gizli!Parola9", "role": "operations"})
        kit = Client(self.app, "10.8.8.1"); kit.login("alfa", "sef_r", "Gizli!Parola9")
        ops = Client(self.app, "10.8.8.2"); ops.login("alfa", "ops_r", "Gizli!Parola9")
        self.assertEqual(kit.get("/api/reports/monthly-consumption")[0], 403)
        self.assertEqual(kit.get("/api/reports/monthly-consumption.csv")[0], 403)
        self.assertEqual(ops.get("/api/reports/monthly-consumption")[0], 200)

        self.make_tenant("beta", "Beta Şirketi", PW_B)
        beta_c = self.admin_client("beta", PW_B, ip="10.8.8.3")
        self.assertEqual(beta_c.get("/api/reports/monthly-consumption")[1]["rows"], [])

    def test_products_opening_stock_unit_delete_and_detail_endpoints(self):
        st, prod = self.c.post("/api/products", {
            "code": "ZEY-01", "name": "Sızma Zeytinyağı", "category": "Yağlar",
            "base_unit": "lt", "critical_stock": 10,
            "units": [{"unit": "teneke", "factor": 5}, {"unit": "koli", "factor": 20}],
            "initial_stock": 25, "initial_cost": 180,
        })
        self.assertEqual(st, 201, prod)
        self.assertEqual(Decimal(prod["stock_qty"]), Decimal("25"))
        self.assertEqual(Decimal(prod["avg_cost"]), Decimal("180"))

        # Ürün detayında hareketler ve özet
        st, det = self.c.get(f"/api/products/{prod['id']}?movements=1")
        self.assertEqual(st, 200)
        self.assertEqual(det["movement_count"], 1)
        self.assertEqual(det["recent_movements"][0]["kind"], "opening")

        # Özel birim silme ve kod güncelleme
        st, after_del = self.c.delete(f"/api/products/{prod['id']}/units/koli")
        self.assertEqual(st, 200)
        self.assertEqual([u["unit"] for u in after_del["units"]], ["teneke"])

        st, renamed = self.c.put(f"/api/products/{prod['id']}", {"code": "ZEY-02", "active": False})
        self.assertEqual(st, 200)
        self.assertEqual(renamed["code"], "ZEY-02")
        self.assertEqual(len(self.c.get("/api/products?status=inactive")[1]["items"]), 1)
        self.assertEqual(len(self.c.get("/api/products?status=active")[1]["items"]), 0)

    def test_direct_stock_movements_api_and_event_items_endpoints(self):
        _, cus = self.c.post("/api/companies", {"name": "Organizasyon A.Ş.", "company_type": "customer"})
        _, prod = self.c.post("/api/products", {
            "code": "MEY-01", "name": "Meyve Suyu", "base_unit": "adet", "critical_stock": 20,
            "units": [{"unit": "koli", "factor": 12}],
        })

        # 1) Doğrudan stok girişi: 5 koli = 60 adet, koli fiyatı 240 TL -> adet maliyeti 20 TL
        st, m_in = self.c.post("/api/stock/movements", {
            "kind": "manual_in", "movement_date": "2026-12-05", "note": "Depo devir girişi",
            "lines": [{"product_id": prod["id"], "qty": 5, "unit": "koli", "unit_price": 240}],
        })
        self.assertEqual(st, 201, m_in)
        self.assertEqual(Decimal(self.c.get(f"/api/products/{prod['id']}")[1]["stock_qty"]), Decimal("60"))
        self.assertEqual(Decimal(self.c.get(f"/api/products/{prod['id']}")[1]["avg_cost"]), Decimal("20"))

        # 2) Fire çıkışı: 42 adet -> kalan 18 <= kritik(20) -> critical_alerts dolu döner
        st, m_waste = self.c.post("/api/stock/movements", {
            "kind": "waste", "movement_date": "2026-12-06", "note": "Kırık şişe firesi",
            "product_id": prod["id"], "qty": 42, "unit": "adet",
        })
        self.assertEqual(st, 201, m_waste)
        self.assertEqual(len(m_waste["critical_alerts"]), 1)

        # Tekil hareket detayı ve arama/özet
        mov_id = m_waste["items"][0]["id"]
        st, single = self.c.get(f"/api/stock/movements/{mov_id}")
        self.assertEqual(st, 200)
        self.assertEqual(single["kind"], "waste")
        q_res = self.c.get("/api/stock/movements?q=Kırık")[1]
        self.assertEqual(q_res["total"], 1)
        self.assertEqual(q_res["summary"]["out_count"], 1)

        # 3) Etkinlik kalem ekleme/silme uç noktaları ve ek sevkiyat
        _, ev = self.c.post("/api/events", {
            "name": "Seminer İkramı", "event_type": "seminer", "company_id": cus["id"], "event_date": "2026-12-08",
        })
        st, ev = self.c.post(f"/api/events/{ev['id']}/items", {"product_id": prod["id"], "qty": 10, "unit": "adet"})
        self.assertEqual(st, 201)
        st, ev = self.c.post(f"/api/events/{ev['id']}/items", {"product_id": prod["id"], "qty": 5, "unit": "adet"})
        self.assertEqual(st, 201)
        self.assertEqual(len(ev["items"]), 2)
        st, ev = self.c.delete(f"/api/events/{ev['id']}/items/{ev['items'][1]['id']}")
        self.assertEqual(st, 200)
        self.assertEqual(len(ev["items"]), 1)

        # Sevk et (10 adet düşer -> stok 8)
        st, ev = self.c.post(f"/api/events/{ev['id']}/dispatch", {})
        self.assertEqual(st, 200)
        # Doğrudan stok hareketiyle etkinliğe 1 koli = 12 adet ek çıkış denersek yetersiz stok (mevcut 8) -> 409
        self.assertEqual(self.c.post("/api/stock/movements", {
            "kind": "event_out", "event_id": ev["id"], "note": "Ek talep",
            "product_id": prod["id"], "qty": 1, "unit": "koli",
        })[0], 409)
        # 4 adet ek çıkış başarılı -> etkinlik maliyeti artar, dispatched_summary güncellenir
        st, _ = self.c.post("/api/stock/movements", {
            "kind": "event_out", "event_id": ev["id"], "note": "Ek talep",
            "product_id": prod["id"], "qty": 4, "unit": "adet",
        })
        self.assertEqual(st, 201)
        ev_after = self.c.get(f"/api/events/{ev['id']}")[1]
        self.assertEqual(Decimal(ev_after["dispatched_summary"][0]["dispatched_qty"]), Decimal("14"))
        self.assertEqual(Decimal(ev_after["total_cost"]), Decimal("280"))

    def test_granular_rbac_for_products_movements_and_events(self):
        for role in ("operations", "warehouse", "kitchen", "purchasing", "auditor"):
            st, u = self.c.post("/api/users", {"username": role, "password": "Gizli!Parola9", "role": role})
            self.assertEqual(st, 201, u)

        def as_role(r):
            cl = Client(self.app, f"10.9.0.{abs(hash(r)) % 200 + 1}")
            self.assertEqual(cl.login("alfa", r, "Gizli!Parola9")[0], 200)
            return cl

        ops = as_role("operations")
        wh = as_role("warehouse")
        kit = as_role("kitchen")
        pur = as_role("purchasing")
        aud = as_role("auditor")

        # Purchasing ürün kartı açabilir ama açılış stoğu (stock.move) giremez
        self.assertEqual(pur.post("/api/products", {
            "code": "P-FAIL", "name": "Yetkisiz Stoklu", "base_unit": "adet", "initial_stock": 10,
        })[0], 403)
        st, prod = pur.post("/api/products", {"code": "P-OK", "name": "Meyve Suyu", "base_unit": "adet", "critical_stock": 5})
        self.assertEqual(st, 201, prod)

        # Depocu ürün kartı açamaz ama stok hareketi (manual_in) kaydedebilir
        self.assertEqual(wh.post("/api/products", {"code": "W-NO", "name": "Depo Ürün", "base_unit": "adet"})[0], 403)
        self.assertEqual(wh.post("/api/stock/movements", {
            "kind": "manual_in", "note": "Depo giriş", "product_id": prod["id"], "qty": 50, "unit_price": 10,
        })[0], 201)

        # Etkinlik sorumlusu (operations): müşteri firma ve etkinlik planı oluşturabilir ama sevk edemez ve stok hareketi giremez
        st, cus = ops.post("/api/companies", {"name": "Kurumsal Müşteri", "company_type": "customer"})
        self.assertEqual(st, 201, cus)
        self.assertEqual(ops.post("/api/stock/movements", {
            "kind": "manual_out", "note": "Yetkisiz çıkış", "product_id": prod["id"], "qty": 1,
        })[0], 403)
        self.assertEqual(ops.post("/api/events", {
            "name": "Direkt Sevk Denemesi", "company_id": cus["id"], "event_date": "2026-12-20",
            "items": [{"product_id": prod["id"], "qty": 10}], "dispatch": True,
        })[0], 403)
        st, ev = ops.post("/api/events", {
            "name": "Lansman Kokteyli", "company_id": cus["id"], "event_date": "2026-12-20",
            "items": [{"product_id": prod["id"], "qty": 20}],
        })
        self.assertEqual(st, 201, ev)
        self.assertEqual(ops.post(f"/api/events/{ev['id']}/dispatch", {})[0], 403)

        # Depocu planı düzenleyemez ama depodan sevk edebilir ve iade alabilir; iptal edemez
        self.assertEqual(wh.put(f"/api/events/{ev['id']}", {"guest_count": 200})[0], 403)
        self.assertEqual(wh.post(f"/api/events/{ev['id']}/dispatch", {})[0], 200)
        self.assertEqual(wh.post(f"/api/events/{ev['id']}/return", {
            "lines": [{"product_id": prod["id"], "qty": 5}], "note": "Artan iade",
        })[0], 200)
        self.assertEqual(wh.post(f"/api/events/{ev['id']}/cancel", {"reason": "Yetkisiz iptal"})[0], 403)
        self.assertEqual(kit.post(f"/api/events/{ev['id']}/cancel", {"reason": "Yetkisiz iptal"})[0], 403)
        self.assertEqual(aud.post("/api/stock/movements", {"kind": "waste", "note": "x", "product_id": prod["id"], "qty": 1})[0], 403)

        # Yönetici iptal edebilir -> stok 50'ye döner
        self.assertEqual(self.c.post(f"/api/events/{ev['id']}/cancel", {"reason": "Müşteri ertelemesi"})[0], 200)
        self.assertEqual(Decimal(self.c.get(f"/api/products/{prod['id']}")[1]["stock_qty"]), Decimal("50"))


class SchemaMigrationV1ToV2Tests(AppTestCase):
    """Gerçek bir v1 veritabanı oluşturup v2 şemasına kayıpsız ve bütünlük korumalı geçişi doğrular."""

    V1_SCHEMA = """
    CREATE TABLE users(
      id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE COLLATE NOCASE,
      full_name TEXT NOT NULL DEFAULT '', role TEXT NOT NULL, password_hash TEXT NOT NULL,
      active INTEGER NOT NULL DEFAULT 1, must_change_password INTEGER NOT NULL DEFAULT 0,
      failed_attempts INTEGER NOT NULL DEFAULT 0, lock_count INTEGER NOT NULL DEFAULT 0,
      locked_until REAL NOT NULL DEFAULT 0, last_login TEXT, created_at TEXT NOT NULL
    );
    CREATE TABLE role_permissions(id INTEGER PRIMARY KEY AUTOINCREMENT, role TEXT NOT NULL, permission TEXT NOT NULL, UNIQUE(role, permission));
    CREATE TABLE materials(
      id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
      category TEXT NOT NULL DEFAULT '', base_unit TEXT NOT NULL, barcode TEXT UNIQUE,
      min_stock TEXT NOT NULL DEFAULT '0', stock_qty TEXT NOT NULL DEFAULT '0',
      avg_cost TEXT NOT NULL DEFAULT '0', last_cost TEXT NOT NULL DEFAULT '0',
      active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL
    );
    CREATE TABLE material_units(id INTEGER PRIMARY KEY AUTOINCREMENT, material_id INTEGER NOT NULL, unit TEXT NOT NULL, factor TEXT NOT NULL, UNIQUE(material_id, unit));
    CREATE TABLE suppliers(
      id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, tax_no TEXT NOT NULL DEFAULT '',
      phone TEXT NOT NULL DEFAULT '', address TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL
    );
    CREATE TABLE invoices(
      id INTEGER PRIMARY KEY AUTOINCREMENT, doc_type TEXT NOT NULL, invoice_no TEXT NOT NULL,
      invoice_date TEXT NOT NULL, supplier_id INTEGER NOT NULL, status TEXT NOT NULL,
      net_total TEXT NOT NULL, vat_total TEXT NOT NULL, grand_total TEXT NOT NULL,
      note TEXT NOT NULL DEFAULT '', created_by TEXT NOT NULL, created_at TEXT NOT NULL,
      cancelled_at TEXT, cancel_reason TEXT, UNIQUE(supplier_id, invoice_no)
    );
    CREATE TABLE invoice_lines(
      id INTEGER PRIMARY KEY AUTOINCREMENT, invoice_id INTEGER NOT NULL, material_id INTEGER NOT NULL,
      qty TEXT NOT NULL, unit TEXT NOT NULL, unit_price TEXT NOT NULL, vat_rate TEXT NOT NULL,
      base_qty TEXT NOT NULL, base_unit_cost TEXT NOT NULL, line_net TEXT NOT NULL
    );
    CREATE TABLE recipes(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, yield_portions INTEGER NOT NULL, sale_price TEXT NOT NULL DEFAULT '0', notes TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL);
    CREATE TABLE recipe_items(id INTEGER PRIMARY KEY AUTOINCREMENT, recipe_id INTEGER NOT NULL, material_id INTEGER NOT NULL, qty TEXT NOT NULL, unit TEXT NOT NULL, waste_pct TEXT NOT NULL DEFAULT '0', base_qty TEXT NOT NULL);
    CREATE TABLE stock_movements(
      id INTEGER PRIMARY KEY AUTOINCREMENT, material_id INTEGER NOT NULL, ts TEXT NOT NULL, kind TEXT NOT NULL,
      qty_delta TEXT NOT NULL, unit_cost TEXT NOT NULL, balance_after TEXT NOT NULL,
      ref_type TEXT, ref_id INTEGER, username TEXT NOT NULL, note TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE production_orders(
      id INTEGER PRIMARY KEY AUTOINCREMENT, recipe_id INTEGER NOT NULL, recipe_name TEXT NOT NULL,
      portions INTEGER NOT NULL, production_date TEXT NOT NULL, total_cost TEXT NOT NULL,
      unit_cost TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', created_by TEXT NOT NULL, created_at TEXT NOT NULL
    );
    CREATE TABLE audit_log(
      id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, user_id INTEGER, username TEXT NOT NULL,
      action TEXT NOT NULL, entity TEXT NOT NULL, entity_id TEXT, details TEXT NOT NULL,
      ip TEXT NOT NULL, prev_hash TEXT NOT NULL, hash TEXT NOT NULL
    );
    CREATE TABLE integrity_seals(tbl TEXT NOT NULL, row_id INTEGER NOT NULL, fp TEXT NOT NULL, PRIMARY KEY(tbl, row_id));
    """

    def _build_v1_tenant(self, slug="eski"):
        key = secrets.token_hex(32)
        path = self.settings.tenants_dir / f"{slug}.db"
        conn = db.connect(path)
        conn.executescript(self.V1_SCHEMA)
        conn.execute("PRAGMA user_version=1")

        def seal(tbl, rid):
            row = dict(conn.execute(f"SELECT * FROM {tbl} WHERE id=?", (rid,)).fetchone())
            fp = integrity.fingerprint(key, tbl, row)
            conn.execute("INSERT OR REPLACE INTO integrity_seals VALUES(?,?,?)", (tbl, rid, fp))

        from cateringsoft import security
        ph = security.hash_password(PW_A, n=2 ** 10)
        conn.execute("INSERT INTO users(id,username,role,password_hash,created_at) VALUES(1,'admin','admin',?,'2026-12-01T00:00:00+00:00')", (ph,))
        seal("users", 1)
        conn.execute("INSERT INTO suppliers(id,name,tax_no,created_at) VALUES(1,'Eski Tedarikçi','1234567890','2026-12-01T00:00:00+00:00')")
        seal("suppliers", 1)
        conn.execute("INSERT INTO materials(id,code,name,category,base_unit,min_stock,stock_qty,avg_cost,last_cost,created_at)"
                     " VALUES(1,'M1','Mercimek','Bakliyat','kg','15.000000','50.000000','25.000000','25.000000','2026-12-01T00:00:00+00:00')")
        seal("materials", 1)
        conn.execute("INSERT INTO material_units(id,material_id,unit,factor) VALUES(1,1,'cuval','25.000000')")
        seal("material_units", 1)
        conn.execute("INSERT INTO invoices(id,doc_type,invoice_no,invoice_date,supplier_id,status,net_total,vat_total,grand_total,created_by,created_at)"
                     " VALUES(1,'invoice','ESKI-1','2026-12-01',1,'posted','1250.0000','12.5000','1262.5000','admin','2026-12-01T00:00:00+00:00')")
        seal("invoices", 1)
        conn.execute("INSERT INTO invoice_lines(id,invoice_id,material_id,qty,unit,unit_price,vat_rate,base_qty,base_unit_cost,line_net)"
                     " VALUES(1,1,1,'2.000000','cuval','625.000000','1.00','50.000000','25.000000','1250.0000')")
        seal("invoice_lines", 1)
        conn.execute("INSERT INTO stock_movements(id,material_id,ts,kind,qty_delta,unit_cost,balance_after,ref_type,ref_id,username,note)"
                     " VALUES(1,1,'2026-12-01T10:00:00+00:00','purchase','50.000000','25.000000','50.000000','invoice',1,'admin','Eski Tedarikçi / ESKI-1')")
        seal("stock_movements", 1)
        h1 = audit_mod.compute_hash(audit_mod.GENESIS, "2026-12-01T00:00:00+00:00", 1, "admin", "INIT", "tenant", slug, "{}", "")
        conn.execute("INSERT INTO audit_log(id,ts,user_id,username,action,entity,entity_id,details,ip,prev_hash,hash)"
                     " VALUES(1,'2026-12-01T00:00:00+00:00',1,'admin','INIT','tenant',?,'{}','',?,?)",
                     (slug, audit_mod.GENESIS, h1))
        conn.close()
        with self.mgr.master() as m:
            m.execute("INSERT INTO tenants(slug,name,active,hmac_key,audit_count,audit_head,created_at) VALUES(?,?,1,?,1,?,'2026-12-01')",
                      (slug, "Eski Şirket", key, h1))
        return path

    def test_v1_database_migrates_to_v2_and_verifies(self):
        self._build_v1_tenant("eski")
        c = self.admin_client("eski", PW_A)
        prods = c.get("/api/products")[1]["items"]
        self.assertEqual(len(prods), 1)
        self.assertEqual(prods[0]["category_name"], "Bakliyat")
        self.assertIsNotNone(prods[0]["category_id"])
        self.assertEqual(Decimal(prods[0]["critical_stock"]), Decimal("15"))

        comps = c.get("/api/companies")[1]["items"]
        self.assertEqual(comps[0]["name"], "Eski Tedarikçi")
        self.assertEqual(comps[0]["company_type"], "supplier")

        movs = c.get("/api/stock/movements?invoice_id=1")[1]["items"]
        self.assertEqual(len(movs), 1)
        self.assertEqual(movs[0]["direction"], "in")
        self.assertEqual(movs[0]["company_name"], "Eski Tedarikçi")
        self.assertEqual(Decimal(movs[0]["total_cost"]), Decimal("1250"))

        ver = c.get("/api/audit/verify")[1]
        self.assertTrue(ver["ok"], ver)

    def test_tampered_v1_database_rejected_during_migration(self):
        path = self._build_v1_tenant("bozuk")
        conn = sqlite3.connect(path)
        conn.execute("UPDATE materials SET stock_qty='999999' WHERE id=1")
        conn.commit()
        conn.close()
        with self.assertRaises(IntegrityViolation):
            self.mgr.get("bozuk")
