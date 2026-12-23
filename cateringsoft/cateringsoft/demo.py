"""Demo verisi: iki ayrı şirket (alfa, beta) — kategoriler, birimler, firmalar, kritik stok, etkinlikler ve faturalar."""
from __future__ import annotations

from . import barcode
from .db import Actor
from .services import events, invoices, materials, recipes, users
from .tenants import TenantManager

DEMO_PASSWORDS = {
    "alfa": {"admin": "Alfa!Yonetim2026", "etkinlik": "Alfa!Etkin2026", "sef": "Alfa!Mutfak2026",
             "depocu": "Alfa!Depo2026x", "satinalma": "Alfa!Satin2026", "denetci": "Alfa!Denet2026"},
    "beta": {"admin": "Beta!Yonetim2026"},
}


def _bc(n: int) -> str:
    body = f"869000000{n:03d}"
    return body + str(barcode.check_digit(body))


def seed_demo(mgr: TenantManager) -> dict:
    created = {}
    for slug, name in (("alfa", "Alfa Catering A.Ş."), ("beta", "Beta Yemek Ltd.")):
        if mgr.get(slug):
            continue
        mgr.create_tenant(slug, name, "admin", DEMO_PASSWORDS[slug]["admin"], "Yönetici")
        created[slug] = True
    if "alfa" in created:
        _seed_alfa(mgr)
    if "beta" in created:
        _seed_beta(mgr)
    return created


def _seed_alfa(mgr):
    t = mgr.get("alfa")
    actor = Actor(1, "admin", "admin", "demo")
    with t.tx(actor) as tx:
        for uname, role in (("etkinlik", "operations"), ("sef", "kitchen"), ("depocu", "warehouse"),
                            ("satinalma", "purchasing"), ("denetci", "auditor")):
            users.create_user(tx, mgr.s, uname, DEMO_PASSWORDS["alfa"][uname], role, uname.capitalize())

        # Kategoriler
        cats = {}
        for code, cname, desc in (
            ("KAT-BAK", "Bakliyat & Tahıl", "Kuru bakliyat ve tahıllar"),
            ("KAT-SEB", "Sebze & Meyve", "Taze sebze ve meyveler"),
            ("KAT-SUT", "Süt & Kahvaltılık", "Süt, tereyağı ve peynir ürünleri"),
            ("KAT-YAG", "Yağ & Sos", "Sıvı yağlar ve soslar"),
            ("KAT-ET", "Et & Tavuk", "Kırmızı ve beyaz et ürünleri"),
            ("KAT-ICE", "İçecek & İkram", "Etkinlik içecekleri ve hazır ikramlıklar"),
            ("KAT-AMB", "Sarf & Ambalaj", "Sızdırmaz yemek kabı, bardak, çatal-kaşık seti ve mutfak sarfları"),
        ):
            cats[code] = materials.create_category(tx, {"code": code, "name": cname, "description": desc})["id"]

        # Ürünler (gıda + sarf/ambalaj) ve kritik stok seviyeleri
        prods = [
            ("MER-01", "Kırmızı Mercimek", "food", cats["KAT-BAK"], "kg", _bc(1), 10, [("cuval", 25)]),
            ("SOG-01", "Kuru Soğan", "food", cats["KAT-SEB"], "kg", _bc(2), 10, [("file", 10)]),
            ("HAV-01", "Havuç", "food", cats["KAT-SEB"], "kg", _bc(3), 5, []),
            ("PAT-01", "Patates", "food", cats["KAT-SEB"], "kg", _bc(4), 10, []),
            ("TER-01", "Tereyağı", "food", cats["KAT-SUT"], "kg", _bc(5), 3, []),
            ("YAG-01", "Ayçiçek Yağı", "food", cats["KAT-YAG"], "lt", _bc(6), 15, [("koli", 18)]),
            ("PIL-01", "Pirinç", "food", cats["KAT-BAK"], "kg", _bc(7), 10, [("cuval", 25)]),
            ("TAV-01", "Tavuk But", "food", cats["KAT-ET"], "adet", _bc(8), 24, [("koli", 24)]),
            ("SUT-01", "Süt 1 lt", "food", cats["KAT-SUT"], "adet", _bc(9), 12, [("koli", 12)]),
            ("SU-01", "Doğal Kaynak Suyu 0.5 lt", "food", cats["KAT-ICE"], "adet", _bc(10), 48, [("koli", 24)]),
            ("AMB-01", "3 Bölmeli Sızdırmaz Yemek Kabı", "packaging", cats["KAT-AMB"], "adet", _bc(11), 150, [("koli", 200), ("paket", 50)]),
            ("SRF-01", "Çatal-Kaşık-Peçete Servis Seti", "consumable", cats["KAT-AMB"], "adet", _bc(12), 200, [("koli", 250), ("paket", 50)]),
            ("AMB-02", "Karton İçecek Bardağı", "packaging", cats["KAT-AMB"], "adet", _bc(13), 250, [("koli", 500), ("paket", 50)]),
        ]
        ids = {}
        for code, name, itype, cid, base, bc, crit, cu in prods:
            m = materials.create_material(tx, {
                "code": code, "name": name, "item_type": itype, "category_id": cid, "base_unit": base,
                "barcode": bc, "critical_stock": crit,
                "units": [{"unit": u, "factor": f} for u, f in cu],
            })
            ids[code] = m["id"]

        # Firmalar (tedarikçi + müşteri + her ikisi)
        s1 = materials.create_company(tx, {
            "code": "FRM-AGT", "name": "Anadolu Gıda Toptan", "company_type": "supplier",
            "tax_no": "1234567890", "tax_office": "Marmara Kurumlar", "phone": "0212 555 0101",
        })
        s2 = materials.create_company(tx, {
            "code": "FRM-MSU", "name": "Marmara Süt & İçecek", "company_type": "supplier",
            "tax_no": "9876543210", "tax_office": "Kadıköy", "phone": "0216 555 0202",
        })
        s3 = materials.create_company(tx, {
            "code": "FRM-OZK", "name": "Özkan Ambalaj & Sarf San.", "company_type": "supplier",
            "tax_no": "3332221110", "tax_office": "İkitelli", "phone": "0212 555 0505",
        })
        c1 = materials.create_company(tx, {
            "code": "FRM-TKP", "name": "Teknopark Yazılım A.Ş.", "company_type": "customer",
            "tax_no": "4445556667", "contact_name": "Selin Yılmaz", "phone": "0212 555 0303",
        })
        c2 = materials.create_company(tx, {
            "code": "FRM-BKM", "name": "Boğaziçi Kongre Merkezi", "company_type": "both",
            "tax_no": "7778889990", "contact_name": "Murat Demir", "phone": "0212 555 0404",
        })

        # Alış faturası ve mal kabul
        invoices.create_invoice(tx, {
            "invoice_no": "AGT-2026-0001", "invoice_date": "2026-11-10", "company_id": s1["id"],
            "lines": [
                {"material_id": ids["MER-01"], "qty": 2, "unit": "cuval", "unit_price": 1250, "vat_rate": 1},
                {"material_id": ids["SOG-01"], "qty": 5, "unit": "file", "unit_price": 150, "vat_rate": 1},
                {"material_id": ids["HAV-01"], "qty": 30, "unit": "kg", "unit_price": 22, "vat_rate": 1},
                {"material_id": ids["PAT-01"], "qty": 40, "unit": "kg", "unit_price": 18, "vat_rate": 1},
                {"barcode": _bc(6), "qty": 4, "unit": "koli", "unit_price": 900, "vat_rate": 10},
                {"material_id": ids["PIL-01"], "qty": 2, "unit": "cuval", "unit_price": 1375, "vat_rate": 1},
            ],
        })
        invoices.create_invoice(tx, {
            "invoice_no": "MSU-8841", "invoice_date": "2026-11-12", "company_id": s2["id"],
            "doc_type": "goods_receipt",
            "lines": [
                {"material_id": ids["TER-01"], "qty": 10, "unit": "kg", "unit_price": 310, "vat_rate": 10},
                {"material_id": ids["SUT-01"], "qty": 5, "unit": "koli", "unit_price": 330, "vat_rate": 1},
                {"material_id": ids["SU-01"], "qty": 10, "unit": "koli", "unit_price": 96, "vat_rate": 1},
            ],
        })
        # Sarf ve ambalaj alış faturası (fatura ile sarf/ambalaj stok girişi)
        invoices.create_invoice(tx, {
            "invoice_no": "OZK-2026-0142", "invoice_date": "2026-11-14", "company_id": s3["id"],
            "note": "Etkinlik sarf ve sızdırmaz ambalaj tedariki",
            "lines": [
                {"product_code": "AMB-01", "qty": 2, "unit": "koli", "unit_price": 640, "vat_rate": 20},
                {"product_code": "SRF-01", "qty": 2, "unit": "koli", "unit_price": 450, "vat_rate": 20},
                {"barcode": _bc(13), "qty": 6, "unit": "paket", "unit_price": 85, "vat_rate": 20},
            ],
        })

        # Reçeteler
        r1 = recipes.create_recipe(tx, {"name": "Mercimek Çorbası", "yield_portions": 50, "sale_price": 45, "items": [
            {"material_id": ids["MER-01"], "qty": 5, "unit": "kg", "waste_pct": 2},
            {"material_id": ids["SOG-01"], "qty": 2, "unit": "kg", "waste_pct": 10},
            {"material_id": ids["HAV-01"], "qty": 1.5, "unit": "kg", "waste_pct": 10},
            {"material_id": ids["PAT-01"], "qty": 1.5, "unit": "kg", "waste_pct": 12},
            {"material_id": ids["TER-01"], "qty": 400, "unit": "g"},
        ]})
        r2 = recipes.create_recipe(tx, {"name": "Tereyağlı Pilav", "yield_portions": 40, "sale_price": 40, "items": [
            {"material_id": ids["PIL-01"], "qty": 6, "unit": "kg"},
            {"material_id": ids["TER-01"], "qty": 500, "unit": "g"},
            {"material_id": ids["YAG-01"], "qty": 300, "unit": "ml"},
        ]})

        # Etkinlik 0: Kasım ayı tamamlanmış etkinlik (aylık tüketim raporu karşılaştırması için)
        events.create_event(tx, {
            "code": "ETK-2026-000", "name": "Boğaziçi Sonbahar Zirvesi", "event_type": "seminer",
            "company_id": c2["id"], "event_date": "2026-11-20", "guest_count": 60,
            "location": "Boğaziçi Kongre A Salonu",
            "note": "Kasım ayı kurumsal seminer ikramı",
            "items": [
                {"item_kind": "recipe", "recipe_id": r1["id"], "qty": 60},
                {"item_kind": "product", "material_id": ids["SU-01"], "qty": 2, "unit": "koli"},
                {"item_kind": "product", "material_id": ids["AMB-01"], "qty": 1, "unit": "paket"},
                {"item_kind": "product", "material_id": ids["SRF-01"], "qty": 1, "unit": "paket"},
            ],
            "dispatch": True,
        })

        # Etkinlik 1: Aralık ayı tamamlanmış etkinlik (depodan stok hareketleri düşülmüş)
        events.create_event(tx, {
            "code": "ETK-2026-001", "name": "Teknopark Yılsonu Lansmanı", "event_type": "kurumsal",
            "company_id": c1["id"], "event_date": "2026-12-05", "guest_count": 100,
            "location": "Maslak Teknopark Konferans Salonu",
            "note": "Öğle ikramı ve içecek servisi",
            "items": [
                {"item_kind": "recipe", "recipe_id": r1["id"], "qty": 100},
                {"item_kind": "recipe", "recipe_id": r2["id"], "qty": 80},
                {"item_kind": "product", "material_id": ids["SU-01"], "qty": 5, "unit": "koli"},
                {"item_kind": "product", "material_id": ids["AMB-01"], "qty": 2, "unit": "paket"},
                {"item_kind": "product", "material_id": ids["SRF-01"], "qty": 2, "unit": "paket"},
                {"item_kind": "product", "material_id": ids["AMB-02"], "qty": 2, "unit": "paket"},
            ],
            "dispatch": True,
        })

        # Etkinlik 2: Planlanan (henüz stok düşülmemiş — demoda tek tıkla sevk edilebilir)
        events.create_event(tx, {
            "code": "ETK-2026-002", "name": "Boğaziçi Seminer İkramı", "event_type": "seminer",
            "company_id": c2["id"], "event_date": "2026-12-24", "guest_count": 50,
            "location": "Boğaziçi Kongre B Salonu",
            "items": [
                {"item_kind": "recipe", "recipe_id": r1["id"], "qty": 50},
                {"item_kind": "product", "material_id": ids["SU-01"], "qty": 2, "unit": "koli"},
                {"item_kind": "product", "material_id": ids["AMB-01"], "qty": 1, "unit": "paket"},
                {"item_kind": "product", "material_id": ids["SRF-01"], "qty": 1, "unit": "paket"},
            ],
        })


def _seed_beta(mgr):
    t = mgr.get("beta")
    actor = Actor(1, "admin", "admin", "demo")
    with t.tx(actor) as tx:
        cat = materials.create_category(tx, {"code": "KAT-UNL", "name": "Unlu Mamul Hammaddeleri"})
        m1 = materials.create_material(tx, {
            "code": "UN-01", "name": "Ekmeklik Un", "category_id": cat["id"], "base_unit": "kg",
            "barcode": _bc(21), "critical_stock": 20, "units": [{"unit": "cuval", "factor": 50}],
        })
        m2 = materials.create_material(tx, {
            "code": "MAY-01", "name": "Yaş Maya", "category_id": cat["id"], "base_unit": "kg", "critical_stock": 1,
        })
        s = materials.create_company(tx, {"name": "Gül Un Fabrikası", "company_type": "supplier", "tax_no": "5554443332"})
        invoices.create_invoice(tx, {
            "invoice_no": "GUL-77", "invoice_date": "2026-12-02", "company_id": s["id"],
            "lines": [
                {"material_id": m1["id"], "qty": 4, "unit": "cuval", "unit_price": 1100, "vat_rate": 1},
                {"material_id": m2["id"], "qty": 5, "unit": "kg", "unit_price": 95, "vat_rate": 1},
            ],
        })
        recipes.create_recipe(tx, {"name": "Simit Hamuru (100 adet)", "yield_portions": 100, "items": [
            {"material_id": m1["id"], "qty": 10, "unit": "kg"}, {"material_id": m2["id"], "qty": 200, "unit": "g"},
        ]})
