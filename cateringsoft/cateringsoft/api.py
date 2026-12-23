"""REST uç noktaları. Her uç nokta yetkisini açıkça `ctx.need(...)` ile ister."""
from __future__ import annotations

from . import auth, barcode, integrity, rbac, units
from .app import DEV_HOLD_COOKIE, Response, json_response, route
from .services import events, invoices, materials, production, recipes, reports, stock, users
from .util import PermissionDenied, ValidationError


def _int(v, name="id") -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        raise ValidationError(f"{name} geçersiz") from None


def _opt_int(v, name="id") -> int | None:
    return None if v in (None, "") else _int(v, name)


# ------------------------------------------------------------------ genel
@route("GET", "/api/health", public=True)
def health(app, req):
    return {"status": "ok"}


@route("GET", "/api/dev-status", public=True)
def dev_status(app, req):
    allowed = app.is_dev_bypass_allowed(req)
    tenants = [{"slug": t["slug"], "name": t["name"]} for t in app.mgr.list() if t["active"]] if allowed else []
    return {"enabled": allowed, "default_tenant": app.settings.dev_tenant if allowed else None, "tenants": tenants}


@route("POST", "/api/dev-login", public=True)
def dev_login_ep(app, req):
    if not app.is_dev_bypass_allowed(req):
        raise PermissionDenied("Geliştirici modu kapalı veya yalnızca localhost / 127.0.0.1 üzerinden kullanılabilir")
    body = req.json()
    res = auth.dev_login(app, body.get("tenant"), req.ip)
    resp = json_response(200, {"ok": True, "csrf": res["csrf"], "tenant": res["tenant"].slug})
    resp.cookies.append(app.cookie_header(res["token"], app.settings.session_absolute))
    if DEV_HOLD_COOKIE in req.cookies:
        resp.cookies.append(app.cookie_header("", 0, name=DEV_HOLD_COOKIE))
    return resp


@route("POST", "/api/login", public=True)
def login(app, req):
    s = app.settings
    app.limiter.hit("login:" + req.ip, s.login_limit, s.login_window)
    body = req.json()
    res = auth.login(app, body.get("tenant"), body.get("username"), body.get("password"), req.ip)
    resp = json_response(200, {"ok": True, "csrf": res["csrf"]})
    resp.cookies.append(app.cookie_header(res["token"], s.session_absolute))
    if DEV_HOLD_COOKIE in req.cookies:
        resp.cookies.append(app.cookie_header("", 0, name=DEV_HOLD_COOKIE))
    return resp


@route("POST", "/api/logout")
def logout(app, req, ctx):
    with ctx.tenant.tx(ctx.actor) as tx:
        tx.audit("LOGOUT", "users", ctx.user["id"], {})
    app.sessions.destroy(ctx.token)
    resp = json_response(200, {"ok": True})
    resp.cookies.append(app.cookie_header("", 0))
    if app.is_dev_bypass_allowed(req):
        resp.cookies.append(app.cookie_header("1", app.settings.session_absolute, name=DEV_HOLD_COOKIE))
    return resp


@route("GET", "/api/me")
def me(app, req, ctx):
    alarm = None
    if "audit.read" in ctx.perms and ctx.tenant.slug in app.alarms:
        a = app.alarms[ctx.tenant.slug]
        alarm = {"audit_issues": len(a["audit"]["issues"]), "data_issues": len(a["data_issues"])}
    dev_ok = app.is_dev_bypass_allowed(req)
    dev_tenants = [{"slug": t["slug"], "name": t["name"]} for t in app.mgr.list() if t["active"]] if dev_ok else []
    return {"user": users.public(ctx.user), "tenant": {"slug": ctx.tenant.slug, "name": ctx.tenant.name},
            "permissions": sorted(ctx.perms), "csrf": ctx.session["csrf"], "integrity_alarm": alarm,
            "role_label": rbac.ROLES.get(ctx.user["role"], ctx.user["role"]),
            "dev_mode": dev_ok, "dev_tenants": dev_tenants}


@route("POST", "/api/change-password")
def change_password(app, req, ctx):
    b = req.json()
    with ctx.tenant.tx(ctx.actor) as tx:
        users.change_own_password(tx, app.settings, ctx.user["id"], b.get("old_password"), b.get("new_password"))
    app.sessions.destroy_user(ctx.tenant.slug, ctx.user["id"], except_token=ctx.token)
    return {"ok": True}


# ------------------------------------------------------------------ birimler
@route("GET", "/api/units")
def units_get(app, req, ctx):
    with ctx.tenant.reader(ctx.actor) as tx:
        std_map = units.standard_map(tx)
        return {
            "base_units": units.BASE_UNITS,
            "dimensions": units.DIMENSIONS,
            "standard": {u: {"base": b, "factor": str(f)} for u, (b, f) in std_map.items()},
            "items": units.list_units(tx, req.arg("all") == "1"),
        }


@route("POST", "/api/units")
def units_create(app, req, ctx):
    ctx.need("material.write")
    with ctx.tenant.tx(ctx.actor) as tx:
        return 201, units.create_unit(tx, req.json())


@route("PUT", "/api/units/<uid>")
def units_update(app, req, ctx, uid):
    ctx.need("material.write")
    with ctx.tenant.tx(ctx.actor) as tx:
        return units.update_unit(tx, _int(uid), req.json())


# --------------------------------------------------------------- kategoriler
@route("GET", "/api/categories")
def categories_list(app, req, ctx):
    ctx.need("material.read")
    with ctx.tenant.reader(ctx.actor) as tx:
        return {"items": materials.list_categories(tx, req.arg("all") == "1")}


@route("POST", "/api/categories")
def categories_create(app, req, ctx):
    ctx.need("material.write")
    with ctx.tenant.tx(ctx.actor) as tx:
        return 201, materials.create_category(tx, req.json())


@route("PUT", "/api/categories/<cid>")
def categories_update(app, req, ctx, cid):
    ctx.need("material.write")
    with ctx.tenant.tx(ctx.actor) as tx:
        return materials.update_category(tx, _int(cid), req.json())


# ------------------------------------------------------- ürünler / malzemeler
@route("GET", "/api/materials")
@route("GET", "/api/products")
def materials_list(app, req, ctx):
    ctx.need("material.read")
    cid = _opt_int(req.arg("category_id"), "category_id")
    crit_only = req.arg("critical") == "1"
    with ctx.tenant.reader(ctx.actor) as tx:
        items = materials.list_materials(
            tx,
            req.arg("q", ""),
            req.arg("all") == "1",
            category_id=cid,
            critical_only=crit_only,
            base_unit=req.arg("base_unit"),
            status=req.arg("status"),
            item_type=req.arg("item_type"),
        )
        return {
            "items": items,
            "summary": materials.summarize_materials(items),
            "item_types": materials.ITEM_TYPES,
        }


@route("POST", "/api/materials")
@route("POST", "/api/products")
def materials_create(app, req, ctx):
    ctx.need("material.write")
    b = req.json()
    if b.get("initial_stock") not in (None, "", 0, "0"):
        ctx.need("stock.move")
    with ctx.tenant.tx(ctx.actor) as tx:
        return 201, materials.create_material(tx, b)


@route("GET", "/api/materials/<mid>")
@route("GET", "/api/products/<mid>")
def materials_get(app, req, ctx, mid):
    ctx.need("material.read")
    with_movs = req.arg("movements") == "1" and "stock.read" in ctx.perms
    with ctx.tenant.reader(ctx.actor) as tx:
        return materials.get_material(tx, _int(mid), with_movements=with_movs)


@route("PUT", "/api/materials/<mid>")
@route("PUT", "/api/products/<mid>")
def materials_update(app, req, ctx, mid):
    ctx.need("material.write")
    with ctx.tenant.tx(ctx.actor) as tx:
        return materials.update_material(tx, _int(mid), req.json())


@route("POST", "/api/materials/<mid>/units")
@route("POST", "/api/products/<mid>/units")
def materials_add_unit(app, req, ctx, mid):
    ctx.need("material.write")
    b = req.json()
    with ctx.tenant.tx(ctx.actor) as tx:
        materials.add_unit(tx, _int(mid), b.get("unit"), b.get("factor"))
        return 201, materials.get_material(tx, _int(mid))


@route("DELETE", "/api/materials/<mid>/units/<unit>")
@route("DELETE", "/api/products/<mid>/units/<unit>")
def materials_remove_unit(app, req, ctx, mid, unit):
    ctx.need("material.write")
    with ctx.tenant.tx(ctx.actor) as tx:
        return materials.remove_unit(tx, _int(mid), unit)


# --------------------------------------------------- firmalar / tedarikçiler
@route("GET", "/api/companies")
def companies_list(app, req, ctx):
    ctx.need("supplier.read")
    include_inactive = req.arg("active") != "1"
    with ctx.tenant.reader(ctx.actor) as tx:
        return {
            "items": materials.list_companies(tx, req.arg("type"), req.arg("q", ""), include_inactive),
            "company_types": materials.COMPANY_TYPES,
        }


@route("POST", "/api/companies")
def companies_create(app, req, ctx):
    ctx.need("supplier.write")
    with ctx.tenant.tx(ctx.actor) as tx:
        return 201, materials.create_company(tx, req.json())


@route("GET", "/api/companies/<cid>")
def companies_get(app, req, ctx, cid):
    ctx.need("supplier.read")
    with ctx.tenant.reader(ctx.actor) as tx:
        return materials.get_company(tx, _int(cid))


@route("PUT", "/api/companies/<cid>")
def companies_update(app, req, ctx, cid):
    ctx.need("supplier.write")
    with ctx.tenant.tx(ctx.actor) as tx:
        return materials.update_company(tx, _int(cid), req.json())


@route("GET", "/api/suppliers")
def suppliers_list(app, req, ctx):
    ctx.need("supplier.read")
    with ctx.tenant.reader(ctx.actor) as tx:
        return {"items": materials.list_suppliers(tx)}


@route("POST", "/api/suppliers")
def suppliers_create(app, req, ctx):
    ctx.need("supplier.write")
    with ctx.tenant.tx(ctx.actor) as tx:
        return 201, materials.create_supplier(tx, req.json())


@route("PUT", "/api/suppliers/<sid>")
def suppliers_update(app, req, ctx, sid):
    ctx.need("supplier.write")
    with ctx.tenant.tx(ctx.actor) as tx:
        return materials.update_supplier(tx, _int(sid), req.json())


# --------------------------------------------------------------- etkinlikler
@route("GET", "/api/events")
def events_list(app, req, ctx):
    ctx.need("event.read")
    limit = _int(req.arg("limit", 100), "limit")
    cid = _opt_int(req.arg("company_id"), "company_id")
    with ctx.tenant.reader(ctx.actor) as tx:
        return {
            "items": events.list_events(
                tx, limit,
                status=req.arg("status"),
                event_type=req.arg("event_type"),
                company_id=cid,
                date_from=req.arg("date_from"),
                date_to=req.arg("date_to"),
                search=req.arg("q", ""),
            ),
            "event_types": events.EVENT_TYPES,
            "summary": events.summarize_events(tx),
        }


@route("POST", "/api/events")
def events_create(app, req, ctx):
    ctx.need("event.write")
    b = req.json()
    if b.get("dispatch"):
        ctx.need("event.dispatch")
    with ctx.tenant.tx(ctx.actor) as tx:
        return 201, events.create_event(tx, b)


@route("GET", "/api/events/<eid>")
def events_get(app, req, ctx, eid):
    ctx.need("event.read")
    with ctx.tenant.reader(ctx.actor) as tx:
        return events.get_event(tx, _int(eid))


@route("PUT", "/api/events/<eid>")
def events_update(app, req, ctx, eid):
    ctx.need("event.write")
    with ctx.tenant.tx(ctx.actor) as tx:
        return events.update_event(tx, _int(eid), req.json())


@route("POST", "/api/events/<eid>/items")
def events_add_item(app, req, ctx, eid):
    ctx.need("event.write")
    with ctx.tenant.tx(ctx.actor) as tx:
        return 201, events.add_event_item(tx, _int(eid), req.json())


@route("DELETE", "/api/events/<eid>/items/<iid>")
def events_remove_item(app, req, ctx, eid, iid):
    ctx.need("event.write")
    with ctx.tenant.tx(ctx.actor) as tx:
        return events.remove_event_item(tx, _int(eid), _int(iid, "item_id"))


@route("POST", "/api/events/<eid>/dispatch")
def events_dispatch(app, req, ctx, eid):
    ctx.need("event.dispatch")
    b = req.json()
    with ctx.tenant.tx(ctx.actor) as tx:
        return events.dispatch_event(tx, _int(eid), movement_date=b.get("movement_date"), note=b.get("note", ""))


@route("POST", "/api/events/<eid>/return")
def events_return(app, req, ctx, eid):
    ctx.need("event.dispatch")
    with ctx.tenant.tx(ctx.actor) as tx:
        return events.return_from_event(tx, _int(eid), req.json())


@route("POST", "/api/events/<eid>/cancel")
def events_cancel(app, req, ctx, eid):
    ctx.need("event.cancel")
    with ctx.tenant.tx(ctx.actor) as tx:
        return events.cancel_event(tx, _int(eid), req.json().get("reason"))


# ----------------------------------------------------------------- faturalar
@route("GET", "/api/invoices")
def invoices_list(app, req, ctx):
    ctx.need("invoice.read")
    limit = _int(req.arg("limit", 100), "limit")
    cid = _opt_int(req.arg("company_id"), "company_id")
    eid = _opt_int(req.arg("event_id"), "event_id")
    with ctx.tenant.reader(ctx.actor) as tx:
        return {
            "items": invoices.list_invoices(
                tx, limit,
                company_id=cid, event_id=eid, doc_type=req.arg("doc_type"),
                status=req.arg("status"), item_type=req.arg("item_type"), search=req.arg("q", ""),
            ),
            "summary": invoices.summarize_invoices(tx),
        }


@route("POST", "/api/invoices")
def invoices_create(app, req, ctx):
    ctx.need("invoice.create")
    with ctx.tenant.tx(ctx.actor) as tx:
        return 201, invoices.create_invoice(tx, req.json())


@route("POST", "/api/invoices/import")
def invoices_import(app, req, ctx):
    ctx.need("invoice.create")
    b = req.json()
    auto_comp = bool(b.get("auto_create_company"))
    if auto_comp:
        ctx.need("supplier.write")
    with ctx.tenant.tx(ctx.actor) as tx:
        return 201, invoices.import_invoices(tx, b, allow_auto_company=auto_comp)


@route("GET", "/api/invoices/<iid>")
def invoices_get(app, req, ctx, iid):
    ctx.need("invoice.read")
    with ctx.tenant.reader(ctx.actor) as tx:
        return invoices.get_invoice(tx, _int(iid))


@route("POST", "/api/invoices/<iid>/cancel")
def invoices_cancel(app, req, ctx, iid):
    ctx.need("invoice.cancel")
    with ctx.tenant.tx(ctx.actor) as tx:
        return invoices.cancel_invoice(tx, _int(iid), req.json().get("reason"))


# ------------------------------------------------------------------ reçeteler
@route("GET", "/api/recipes")
def recipes_list(app, req, ctx):
    ctx.need("recipe.read")
    with ctx.tenant.reader(ctx.actor) as tx:
        return {"items": recipes.list_recipes(tx)}


@route("POST", "/api/recipes")
def recipes_create(app, req, ctx):
    ctx.need("recipe.write")
    with ctx.tenant.tx(ctx.actor) as tx:
        return 201, recipes.create_recipe(tx, req.json())


@route("GET", "/api/recipes/<rid>")
def recipes_get(app, req, ctx, rid):
    ctx.need("recipe.read")
    with ctx.tenant.reader(ctx.actor) as tx:
        return recipes.get_recipe(tx, _int(rid))


@route("PUT", "/api/recipes/<rid>")
def recipes_update(app, req, ctx, rid):
    ctx.need("recipe.write")
    with ctx.tenant.tx(ctx.actor) as tx:
        return recipes.update_recipe(tx, _int(rid), req.json())


# -------------------------------------------------------------------- üretim
@route("GET", "/api/production")
def production_list(app, req, ctx):
    ctx.need("production.read")
    eid = _opt_int(req.arg("event_id"), "event_id")
    with ctx.tenant.reader(ctx.actor) as tx:
        return {"items": production.list_orders(tx, event_id=eid)}


@route("POST", "/api/production")
def production_run(app, req, ctx):
    ctx.need("production.run")
    with ctx.tenant.tx(ctx.actor) as tx:
        return 201, production.produce(tx, req.json())


@route("GET", "/api/production/<pid>")
def production_get(app, req, ctx, pid):
    ctx.need("production.read")
    with ctx.tenant.reader(ctx.actor) as tx:
        return production.get_order(tx, _int(pid))


# -------------------------------------------------- stok & stok hareketleri
@route("GET", "/api/stock")
def stock_report(app, req, ctx):
    ctx.need("stock.read")
    cid = _opt_int(req.arg("category_id"), "category_id")
    crit_only = req.arg("critical") == "1"
    with ctx.tenant.reader(ctx.actor) as tx:
        return stock.stock_report(tx, category_id=cid, critical_only=crit_only, item_type=req.arg("item_type"))


@route("GET", "/api/stock/critical")
def stock_critical(app, req, ctx):
    ctx.need("stock.read")
    with ctx.tenant.reader(ctx.actor) as tx:
        return stock.stock_report(tx, critical_only=True, item_type=req.arg("item_type"))


@route("GET", "/api/stock/consumables")
def stock_consumables(app, req, ctx):
    """Sarf ve ambalaj malzemelerinin güncel stok ve kritik eşik kontrol raporu."""
    ctx.need("stock.read")
    with ctx.tenant.reader(ctx.actor) as tx:
        return stock.stock_report(tx, critical_only=req.arg("critical") == "1", item_type="sarf_ambalaj")


@route("GET", "/api/stock/movements")
def stock_movements(app, req, ctx):
    ctx.need("stock.read")
    with ctx.tenant.reader(ctx.actor) as tx:
        return stock.query_movements(
            tx,
            _opt_int(req.arg("material_id"), "material_id") or _opt_int(req.arg("product_id"), "product_id"),
            _int(req.arg("limit", 100), "limit"),
            offset=_int(req.arg("offset", 0), "offset"),
            category_id=_opt_int(req.arg("category_id"), "category_id"),
            company_id=_opt_int(req.arg("company_id"), "company_id"),
            invoice_id=_opt_int(req.arg("invoice_id"), "invoice_id"),
            event_id=_opt_int(req.arg("event_id"), "event_id"),
            direction=req.arg("direction"),
            kind=req.arg("kind"),
            date_from=req.arg("date_from"),
            date_to=req.arg("date_to"),
            search=req.arg("q", ""),
            item_type=req.arg("item_type"),
        )


@route("GET", "/api/stock/movements/<mid>")
def stock_movement_get(app, req, ctx, mid):
    ctx.need("stock.read")
    with ctx.tenant.reader(ctx.actor) as tx:
        return stock.get_movement(tx, _int(mid))


@route("POST", "/api/stock/movements")
def stock_movements_create(app, req, ctx):
    ctx.need("stock.move")
    b = req.json()
    if (b.get("kind") or "").strip().lower() in ("event_out", "event_return"):
        ctx.need("event.dispatch")
    with ctx.tenant.tx(ctx.actor) as tx:
        return 201, stock.record_movements(tx, b)


@route("POST", "/api/stock/adjust")
def stock_adjust(app, req, ctx):
    ctx.need("stock.adjust")
    with ctx.tenant.tx(ctx.actor) as tx:
        return stock.adjust(tx, req.json())


@route("GET", "/api/dashboard")
def dashboard(app, req, ctx):
    ctx.need("stock.read")
    with ctx.tenant.reader(ctx.actor) as tx:
        rep = stock.stock_report(tx)
        return {
            "material_count": len(rep["items"]),
            "product_count": len(rep["items"]),
            "category_count": tx.one("SELECT COUNT(*) n FROM categories WHERE active=1")["n"],
            "company_count": tx.one("SELECT COUNT(*) n FROM companies WHERE active=1")["n"],
            "event_count": tx.one("SELECT COUNT(*) n FROM events WHERE status<>'cancelled'")["n"],
            "planned_event_count": tx.one("SELECT COUNT(*) n FROM events WHERE status='planned'")["n"],
            "stock_value": rep["total_value"],
            "sarf_ambalaj_count": rep["sarf_ambalaj_count"],
            "sarf_ambalaj_value": rep["sarf_ambalaj_value"],
            "sarf_ambalaj_critical_count": rep["sarf_ambalaj_critical_count"],
            "critical_stock_count": rep["critical_count"],
            "low_stock": rep["critical_items"],
            "critical_items": rep["critical_items"],
            "recipe_count": tx.one("SELECT COUNT(*) n FROM recipes WHERE active=1")["n"],
            "invoice_count": tx.one("SELECT COUNT(*) n FROM invoices WHERE status='posted'")["n"],
            "recent_movements": stock.list_movements(tx, None, 8),
        }


# --------------------------------------- firma bazlı aylık tüketim raporları
def _report_kwargs(req) -> dict:
    raw_cid = req.arg("company_id")
    unassigned_only = raw_cid in ("0", "unassigned")
    cid = None if (unassigned_only or raw_cid in (None, "")) else _int(raw_cid, "company_id")
    return {
        "month": req.arg("month"),
        "year": req.arg("year"),
        "company_id": cid,
        "unassigned_only": unassigned_only,
        "include_unassigned": req.arg("include_unassigned", "1") != "0",
        "item_type": req.arg("item_type"),
        "category_id": _opt_int(req.arg("category_id"), "category_id"),
    }


@route("GET", "/api/reports/monthly-consumption")
def report_monthly_consumption(app, req, ctx):
    ctx.need("report.read")
    with ctx.tenant.reader(ctx.actor) as tx:
        return reports.monthly_company_consumption(tx, **_report_kwargs(req))


@route("GET", "/api/reports/monthly-consumption.csv")
def report_monthly_consumption_csv(app, req, ctx):
    ctx.need("report.read")
    kw = _report_kwargs(req)
    suffix = kw["month"] or kw["year"] or "tum_donemler"
    with ctx.tenant.reader(ctx.actor) as tx:
        csv_bytes = reports.monthly_company_consumption_csv(tx, **kw)
    return Response(
        200,
        csv_bytes,
        {
            "Content-Type": "text/csv; charset=utf-8",
            "Content-Disposition": f'attachment; filename="firma_aylik_tuketim_{suffix}.csv"',
            "Cache-Control": "no-store",
        },
    )


# -------------------------------------------------------------------- barkod
@route("POST", "/api/barcode/scan")
def barcode_scan(app, req, ctx):
    """Okuyucudan (veya elle simülasyondan) gelen barkodu doğrular ve ürünü bulur."""
    ctx.need("barcode.use")
    code = barcode.normalize(req.json().get("barcode"))
    if not (code.isdigit() and len(code) == 13):
        return {"valid": False, "message": "EAN-13 13 haneli rakamdan oluşmalı", "barcode": code, "material": None}
    if not barcode.is_valid_ean13(code):
        return {"valid": False, "barcode": code, "material": None,
                "message": f"Kontrol hanesi hatalı (beklenen: {barcode.check_digit(code[:12])})"}
    with ctx.tenant.reader(ctx.actor) as tx:
        m = materials.find_by_barcode(tx, code)
    return {"valid": True, "barcode": code, "material": m, "product": m,
            "message": "Ürün bulundu" if m else "Geçerli EAN-13 ancak kayıtlı ürün yok"}


@route("GET", "/api/barcode/generate")
def barcode_generate(app, req, ctx):
    ctx.need("barcode.use")
    return {"barcode": barcode.generate()}


# ------------------------------------------------------------- kullanıcılar
@route("GET", "/api/users")
def users_list(app, req, ctx):
    ctx.need("user.manage")
    with ctx.tenant.reader(ctx.actor) as tx:
        return {"items": users.list_users(tx), "roles": rbac.ROLES}


@route("POST", "/api/users")
def users_create(app, req, ctx):
    ctx.need("user.manage")
    b = req.json()
    with ctx.tenant.tx(ctx.actor) as tx:
        uid = users.create_user(tx, app.settings, b.get("username"), b.get("password"), b.get("role"),
                                b.get("full_name", ""), must_change=True)
        return 201, users.public(tx.get("users", uid))


@route("PUT", "/api/users/<uid>")
def users_update(app, req, ctx, uid):
    ctx.need("user.manage")
    b = req.json()
    with ctx.tenant.tx(ctx.actor) as tx:
        res = users.update_user(tx, _int(uid), b)
    if "role" in b or b.get("active") is False:
        app.sessions.destroy_user(ctx.tenant.slug, _int(uid))
    return res


@route("POST", "/api/users/<uid>/reset-password")
def users_reset(app, req, ctx, uid):
    ctx.need("user.manage")
    with ctx.tenant.tx(ctx.actor) as tx:
        users.admin_reset_password(tx, app.settings, _int(uid), req.json().get("new_password"))
    app.sessions.destroy_user(ctx.tenant.slug, _int(uid))
    return {"ok": True}


# ----------------------------------------------------------------------- rbac
@route("GET", "/api/rbac")
def rbac_get(app, req, ctx):
    ctx.need("user.manage")
    with ctx.tenant.reader(ctx.actor) as tx:
        return rbac.matrix(tx)


@route("PUT", "/api/rbac")
def rbac_put(app, req, ctx):
    ctx.need("rbac.manage")
    with ctx.tenant.tx(ctx.actor) as tx:
        rbac.set_matrix(tx, req.json().get("matrix") or {})
        return rbac.matrix(tx)


# -------------------------------------------------------------------- denetim
@route("GET", "/api/audit")
def audit_list(app, req, ctx):
    ctx.need("audit.read")
    limit = max(1, min(_int(req.arg("limit", 50), "limit"), 200))
    offset = max(0, _int(req.arg("offset", 0), "offset"))
    action = req.arg("action")
    with ctx.tenant.reader(ctx.actor) as tx:
        where, params = ("WHERE action=?", [action]) if action else ("", [])
        rows = tx.all(f"SELECT * FROM audit_log {where} ORDER BY id DESC LIMIT ? OFFSET ?", params + [limit, offset])
        total = tx.one(f"SELECT COUNT(*) n FROM audit_log {where}", params)["n"]
    return {"items": rows, "total": total}


@route("GET", "/api/audit/verify")
def audit_verify(app, req, ctx):
    ctx.need("audit.read")
    res = integrity.full_check(ctx.tenant, app.mgr.get_anchor(ctx.tenant.slug))
    if not res["ok"]:
        app.alarms[ctx.tenant.slug] = res
    else:
        app.alarms.pop(ctx.tenant.slug, None)
    return res
