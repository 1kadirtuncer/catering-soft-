"""DEMO ARACI — veritabanını uygulamayı atlayarak (doğrudan SQL ile) bozar ve sistemin yakaladığını gösterir.

Kullanım:
  python3 tamper_demo.py --home <veri_klasörü> stock     # stok miktarını gizlice artır
  python3 tamper_demo.py --home <veri_klasörü> role      # bir kullanıcıyı gizlice admin yap
  python3 tamper_demo.py --home <veri_klasörü> audit     # denetim logu kaydını değiştir (trigger'ı da düşürür)
  python3 tamper_demo.py --home <veri_klasörü> truncate  # log kuyruğunu sil
Ardından:  python3 -m cateringsoft --home <veri_klasörü> verify   (veya arayüzde kırmızı alarm bandı)
"""
import argparse
import sqlite3
from pathlib import Path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--home", required=True)
    ap.add_argument("--tenant", default="alfa")
    ap.add_argument("what", choices=["stock", "role", "audit", "truncate"])
    a = ap.parse_args()
    db = Path(a.home) / "tenants" / f"{a.tenant}.db"
    conn = sqlite3.connect(db)
    if a.what == "stock":
        conn.execute("UPDATE materials SET stock_qty='99999' WHERE id=1")
        print("materials#1 stok miktarı SQL ile 99999 yapıldı.")
    elif a.what == "role":
        conn.execute("UPDATE users SET role='admin' WHERE username<>'admin' LIMIT 1") if False else \
            conn.execute("UPDATE users SET role='admin' WHERE id=(SELECT MIN(id) FROM users WHERE role<>'admin')")
        print("Admin olmayan ilk kullanıcı SQL ile admin yapıldı.")
    elif a.what == "audit":
        for t in ("audit_no_update", "audit_no_delete"):
            conn.execute(f"DROP TRIGGER IF EXISTS {t}")
        conn.execute("UPDATE audit_log SET details='{\"gizlendi\":true}' WHERE id=5")
        print("Trigger'lar düşürüldü, audit_log#5 değiştirildi.")
    else:
        for t in ("audit_no_update", "audit_no_delete"):
            conn.execute(f"DROP TRIGGER IF EXISTS {t}")
        conn.execute("DELETE FROM audit_log WHERE id > (SELECT MAX(id)-3 FROM audit_log)")
        print("Log'un son 3 kaydı silindi.")
    conn.commit()
    conn.close()


if __name__ == "__main__":
    main()
