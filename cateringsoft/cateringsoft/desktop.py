"""Masaüstü uygulaması: yerel sunucuyu başlatan tkinter penceresi.

* Sunucu arka plan thread'inde 127.0.0.1 üzerinde çalışır, tarayıcı otomatik açılır.
* Tüm hatalar (Tk callback'leri, thread'ler, sunucu) günlük dosyasına yazılır ve kullanıcıya
  bir hata kodu gösterilir.
"""
from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
import webbrowser

from .app import App
from .config import Settings
from .logging_setup import install_excepthooks, new_error_id, setup_logging
from .server import make_server

log = logging.getLogger("cateringsoft.desktop")


def _open_folder(path) -> None:
    if sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    elif sys.platform.startswith("win"):
        os.startfile(str(path))          # type: ignore[attr-defined]
    else:
        subprocess.Popen(["xdg-open", str(path)])


def start_backend(settings: Settings):
    app = App(settings)
    server = make_server(app, search_ports=10)
    app.start_watcher()
    t = threading.Thread(target=server.serve_forever, name="http-server", daemon=True)
    t.start()
    url = f"http://{settings.host}:{server.server_address[1]}/"
    log.info("Sunucu başladı: %s (veri: %s)", url, settings.home)
    return app, server, url


def main(home: str | None = None, config_path: str | None = None,
         dev_mode: bool | None = None, dev_tenant: str | None = None) -> int:
    settings = Settings.from_config(config_path=config_path, home=home)
    if dev_mode is not None:
        settings.dev_mode = dev_mode
    if dev_tenant:
        settings.dev_tenant = dev_tenant.strip().lower()
    settings.ensure_dirs()
    setup_logging(settings, console=False)
    install_excepthooks()
    log.info("CateringSoft masaüstü başlatılıyor")
    try:
        app, server, url = start_backend(settings)
    except Exception:
        eid = new_error_id()
        log.exception("Sunucu başlatılamadı [%s]", eid)
        _fatal(f"Sunucu başlatılamadı (kod {eid}).\nGünlük: {settings.logs_dir}")
        return 1

    try:
        import tkinter as tk
        from tkinter import messagebox, simpledialog
    except Exception:                      # tkinter yoksa: başsız mod
        log.warning("tkinter bulunamadı, başsız modda çalışıyor")
        webbrowser.open(url)
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            pass
        return 0

    root = tk.Tk()
    root.title("CateringSoft")
    root.geometry("440x365")
    root.resizable(False, False)

    def on_error(exc, val, tb):
        import traceback
        eid = new_error_id()
        log.error("Arayüz hatası [%s]\n%s", eid, "".join(traceback.format_exception(exc, val, tb)))
        messagebox.showerror("Hata", f"Beklenmeyen bir hata oluştu.\nHata kodu: {eid}\nGünlük: {settings.logs_dir}")
    root.report_callback_exception = on_error

    tk.Label(root, text="🍽  CateringSoft", font=("Helvetica", 20, "bold")).pack(pady=(16, 2))
    tk.Label(root, text="Catering & Stok Takip Sistemi", fg="#666").pack()
    status = tk.StringVar(value=f"● Çalışıyor — {url}")
    tk.Label(root, textvariable=status, fg="#2b8a3e", font=("Helvetica", 12)).pack(pady=8)
    tk.Label(root, text=f"Veri klasörü:\n{settings.home}", fg="#666", font=("Helvetica", 10), wraplength=400).pack()

    dev_var = tk.BooleanVar(value=bool(settings.dev_mode))

    def toggle_dev():
        settings.dev_mode = bool(dev_var.get())
        log.info("Geliştirici modu değiştirildi: %s", settings.dev_mode)

    tk.Checkbutton(
        root,
        text="⚡ Geliştirici Modu (Localhost şifresiz Admin)",
        variable=dev_var,
        command=toggle_dev,
    ).pack(pady=(6, 0))

    def seed():
        from .demo import DEMO_PASSWORDS, seed_demo
        res = seed_demo(app.mgr)
        if res:
            lines = [f"{s}/{u}  →  {p}" for s, us in DEMO_PASSWORDS.items() for u, p in us.items()]
            messagebox.showinfo("Demo verisi yüklendi", "Giriş bilgileri (şirket/kullanıcı → parola):\n\n" + "\n".join(lines))
        else:
            messagebox.showinfo("Demo", "Demo şirketler zaten yüklü.")

    def new_tenant():
        slug = simpledialog.askstring("Yeni şirket", "Şirket kodu (küçük harf, örn. acme):", parent=root)
        if not slug:
            return
        name = simpledialog.askstring("Yeni şirket", "Şirket adı:", parent=root)
        pw = simpledialog.askstring("Yeni şirket", "'admin' kullanıcısı için parola\n(min 10, büyük/küçük harf, rakam, özel karakter):", show="*", parent=root)
        if not (name and pw):
            return
        try:
            app.mgr.create_tenant(slug, name, "admin", pw)
            messagebox.showinfo("Tamam", f"'{slug}' şirketi oluşturuldu. Kullanıcı: admin")
        except Exception as e:
            messagebox.showerror("Şirket oluşturulamadı", str(e))

    def quit_app():
        status.set("Kapatılıyor…")
        app.stop()
        server.shutdown()
        server.server_close()
        root.destroy()

    bar = tk.Frame(root)
    bar.pack(pady=14)
    for i, (txt, cmd) in enumerate([("Tarayıcıda aç", lambda: webbrowser.open(url)), ("Demo verisi yükle", seed),
                                     ("Yeni şirket…", new_tenant), ("Günlük klasörü", lambda: _open_folder(settings.logs_dir)),
                                     ("Çıkış", quit_app)]):
        tk.Button(bar, text=txt, command=cmd, width=16).grid(row=i // 2, column=i % 2, padx=4, pady=4)
    root.protocol("WM_DELETE_WINDOW", quit_app)
    root.after(600, lambda: webbrowser.open(url))
    root.mainloop()
    return 0


def _fatal(msg: str) -> None:
    try:
        import tkinter as tk
        from tkinter import messagebox
        r = tk.Tk()
        r.withdraw()
        messagebox.showerror("CateringSoft", msg)
        r.destroy()
    except Exception:
        print(msg, file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
