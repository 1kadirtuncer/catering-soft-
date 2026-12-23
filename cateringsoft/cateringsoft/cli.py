"""Komut satırı: sunucu, şirket oluşturma, demo verisi, denetim doğrulama."""
from __future__ import annotations

import argparse
import getpass
import logging
import sys

from . import __version__
from .app import App
from .config import Settings
from .logging_setup import install_excepthooks, setup_logging
from .server import make_server


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="cateringsoft", description="CateringSoft - çok şirketli catering & stok yazılımı")
    ap.add_argument("--config", help="JSON ayar dosyası (varsayılan: config/settings.json)")
    ap.add_argument("--home", help="Veri klasörü (varsayılan: config/settings.json veya kullanıcı veri dizini)")
    dev_grp = ap.add_mutually_exclusive_group()
    dev_grp.add_argument("--dev", action="store_true", help="Geliştirici modunu aç (yalnızca localhost/127.0.0.1 şifresiz admin girişi)")
    dev_grp.add_argument("--no-dev", action="store_true", help="Geliştirici modunu kapat (standart parola girişini zorunlu tut)")
    ap.add_argument("--dev-tenant", help="Geliştirici modunda varsayılan şirket kodu (örn. alfa)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sv = sub.add_parser("serve", help="Web sunucusunu başlat")
    sv.add_argument("--host", default=None)
    sv.add_argument("--port", type=int, default=None)
    ct = sub.add_parser("create-tenant", help="Yeni şirket (izole veritabanı) oluştur")
    ct.add_argument("slug")
    ct.add_argument("name")
    ct.add_argument("--admin", default="admin")
    ct.add_argument("--password", help="verilmezse sorulur")
    sub.add_parser("seed-demo", help="alfa ve beta demo şirketlerini oluştur")
    sub.add_parser("list-tenants")
    vf = sub.add_parser("verify", help="Denetim zinciri + veri mühürlerini doğrula")
    vf.add_argument("slug", nargs="?")
    sub.add_parser("desktop", help="Masaüstü penceresini aç")
    sub.add_parser("version")
    a = ap.parse_args(argv)

    if a.cmd == "version":
        print(__version__)
        return 0
    if a.cmd == "desktop":
        from .desktop import main as desktop_main
        dev_override = True if a.dev else (False if a.no_dev else None)
        return desktop_main(a.home, a.config, dev_mode=dev_override, dev_tenant=a.dev_tenant)

    s = Settings.from_config(config_path=a.config, home=a.home)
    if a.dev:
        s.dev_mode = True
    elif a.no_dev:
        s.dev_mode = False
    if a.dev_tenant:
        s.dev_tenant = a.dev_tenant.strip().lower()
    s.ensure_dirs()
    setup_logging(s)
    install_excepthooks()
    app = App(s)

    if a.cmd == "serve":
        if a.host:
            s.host = a.host
        if a.port:
            s.port = a.port
        srv = make_server(app)
        app.start_watcher()
        print(f"CateringSoft çalışıyor: http://{s.host}:{srv.server_address[1]}  (durdurmak için Ctrl+C)")
        if s.dev_mode:
            print(f"⚡ Geliştirici Modu AKTİF (yalnızca localhost / 127.0.0.1 -> '{s.dev_tenant}' admin şifresiz giriş)")
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            app.stop()
            srv.server_close()
    elif a.cmd == "create-tenant":
        pw = a.password or getpass.getpass("Yönetici parolası: ")
        app.mgr.create_tenant(a.slug, a.name, a.admin, pw)
        print(f"Şirket oluşturuldu: {a.slug}")
    elif a.cmd == "seed-demo":
        from .demo import DEMO_PASSWORDS, seed_demo
        res = seed_demo(app.mgr)
        print("Oluşturulan:", list(res) or "(zaten vardı)")
        for slug, users in DEMO_PASSWORDS.items():
            for u, p in users.items():
                print(f"  {slug:5} {u:10} {p}")
    elif a.cmd == "list-tenants":
        for t in app.mgr.list():
            print(f"{t['slug']:15} {t['name']:30} audit={t['audit_count']}")
    elif a.cmd == "verify":
        ok = True
        res = app.check_integrity()
        for slug, r in res.items():
            if a.slug and slug != a.slug:
                continue
            ok &= r["ok"]
            print(f"[{'OK' if r['ok'] else 'İHLAL'}] {slug}: audit kayıt={r['audit']['entries']}")
            for i in r["audit"]["issues"] + r["data_issues"]:
                print("   -", i)
        return 0 if ok else 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
