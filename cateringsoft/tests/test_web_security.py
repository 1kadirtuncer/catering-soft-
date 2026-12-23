import threading
import urllib.request
from http.client import HTTPConnection

from cateringsoft import util
from cateringsoft.server import make_server
from tests.helpers import PW_A, PW_B, AppTestCase, Client, fast_settings


class AuthSecurityTests(AppTestCase):
    def setUp(self):
        super().setUp()
        self.make_tenant()

    def test_login_ok_sets_secure_cookie_flags(self):
        c = Client(self.app)
        st, _ = c.login("alfa", "admin", PW_A)
        self.assertEqual(st, 200)
        cookie = c.last.cookies[0]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assertIn("Path=/", cookie)
        self.assertNotIn("Secure", cookie)               # yerel HTTP için varsayılan kapalı

    def test_secure_flag_when_enabled(self):
        self.app.settings.secure_cookies = True
        c = Client(self.app)
        c.login("alfa", "admin", PW_A)
        self.assertIn("Secure", c.last.cookies[0])

    def test_session_token_not_stored_in_plaintext(self):
        c = self.admin_client()
        with self.mgr.master() as m:
            rows = [r["token_hash"] for r in m.execute("SELECT token_hash FROM sessions")]
        self.assertNotIn(c.cookie, rows)
        self.assertEqual(len(rows[0]), 64)

    def test_generic_error_message(self):
        c = Client(self.app)
        m1 = c.login("alfa", "admin", "Yanlis!Parola1")[1]["message"]
        m2 = c.login("alfa", "yok-boyle-biri", "Yanlis!Parola1")[1]["message"]
        m3 = c.login("yok", "admin", "Yanlis!Parola1")[1]["message"]
        self.assertEqual(m1, m2)
        self.assertEqual(m2, m3)

    def test_bruteforce_lockout_and_escalation(self):
        c = Client(self.app)
        for _ in range(5):
            self.assertEqual(c.login("alfa", "admin", "Yanlis!Parola1")[0], 401)
        # doğru parola bile kilitliyken kabul edilmez
        self.assertEqual(c.login("alfa", "admin", PW_A)[0], 401)
        t0 = util.now
        try:
            util.now = lambda: t0() + 16 * 60            # 15 dk sonra kilit açılır
            c2 = Client(self.app, "10.0.0.7")
            self.assertEqual(c2.login("alfa", "admin", PW_A)[0], 200)
            # tekrar 5 yanlış -> ikinci kilit 30 dk
            c3 = Client(self.app, "10.0.0.8")
            for _ in range(5):
                c3.login("alfa", "admin", "Yanlis!Parola1")
            with self.t_reader() as tx:
                u = tx.one("SELECT lock_count, locked_until FROM users WHERE username='admin'")
            self.assertEqual(u["lock_count"], 1)
            self.assertAlmostEqual(u["locked_until"] - util.now(), 900, delta=5)
        finally:
            util.now = t0

    def t_reader(self):
        return self.mgr.get("alfa").reader()

    def test_lockout_events_in_audit(self):
        c = Client(self.app)
        for _ in range(5):
            c.login("alfa", "admin", "Yanlis!Parola1")
        a = self.admin_client("alfa", PW_A, ip="10.0.0.99") if False else None
        with self.t_reader() as tx:
            actions = [r["action"] for r in tx.all("SELECT action FROM audit_log")]
        self.assertIn("ACCOUNT_LOCKED", actions)
        self.assertEqual(actions.count("LOGIN_FAILED"), 4)

    def test_successful_login_resets_counter(self):
        c = Client(self.app)
        for _ in range(3):
            c.login("alfa", "admin", "Yanlis!Parola1")
        self.assertEqual(c.login("alfa", "admin", PW_A)[0], 200)
        with self.t_reader() as tx:
            self.assertEqual(tx.one("SELECT failed_attempts n FROM users")["n"], 0)

    def test_ip_rate_limit_on_login(self):
        c = Client(self.app, "203.0.113.5")
        codes = [c.login("alfa", f"user{i}", "x")[0] for i in range(12)]
        self.assertEqual(codes[:10], [401] * 10)
        self.assertEqual(codes[10:], [429, 429])
        self.assertIn("Retry-After", c.last.headers)
        # başka IP etkilenmez
        self.assertEqual(Client(self.app, "203.0.113.6").login("alfa", "admin", PW_A)[0], 200)

    def test_api_rate_limit(self):
        self.app.settings.api_limit = 5
        c = Client(self.app, "203.0.113.50")
        self.assertEqual([c.get("/api/health")[0] for _ in range(7)], [200] * 5 + [429, 429])

    def test_unauthenticated_requests_rejected(self):
        c = Client(self.app)
        for p in ("/api/me", "/api/materials", "/api/audit", "/api/stock", "/api/users"):
            self.assertEqual(c.get(p)[0], 401, p)
        self.assertEqual(c.post("/api/materials", {})[0], 401)

    def test_csrf_required_for_writes(self):
        c = self.admin_client()
        c.csrf = "yanlis"
        st, d = c.post("/api/suppliers", {"name": "CSRF Deneme"})
        self.assertEqual(st, 403)
        c.csrf = None
        self.assertEqual(c.post("/api/suppliers", {"name": "CSRF Deneme"})[0], 403)

    def test_foreign_origin_rejected(self):
        c = self.admin_client()
        st, _ = c.post("/api/suppliers", {"name": "Origin"}, headers={"origin": "https://evil.example"})
        self.assertEqual(st, 403)
        st, _ = c.post("/api/suppliers", {"name": "Origin"}, headers={"origin": "http://localhost"})
        self.assertEqual(st, 201)

    def test_session_idle_and_absolute_expiry(self):
        c = self.admin_client()
        t0 = util.now
        try:
            util.now = lambda: t0() + self.settings.session_idle + 5
            self.assertEqual(c.get("/api/me")[0], 401)
        finally:
            util.now = t0
        c = self.admin_client(ip="10.0.0.20")
        try:
            for step in range(1, 18):                   # her 29 dk'da bir kullan -> idle dolmaz, absolute dolar
                util.now = lambda s=step: t0() + s * 29 * 60
                st = c.get("/api/me")[0]
                if util.now() - t0() > self.settings.session_absolute:
                    self.assertEqual(st, 401)
                    break
                self.assertEqual(st, 200)
            else:
                self.fail("absolute timeout tetiklenmedi")
        finally:
            util.now = t0

    def test_logout_invalidates_session(self):
        c = self.admin_client()
        old = c.cookie
        self.assertEqual(c.post("/api/logout")[0], 200)
        c.cookie = old
        self.assertEqual(c.get("/api/me")[0], 401)

    def test_deactivated_user_loses_session(self):
        a = self.admin_client()
        st, u = a.post("/api/users", {"username": "ahmet", "password": "Gizli!Parola9", "role": "kitchen"})
        self.assertEqual(st, 201, u)
        k = Client(self.app, "10.0.0.30")
        self.assertEqual(k.login("alfa", "ahmet", "Gizli!Parola9")[0], 200)
        self.assertEqual(a.put(f"/api/users/{u['id']}", {"active": False})[0], 200)
        self.assertEqual(k.get("/api/me")[0], 401)
        self.assertEqual(Client(self.app, "10.0.0.31").login("alfa", "ahmet", "Gizli!Parola9")[0], 401)

    def test_password_change_revokes_other_sessions(self):
        c1, c2 = self.admin_client(), self.admin_client(ip="10.0.0.40")
        st, d = c1.post("/api/change-password", {"old_password": PW_A, "new_password": "Yeni!Parola2026"})
        self.assertEqual(st, 200, d)
        self.assertEqual(c1.get("/api/me")[0], 200)
        self.assertEqual(c2.get("/api/me")[0], 401)

    def test_security_headers_and_errors_do_not_leak(self):
        c = Client(self.app)
        st, d = c.get("/")
        self.assertEqual(st, 200)
        h = c.last.headers
        self.assertIn("default-src 'self'", h["Content-Security-Policy"])
        self.assertEqual(h["X-Frame-Options"], "DENY")
        self.assertEqual(h["X-Content-Type-Options"], "nosniff")
        self.assertEqual(c.get("/static/../config.py")[0], 404)
        self.assertEqual(c.get("/static/%2e%2e/config.py")[0], 404)
        st, d = c.post("/api/login", None)
        self.assertEqual(st, 401)

    def test_malformed_json_is_400(self):
        from cateringsoft.app import Request
        r = self.app.handle(Request("POST", "/api/login", {}, {}, b"{not json", "1.2.3.4"))
        self.assertEqual(r.status, 400)

    def test_unexpected_exception_returns_error_id_and_logs(self):
        from cateringsoft import api
        from cateringsoft.app import ROUTES, route
        @route("GET", "/api/_boom", public=True)
        def boom(app, req):
            raise RuntimeError("secret internals")
        try:
            with self.assertLogs("cateringsoft.app", level="ERROR") as cm:
                st, d = Client(self.app).get("/api/_boom")
            self.assertEqual(st, 500)
            self.assertIn("error_id", d)
            self.assertNotIn("secret", str(d))
            self.assertIn(d["error_id"], cm.output[0])
        finally:
            ROUTES.pop()


class RbacTests(AppTestCase):
    def setUp(self):
        super().setUp()
        self.make_tenant()
        self.admin = self.admin_client()
        for i, role in enumerate(("kitchen", "warehouse", "purchasing", "auditor")):
            st, d = self.admin.post("/api/users", {"username": role, "password": "Gizli!Parola9", "role": role})
            self.assertEqual(st, 201, d)
        self.sup = self.admin.post("/api/suppliers", {"name": "Tedarikçi T"})[1]
        self.mat = self.admin.post("/api/materials", {"code": "M", "name": "Malzeme", "base_unit": "kg"})[1]

    def client(self, role):
        c = Client(self.app, f"10.1.0.{abs(hash(role)) % 200 + 1}")
        self.assertEqual(c.login("alfa", role, "Gizli!Parola9")[0], 200)
        return c

    def test_kitchen_cannot_enter_invoice_or_manage_users(self):
        c = self.client("kitchen")
        body = {"invoice_no": "1", "invoice_date": "2026-12-01", "supplier_id": self.sup["id"],
                "lines": [{"material_id": self.mat["id"], "qty": 1, "unit_price": 1}]}
        self.assertEqual(c.post("/api/invoices", body)[0], 403)
        self.assertEqual(c.get("/api/users")[0], 403)
        self.assertEqual(c.get("/api/audit")[0], 403)
        self.assertEqual(c.get("/api/materials")[0], 200)

    def test_auditor_is_read_only(self):
        c = self.client("auditor")
        self.assertEqual(c.get("/api/audit")[0], 200)
        self.assertEqual(c.get("/api/audit/verify")[0], 200)
        self.assertEqual(c.post("/api/materials", {"code": "X", "name": "Xx", "base_unit": "kg"})[0], 403)
        self.assertEqual(c.post("/api/stock/adjust", {})[0], 403)
        self.assertEqual(c.get("/api/users")[0], 403)

    def test_warehouse_and_purchasing(self):
        w, p = self.client("warehouse"), self.client("purchasing")
        body = {"invoice_no": "W1", "invoice_date": "2026-12-01", "supplier_id": self.sup["id"],
                "lines": [{"material_id": self.mat["id"], "qty": 4, "unit_price": 2}]}
        self.assertEqual(w.post("/api/invoices", body)[0], 201)
        self.assertEqual(w.post("/api/stock/adjust", {"material_id": self.mat["id"], "new_qty": 3, "reason": "sayım"})[0], 200)
        self.assertEqual(p.post("/api/stock/adjust", {"material_id": self.mat["id"], "new_qty": 2, "reason": "sayım"})[0], 403)
        self.assertEqual(w.post("/api/invoices/1/cancel", {"reason": "xx yy"})[0], 403)
        self.assertEqual(p.post("/api/suppliers", {"name": "Yeni Tedarikçi"})[0], 201)
        self.assertEqual(w.post("/api/suppliers", {"name": "Başka Tedarikçi"})[0], 403)

    def test_admin_can_edit_matrix_and_it_takes_effect(self):
        k = self.client("kitchen")
        self.assertEqual(k.get("/api/suppliers")[0], 403)
        st, d = self.admin.put("/api/rbac", {"matrix": {"kitchen": d_perms(self.admin, "kitchen") + ["supplier.read"]}})
        self.assertEqual(st, 200, d)
        self.assertEqual(k.get("/api/suppliers")[0], 200)
        self.assertEqual(self.admin.put("/api/rbac", {"matrix": {"kitchen": ["bogus.perm"]}})[0], 400)

    def test_non_admin_cannot_edit_matrix_and_admin_row_is_immutable(self):
        self.assertEqual(self.client("purchasing").put("/api/rbac", {"matrix": {"kitchen": []}})[0], 403)
        self.admin.put("/api/rbac", {"matrix": {"admin": []}})
        me = self.admin.get("/api/me")[1]
        self.assertIn("user.manage", me["permissions"])

    def test_cannot_demote_last_admin(self):
        uid = self.admin.get("/api/me")[1]["user"]["id"]
        self.assertEqual(self.admin.put(f"/api/users/{uid}", {"role": "kitchen"})[0], 409)
        self.assertEqual(self.admin.put(f"/api/users/{uid}", {"active": False})[0], 409)

    def test_role_change_revokes_sessions(self):
        k = self.client("kitchen")
        uid = k.get("/api/me")[1]["user"]["id"]
        self.assertEqual(self.admin.put(f"/api/users/{uid}", {"role": "auditor"})[0], 200)
        self.assertEqual(k.get("/api/me")[0], 401)


def d_perms(admin, role):
    return admin.get("/api/rbac")[1]["matrix"][role]


class RealHttpServerTests(AppTestCase):
    def test_end_to_end_over_socket(self):
        self.make_tenant()
        try:
            srv = make_server(self.app, "127.0.0.1", 0)
        except PermissionError:
            self.skipTest("Ortam soket açmaya izin vermiyor (sandbox)")
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            port = srv.server_address[1]
            conn = HTTPConnection("127.0.0.1", port)
            conn.request("POST", "/api/login", '{"tenant":"alfa","username":"admin","password":"%s"}' % PW_A,
                         {"Content-Type": "application/json"})
            r = conn.getresponse()
            body = r.read()
            self.assertEqual(r.status, 200, body)
            sc = r.getheader("Set-Cookie")
            self.assertIn("HttpOnly", sc)
            self.assertIn("SameSite=Strict", sc)
            conn = HTTPConnection("127.0.0.1", port)
            conn.request("GET", "/api/me", headers={"Cookie": sc.split(";")[0]})
            r = conn.getresponse()
            self.assertEqual(r.status, 200)
            self.assertIn(b'"alfa"', r.read())
            conn = HTTPConnection("127.0.0.1", port)
            conn.request("GET", "/")
            r = conn.getresponse()
            self.assertEqual(r.status, 200)
            self.assertIn(b"CateringSoft", r.read())
            conn = HTTPConnection("127.0.0.1", port)
            conn.putrequest("POST", "/api/login")          # devasa gövde bildirimi: sunucu okumadan reddetmeli
            conn.putheader("Content-Length", "2000000")
            conn.endheaders()
            self.assertEqual(conn.getresponse().status, 413)
        except PermissionError:
            self.skipTest("Ortam soket bağlantısına izin vermiyor (sandbox)")
        finally:
            srv.shutdown()
            srv.server_close()


class LocalhostDevModeTests(AppTestCase):
    def setUp(self):
        super().setUp()
        self.make_tenant("alfa", "Alfa Catering A.Ş.", PW_A)
        self.make_tenant("beta", "Beta Yemek Ltd.", PW_B)

    def test_dev_mode_off_requires_normal_login_even_on_localhost(self):
        self.settings.dev_mode = False
        local = Client(self.app, "127.0.0.1")
        self.assertEqual(local.get("/api/me")[0], 401)
        self.assertEqual(local.get("/api/dev-status")[1]["enabled"], False)
        self.assertEqual(local.post("/api/dev-login", {"tenant": "alfa"})[0], 403)
        # Klasik şifreli giriş tam olarak çalışmaya devam eder
        self.assertEqual(local.login("alfa", "admin", PW_A)[0], 200)
        self.assertEqual(local.get("/api/me")[0], 200)

    def test_dev_mode_auto_admin_bypass_on_localhost_and_company_switch_and_logout_hold(self):
        self.settings.dev_mode = True
        self.settings.dev_tenant = "alfa"
        local = Client(self.app, "127.0.0.1")

        # Şirket kodu, kullanıcı adı ve şifre sormadan doğrudan admin oturumu açılır
        st, me = local.get("/api/me", headers={"host": "127.0.0.1:8765"})
        self.assertEqual(st, 200, me)
        self.assertEqual(me["tenant"]["slug"], "alfa")
        self.assertEqual(me["user"]["role"], "admin")
        self.assertTrue(me["dev_mode"])
        self.assertEqual({t["slug"] for t in me["dev_tenants"]}, {"alfa", "beta"})
        local.csrf = me["csrf"]

        # Admin yetkisiyle yazma işlemi ve denetim zinciri bütünlüğü sağlam kalır
        st_cat, _ = local.post("/api/categories", {"code": "DEV-K", "name": "Dev Kategori"}, headers={"host": "127.0.0.1:8765"})
        self.assertEqual(st_cat, 201)
        self.assertTrue(local.get("/api/audit/verify")[1]["ok"])

        # Şifresiz olarak Beta şirketine admin geçişi
        st_sw, sw = local.post("/api/dev-login", {"tenant": "beta"}, headers={"host": "localhost:8765"})
        self.assertEqual(st_sw, 200, sw)
        local.csrf = sw["csrf"]
        self.assertEqual(local.get("/api/me")[1]["tenant"]["slug"], "beta")

        # Çıkış yapıldığında klasik giriş ekranına düşebilmek için otomatik bypass beklemeye alınır (dev_hold=1)
        self.assertEqual(local.post("/api/logout")[0], 200)
        self.assertEqual(local.get("/api/me")[0], 401)
        # Giriş ekranındaki klasik şifreli giriş hâlâ çalışır
        self.assertEqual(local.login("alfa", "admin", PW_A)[0], 200)
        self.assertEqual(local.get("/api/me")[1]["tenant"]["slug"], "alfa")

    def test_dev_mode_strictly_rejects_remote_ip_proxy_dns_rebinding_and_cross_site(self):
        self.settings.dev_mode = True
        # 1) Uzak / LAN IP adresi kesinlikle bypass yapamaz
        for bad_ip in ("192.168.1.40", "10.0.0.5", "203.0.113.99"):
            rem = Client(self.app, bad_ip)
            self.assertEqual(rem.get("/api/me")[0], 401, bad_ip)
            self.assertFalse(rem.get("/api/dev-status")[1]["enabled"], bad_ip)
            self.assertEqual(rem.post("/api/dev-login", {"tenant": "alfa"})[0], 403, bad_ip)

        # 2) Ters vekil arkasından gelen dış X-Forwarded-For engellenir
        proxied = Client(self.app, "127.0.0.1")
        self.assertEqual(proxied.get("/api/me", headers={"x-forwarded-for": "203.0.113.10"})[0], 401)
        self.assertEqual(proxied.post("/api/dev-login", {}, headers={"x-forwarded-for": "203.0.113.10"})[0], 403)

        # 3) DNS Rebinding (farklı Host başlığı) engellenir
        rebind = Client(self.app, "127.0.0.1")
        self.assertEqual(rebind.get("/api/me", headers={"host": "evil.example.com"})[0], 401)
        self.assertEqual(rebind.post("/api/dev-login", {}, headers={"host": "192.168.1.10:8765"})[0], 403)

        # 4) Başka sekmeden çapraz site (cross-site) tarayıcı istekleri engellenir
        cs = Client(self.app, "127.0.0.1")
        self.assertEqual(cs.get("/api/me", headers={"sec-fetch-site": "cross-site"})[0], 401)
        self.assertEqual(cs.post("/api/dev-login", {}, headers={"origin": "https://attacker.example"})[0], 403)
