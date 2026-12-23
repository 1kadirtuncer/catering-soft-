"""Fatura ve irsaliye yönetimi + dış fatura entegrasyonu (gıda ve sarf/ambalaj stok giriş/çıkış kontrolü)."""
from __future__ import annotations

import sqlite3
import xml.etree.ElementTree as ET
from decimal import Decimal

from .. import units, util
from ..util import Conflict, NotFound, ShortageError, ValidationError, dec, fmt, non_negative, num, parse_date, positive, text
from . import materials, stock

DOC_TYPES = {
    "invoice": ("in", "purchase", "supplier"),                  # Alış faturası -> stok girişi (+)
    "goods_receipt": ("in", "purchase", "supplier"),            # Mal kabul irsaliyesi -> stok girişi (+)
    "sale": ("out", "sale", "customer"),                        # Satış / etkinlik faturası -> stok çıkışı (-)
    "purchase_return": ("out", "purchase_return", "supplier"),  # Alış iade faturası -> stok çıkışı (-)
}


def _lines_input(d: dict) -> list[dict]:
    lines = d.get("lines")
    if not isinstance(lines, list) or not lines:
        raise ValidationError("En az bir fatura satırı gerekli")
    if len(lines) > 300:
        raise ValidationError("Bir faturada en çok 300 satır olabilir")
    return lines


def _resolve_company(tx, d: dict, expected_role: str, *, allow_auto_create: bool = False) -> dict:
    raw_id = d.get("company_id") if d.get("company_id") not in (None, "") else d.get("supplier_id")
    tax_no = (d.get("company_tax_no") or d.get("tax_no") or "").strip()
    comp_code = (d.get("company_code") or "").strip()
    comp_name = (d.get("company_name") or d.get("supplier_name") or "").strip()

    comp = None
    if raw_id not in (None, ""):
        try:
            cid = int(raw_id)
        except (TypeError, ValueError):
            raise ValidationError("Firma kimliği geçersiz") from None
        comp = tx.get("companies", cid)
    elif tax_no:
        row = tx.one("SELECT id FROM companies WHERE tax_no=? AND tax_no<>''", (tax_no,))
        if row:
            comp = tx.get("companies", row["id"])
    elif comp_code:
        row = tx.one("SELECT id FROM companies WHERE code=?", (comp_code,))
        if row:
            comp = tx.get("companies", row["id"])

    if comp is None and comp_name:
        row = tx.one("SELECT id FROM companies WHERE name=?", (comp_name,))
        if row:
            comp = tx.get("companies", row["id"])
        elif allow_auto_create:
            comp = materials.create_company(tx, {
                "name": comp_name,
                "company_type": expected_role,
                "tax_no": tax_no,
                "code": comp_code or None,
            }, default_type=expected_role)

    if comp is None:
        if raw_id is None and not (tax_no or comp_code or comp_name):
            raise ValidationError("Firma (company_id, company_tax_no veya company_code) belirtilmeli")
        raise NotFound("Firma bulunamadı")
    if not comp["active"]:
        raise NotFound("Firma pasif durumda")

    allowed = ("supplier", "both") if expected_role == "supplier" else ("customer", "both")
    if comp["company_type"] not in allowed:
        role_lbl = "tedarikçi" if expected_role == "supplier" else "müşteri"
        raise ValidationError(f"'{comp['name']}' firması {role_lbl} türünde değil")
    return comp


def _resolve_event(tx, d: dict) -> dict | None:
    if d.get("event_id") not in (None, ""):
        try:
            eid = int(d["event_id"])
        except (TypeError, ValueError):
            raise ValidationError("Etkinlik kimliği geçersiz") from None
        ev = tx.get("events", eid)
    elif d.get("event_code"):
        ec = text(d["event_code"], "Etkinlik kodu", 1, 32)
        row = tx.one("SELECT id FROM events WHERE code=?", (ec,))
        ev = tx.get("events", row["id"]) if row else None
    else:
        return None
    if not ev:
        raise NotFound("Etkinlik bulunamadı")
    if ev["status"] == "cancelled":
        raise Conflict("İptal edilmiş etkinliğe fatura bağlanamaz")
    return ev


def create_invoice(tx, d: dict, *, allow_auto_company: bool = False) -> dict:
    doc_type = (d.get("doc_type") or "invoice").strip().lower()
    if doc_type not in DOC_TYPES:
        raise ValidationError(f"Belge türü şunlardan biri olmalı: {', '.join(DOC_TYPES)}")
    direction, mov_kind, expected_role = DOC_TYPES[doc_type]

    inv_no = text(d.get("invoice_no"), "Fatura no", 1, 40)
    inv_date = parse_date(d.get("invoice_date"), "Fatura tarihi")
    due_date = parse_date(d["due_date"], "Vade tarihi") if d.get("due_date") else None
    if due_date and due_date < inv_date:
        raise ValidationError("Vade tarihi fatura tarihinden önce olamaz")

    comp = _resolve_company(tx, d, expected_role, allow_auto_create=allow_auto_company)
    ev = _resolve_event(tx, d)
    if tx.one("SELECT 1 FROM invoices WHERE company_id=? AND doc_type=? AND invoice_no=?",
              (comp["id"], doc_type, inv_no)):
        raise Conflict(f"'{comp['name']}' için {inv_no} numaralı belge zaten girilmiş")

    # 1) satırları doğrula ve hesapla (henüz yazma yok)
    prepared, net_total, vat_total = [], util.ZERO, util.ZERO
    outbound_needs: dict[int, Decimal] = {}
    for i, ln in enumerate(_lines_input(d), 1):
        try:
            m = materials.resolve(tx, ln)
            qty = positive(ln.get("qty"), f"Satır {i} miktar")
            unit = units.normalize(ln.get("unit") or m["base_unit"])
            price = non_negative(ln.get("unit_price"), f"Satır {i} birim fiyat")
            vat = non_negative(ln.get("vat_rate", 0), f"Satır {i} KDV")
            if vat > 100:
                raise ValidationError(f"Satır {i}: KDV oranı 0-100 arası olmalı")
            base_qty = units.to_base(tx, m, qty, unit)
        except util.AppError as e:
            raise type(e)(f"Satır {i}: {e}", extra=e.extra) from None
        net = qty * price
        base_cost = net / base_qty if direction == "in" else dec(m["avg_cost"])
        prepared.append((m, qty, unit, price, vat, base_qty, base_cost, net))
        net_total += net
        vat_total += net * vat / 100
        if direction == "out":
            outbound_needs[m["id"]] = outbound_needs.get(m["id"], util.ZERO) + base_qty

    if direction == "out":
        shortages = []
        for mid, need in outbound_needs.items():
            m = tx.get("materials", mid)
            avail = dec(m["stock_qty"])
            if avail < need:
                shortages.append({
                    "material_id": mid, "name": m["name"], "unit": m["base_unit"],
                    "available": num(avail), "required": num(need), "missing": num(need - avail),
                })
        if shortages:
            raise ShortageError("Yetersiz stok nedeniyle çıkış faturası işlenemedi", extra={"shortages": shortages})

    # 2) yaz
    try:
        inv_id = tx.insert("invoices", {
            "doc_type": doc_type, "invoice_no": inv_no, "invoice_date": inv_date, "due_date": due_date,
            "company_id": comp["id"], "event_id": ev["id"] if ev else None,
            "status": "posted", "net_total": fmt(net_total, util.MONEY_PLACES),
            "vat_total": fmt(vat_total, util.MONEY_PLACES),
            "grand_total": fmt(net_total + vat_total, util.MONEY_PLACES),
            "note": text(d.get("note"), "Not", 0, 200, required=False),
            "created_by": tx.actor.username, "created_at": util.iso(),
        })
    except sqlite3.IntegrityError:
        raise Conflict("Bu belge numarası bu firma için zaten var") from None

    mov_note = f"{comp['name']} / {inv_no}" + (f" ({ev['code']})" if ev else "")
    stock_updates = []
    for m, qty, unit, price, vat, base_qty, base_cost, net in prepared:
        cur_m = tx.get("materials", m["id"])
        prev_qty = dec(cur_m["stock_qty"])
        was_critical = materials.is_critical_level(cur_m["stock_qty"], cur_m["critical_stock"])
        tx.insert("invoice_lines", {
            "invoice_id": inv_id, "material_id": m["id"], "qty": fmt(qty, util.QTY_PLACES), "unit": unit,
            "unit_price": fmt(price, util.COST_PLACES), "vat_rate": fmt(vat, 2),
            "base_qty": fmt(base_qty, util.QTY_PLACES), "base_unit_cost": fmt(base_cost, util.COST_PLACES),
            "line_net": fmt(net, util.MONEY_PLACES),
        })
        delta = base_qty if direction == "in" else -base_qty
        mv = stock.move(
            tx, m["id"], delta, mov_kind,
            unit_cost=base_cost if direction == "in" else None,
            update_avg=(direction == "in"),
            tx_qty=qty, tx_unit=unit, movement_date=inv_date,
            invoice_id=inv_id, event_id=ev["id"] if ev else None, company_id=comp["id"],
            ref_type="invoice", ref_id=inv_id, note=mov_note,
        )
        itype = cur_m.get("item_type") or "food"
        stock_updates.append({
            "material_id": m["id"],
            "code": cur_m["code"],
            "name": cur_m["name"],
            "item_type": itype,
            "is_sarf_ambalaj": itype in ("consumable", "packaging"),
            "base_unit": cur_m["base_unit"],
            "previous_stock": num(prev_qty),
            "delta": num(delta),
            "new_stock": num(mv["balance"]),
            "was_critical": was_critical,
            "is_critical": mv["is_critical"],
            "resolved_critical": was_critical and not mv["is_critical"],
        })

    tx.audit("INVOICE_CREATE", "invoices", inv_id, {
        "invoice_no": inv_no, "company": comp["name"], "doc_type": doc_type,
        "event_id": ev["id"] if ev else None,
        "lines": len(prepared), "grand_total": fmt(net_total + vat_total, util.MONEY_PLACES),
    })
    res = get_invoice(tx, inv_id)
    res["stock_updates"] = stock_updates
    return res


UBL_UNIT_MAP = {
    "kgm": "kg", "kg": "kg", "grm": "g", "g": "g",
    "ltr": "lt", "lt": "lt", "mlt": "ml", "ml": "ml",
    "c62": "adet", "niu": "adet", "ea": "adet", "adet": "adet",
    "bx": "koli", "ct": "koli", "cs": "koli", "koli": "koli",
    "pa": "paket", "pk": "paket", "paket": "paket",
    "bg": "cuval", "cuval": "cuval",
}


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _find_text(elem, path: list[str]) -> str:
    cur = [elem]
    for step in path:
        nxt = []
        for node in cur:
            for ch in node:
                if _local(ch.tag) == step:
                    nxt.append(ch)
        cur = nxt
        if not cur:
            return ""
    return (cur[0].text or "").strip()


def parse_efatura_xml(xml_text: str) -> dict:
    """GİB UBL-TR e-Fatura XML belgesini güvenli biçimde fatura sözlüğüne dönüştürür."""
    raw = (xml_text or "").strip()
    if not raw:
        raise ValidationError("e-Fatura XML içeriği boş")
    if len(raw) > 500_000:
        raise ValidationError("e-Fatura XML boyutu çok büyük")
    upper = raw.upper()
    if "<!DOCTYPE" in upper or "<!ENTITY" in upper:
        raise ValidationError("Güvenlik nedeniyle XML DOCTYPE/ENTITY tanımı reddedildi")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        raise ValidationError("Geçersiz e-Fatura XML formatı") from None
    if _local(root.tag) != "Invoice":
        raise ValidationError("XML kök etiketi <Invoice> (UBL-TR e-Fatura) olmalı")

    inv_no = _find_text(root, ["ID"])
    inv_date = _find_text(root, ["IssueDate"])
    due_date = _find_text(root, ["PaymentMeans", "PaymentDueDate"]) or None
    note = _find_text(root, ["Note"])

    sup_party = None
    for ch in root:
        if _local(ch.tag) == "AccountingSupplierParty":
            for p in ch:
                if _local(p.tag) == "Party":
                    sup_party = p
                    break
    tax_no, comp_name = "", ""
    if sup_party is not None:
        comp_name = _find_text(sup_party, ["PartyName", "Name"])
        for ch in sup_party:
            if _local(ch.tag) == "PartyIdentification":
                for id_el in ch:
                    if _local(id_el.tag) == "ID" and (id_el.text or "").strip():
                        val = id_el.text.strip()
                        scheme = (id_el.attrib.get("schemeID") or "").upper()
                        if scheme in ("VKN", "TCKN") or (not tax_no and val.isdigit()):
                            tax_no = val

    lines = []
    for ch in root:
        if _local(ch.tag) != "InvoiceLine":
            continue
        qty_str, raw_ucode = "", "adet"
        for sub in ch:
            if _local(sub.tag) == "InvoicedQuantity":
                qty_str = (sub.text or "").strip()
                raw_ucode = (sub.attrib.get("unitCode") or "C62").strip().lower()
                break
        unit = UBL_UNIT_MAP.get(raw_ucode, raw_ucode)
        price_str = _find_text(ch, ["Price", "PriceAmount"])
        if not price_str:
            line_ext = _find_text(ch, ["LineExtensionAmount"])
            if line_ext and qty_str:
                q_dec = positive(qty_str, "miktar")
                price_str = str(non_negative(line_ext, "satır tutarı") / q_dec)
        vat_str = _find_text(ch, ["TaxTotal", "TaxSubtotal", "Percent"]) or _find_text(ch, ["TaxTotal", "TaxSubtotal", "TaxCategory", "Percent"]) or "0"
        pcode = (_find_text(ch, ["Item", "SellersItemIdentification", "ID"])
                 or _find_text(ch, ["Item", "BuyersItemIdentification", "ID"]))
        bcode = _find_text(ch, ["Item", "StandardItemIdentification", "ID"])
        ln: dict = {"qty": qty_str, "unit": unit, "unit_price": price_str or "0", "vat_rate": vat_str}
        if bcode:
            ln["barcode"] = bcode
        if pcode:
            ln["product_code"] = pcode
        lines.append(ln)

    if not lines:
        raise ValidationError("e-Fatura XML içinde <InvoiceLine> satırı bulunamadı")
    return {
        "doc_type": "invoice",
        "invoice_no": inv_no,
        "invoice_date": inv_date,
        "due_date": due_date,
        "company_tax_no": tax_no,
        "company_name": comp_name,
        "note": note or "UBL-TR e-Fatura aktarımı",
        "lines": lines,
    }


def import_invoices(tx, d: dict, *, allow_auto_company: bool = False) -> dict:
    """Dış fatura entegrasyonu (UBL-TR XML e-Fatura veya JSON): faturaları doğrular ve stoklara işler."""
    if d.get("xml"):
        raw_list = [parse_efatura_xml(d["xml"])]
    else:
        raw_list = d.get("invoices")
        if raw_list is None:
            raw_list = [d]
    if not isinstance(raw_list, list) or not raw_list:
        raise ValidationError("İçe aktarılacak en az bir fatura gerekli")
    if len(raw_list) > 100:
        raise ValidationError("Tek seferde en çok 100 fatura içe aktarılabilir")

    created = []
    sarf_lines = 0
    sarf_net_total = util.ZERO
    resolved_critical = []
    critical_alerts = []

    for idx, inv_payload in enumerate(raw_list, 1):
        if not isinstance(inv_payload, dict):
            raise ValidationError(f"Fatura {idx}: geçersiz fatura nesnesi")
        try:
            inv = create_invoice(tx, inv_payload, allow_auto_company=allow_auto_company)
        except util.AppError as e:
            prefix = f"Fatura {idx} ({inv_payload.get('invoice_no') or '?'}): "
            raise type(e)(prefix + str(e), extra=e.extra) from None
        created.append(inv)
        for ln in inv["lines"]:
            if ln.get("is_sarf_ambalaj"):
                sarf_lines += 1
                sarf_net_total += dec(ln["line_net"])
        for su in inv.get("stock_updates", []):
            if su["resolved_critical"]:
                resolved_critical.append({"code": su["code"], "name": su["name"], "new_stock": su["new_stock"], "base_unit": su["base_unit"]})
            elif su["is_critical"]:
                critical_alerts.append({"code": su["code"], "name": su["name"], "new_stock": su["new_stock"], "base_unit": su["base_unit"]})

    tx.audit("INVOICE_IMPORT", "invoices", created[0]["id"], {
        "imported_count": len(created),
        "sarf_ambalaj_lines": sarf_lines,
    })
    return {
        "imported_count": len(created),
        "invoices": created,
        "summary": {
            "sarf_ambalaj_lines": sarf_lines,
            "sarf_ambalaj_net_total": fmt(sarf_net_total, util.MONEY_PLACES),
            "resolved_critical": resolved_critical,
            "critical_alerts": critical_alerts,
        },
    }


def cancel_invoice(tx, inv_id: int, reason: str) -> dict:
    inv = tx.get("invoices", inv_id)
    if not inv:
        raise NotFound("Fatura bulunamadı")
    if inv["status"] != "posted":
        raise Conflict("Fatura zaten iptal edilmiş")
    reason = text(reason, "İptal gerekçesi", 3, 200)
    direction, mov_kind, _ = DOC_TYPES[inv["doc_type"]]
    cancel_kind = f"{mov_kind}_cancel"
    for ln in tx.all("SELECT * FROM invoice_lines WHERE invoice_id=? ORDER BY id", (inv_id,)):
        tx.verify_row("invoice_lines", ln["id"])
        rev_delta = -dec(ln["base_qty"]) if direction == "in" else dec(ln["base_qty"])
        stock.move(
            tx, ln["material_id"], rev_delta, cancel_kind,
            tx_qty=dec(ln["qty"]), tx_unit=ln["unit"],
            invoice_id=inv_id, event_id=inv["event_id"], company_id=inv["company_id"],
            ref_type="invoice", ref_id=inv_id, note=reason,
        )
    tx.update("invoices", inv_id, {"status": "cancelled", "cancelled_at": util.iso(), "cancel_reason": reason})
    tx.audit("INVOICE_CANCEL", "invoices", inv_id, {"invoice_no": inv["invoice_no"], "reason": reason})
    return get_invoice(tx, inv_id)


def _enrich_invoice(tx, inv: dict) -> dict:
    comp = tx.one("SELECT name, tax_no, company_type FROM companies WHERE id=?", (inv["company_id"],))
    cname = comp["name"] if comp else "?"
    ev = tx.one("SELECT code, name FROM events WHERE id=?", (inv["event_id"],)) if inv.get("event_id") else None
    return {
        **inv,
        "company_name": cname,
        "company_tax_no": comp["tax_no"] if comp else "",
        "supplier_id": inv["company_id"],
        "supplier_name": cname,
        "event_code": ev["code"] if ev else None,
        "event_name": ev["name"] if ev else None,
    }


def get_invoice(tx, inv_id: int) -> dict:
    inv = tx.get("invoices", inv_id)
    if not inv:
        raise NotFound("Fatura bulunamadı")
    inv = _enrich_invoice(tx, inv)
    lines = tx.all(
        "SELECT l.*, m.name material_name, m.code material_code, m.item_type, m.base_unit, "
        "m.stock_qty current_stock, m.critical_stock FROM invoice_lines l "
        "JOIN materials m ON m.id=l.material_id WHERE l.invoice_id=? ORDER BY l.id",
        (inv_id,),
    )
    for l in lines:
        for k in ("qty", "unit_price", "base_qty", "base_unit_cost"):
            l[k] = num(dec(l[k]))
        itype = l.get("item_type") or "food"
        l["item_type"] = itype
        l["item_type_label"] = materials.ITEM_TYPES.get(itype, itype)
        l["is_sarf_ambalaj"] = itype in ("consumable", "packaging")
        l["current_stock"] = num(dec(l["current_stock"]))
        l["is_critical"] = materials.is_critical_level(l["current_stock"], l["critical_stock"])
    inv["lines"] = lines
    inv["sarf_ambalaj_line_count"] = sum(1 for l in lines if l["is_sarf_ambalaj"])
    inv["movements"] = stock.list_movements(tx, invoice_id=inv_id, limit=300)
    return inv


def list_invoices(tx, limit: int = 100, *, company_id: int | None = None,
                  event_id: int | None = None, doc_type: str | None = None,
                  status: str | None = None, item_type: str | None = None,
                  search: str = "") -> list[dict]:
    limit = max(1, min(int(limit), 500))
    sql = (
        "SELECT i.*, c.name company_name, c.name supplier_name, i.company_id supplier_id, "
        "e.code event_code, e.name event_name, "
        "(SELECT COUNT(*) FROM invoice_lines il JOIN materials m ON m.id=il.material_id "
        " WHERE il.invoice_id=i.id AND m.item_type IN ('consumable','packaging')) sarf_ambalaj_line_count "
        "FROM invoices i "
        "JOIN companies c ON c.id=i.company_id "
        "LEFT JOIN events e ON e.id=i.event_id "
        "WHERE 1=1"
    )
    params: list = []
    if company_id is not None:
        sql += " AND i.company_id=?"
        params.append(company_id)
    if event_id is not None:
        sql += " AND i.event_id=?"
        params.append(event_id)
    if doc_type:
        sql += " AND i.doc_type=?"
        params.append(doc_type)
    if status:
        sql += " AND i.status=?"
        params.append(status)
    if item_type:
        it_sql, it_params = materials._item_type_sql(item_type, "m2.item_type")
        sql += f" AND EXISTS (SELECT 1 FROM invoice_lines il2 JOIN materials m2 ON m2.id=il2.material_id WHERE il2.invoice_id=i.id{it_sql})"
        params += it_params
    if search:
        sql += " AND (i.invoice_no LIKE ? OR c.name LIKE ? OR i.note LIKE ?)"
        q = f"%{search[:50]}%"
        params += [q, q, q]
    return tx.all(sql + " ORDER BY i.invoice_date DESC, i.id DESC LIMIT ?", params + [limit])


def summarize_invoices(tx) -> dict:
    posted_in = tx.one(
        "SELECT COUNT(*) cnt, COALESCE(SUM(CAST(grand_total AS REAL)), 0) tot FROM invoices "
        "WHERE status='posted' AND doc_type IN ('invoice','goods_receipt')"
    )
    sarf_in = tx.one(
        "SELECT COUNT(*) cnt FROM invoice_lines il "
        "JOIN invoices i ON i.id=il.invoice_id "
        "JOIN materials m ON m.id=il.material_id "
        "WHERE i.status='posted' AND i.doc_type IN ('invoice','goods_receipt') "
        "AND m.item_type IN ('consumable','packaging')"
    )
    posted_in_exact = sum(
        (dec(r["grand_total"]) for r in tx.all(
            "SELECT grand_total FROM invoices WHERE status='posted' AND doc_type IN ('invoice','goods_receipt')"
        )),
        util.ZERO,
    )
    sarf_net_exact = sum(
        (dec(r["line_net"]) for r in tx.all(
            "SELECT il.line_net FROM invoice_lines il "
            "JOIN invoices i ON i.id=il.invoice_id "
            "JOIN materials m ON m.id=il.material_id "
            "WHERE i.status='posted' AND i.doc_type IN ('invoice','goods_receipt') "
            "AND m.item_type IN ('consumable','packaging')"
        )),
        util.ZERO,
    )
    return {
        "purchase_invoice_count": posted_in["cnt"],
        "purchase_grand_total": fmt(posted_in_exact, util.MONEY_PLACES),
        "sarf_ambalaj_entry_lines": sarf_in["cnt"],
        "sarf_ambalaj_entry_net": fmt(sarf_net_exact, util.MONEY_PLACES),
    }
