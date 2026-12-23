# Demo Senaryosu — Adım Adım Canlı Gösterim

Hazırlık (`data/` altında `alfa` ve `beta` veritabanları hazır olarak pakete dahildir):

```bash
cd cateringsoft
python3 -m unittest discover -s tests -t .                 # 98 test geçmeli
python3 -m cateringsoft verify                             # [OK] alfa ve [OK] beta bütünlük kontrolü
python3 -m cateringsoft serve                              # sunucu (./data) → http://127.0.0.1:8765
```

*(İsteğe bağlı olarak sıfır bir dizinde denemek için `--home ./demo_data seed-demo` ve `--home ./demo_data serve` de kullanabilirsiniz.)*

Tarayıcıda <http://127.0.0.1:8765> adresini açın.

---

## 1) Çoklu Şirket İzolasyonu (A Şirketi B'yi Göremez)
1. Giriş: şirket **alfa** · kullanıcı **admin** · `Alfa!Yonetim2026`.
2. **Özet** ekranında 13 aktif ürün (7 kategori — `Sarf & Ambalaj` dahil), 5 kayıtlı firma, 2 etkinlik, sarf/ambalaj stok değeri ve kritik seviyedeki gıda/ambalaj ürünleri görünür.
3. **Çıkış** → şirket **beta** · **admin** · `Beta!Yonetim2026`.
4. Beta'da yalnızca *Unlu Mamul Hammaddeleri* kategorisi, *Ekmeklik Un* ve *Yaş Maya* vardır; Alfa'nın hiçbir firması, etkinliği, faturası veya stok hareketi görünmez (`demo_data/tenants/alfa.db` ve `beta.db` fiziksel olarak ayrıdır).

## 2) Ürünler Yönetim Ekranı ve Sarf / Ambalaj Filtreleri
1. `alfa / admin` ile giriş yapıp **Ürünler** ekranına geçin.
2. Liste üstündeki tek tık hızlı filtre haplarıyla (`Tüm ürün türleri` · `Gıda / Hammadde` · `Sarf & Ambalaj (Tümü)` · `Ambalaj Malzemesi` · `Sarf / Hijyen Malzemesi`) gıda hammaddeleri ile sarf/ambalaj stoklarını anında ayırın (`GET /api/stock/consumables` ve `?item_type=sarf_ambalaj`).
3. Sekmeler: **Ürün Kartları**, **Kategoriler** ve **Birim Tanımları** ayrı yönetim sekmelerinde çalışır. Yeni ürün açarken `Ürün türü` (`Gıda`, `Ambalaj`, `Sarf`), özel paket/koli dönüşümleri ve kritik stok seviyesi tanımlanır.

## 3) Firmalar (Tedarikçi & Müşteri Ayrımı)
1. **Firmalar** ekranında firmalar `Tedarikçi`, `Müşteri (Etkinlik/Satış)` ve `Tedarikçi + Müşteri` olarak ayrılır.
2. Sistem iş kurallarını zorlar: yalnızca tedarikçi yetkili firmalardan alış faturası girilebilir; yalnızca müşteri yetkili firmalara etkinlik veya satış faturası açılabilir.

## 4) Etkinlik Takibi ve Etkinlik Bazlı Stok Hareketleri
1. **Etkinlikler** ekranını açın:
   - `ETK-2026-001` (*Teknopark Yılsonu Lansmanı*, 100 kişi) **Sevk edildi** durumundadır. Üzerine tıkladığınızda reçete + doğrudan ürün kalemleri, toplam hammadde ihtiyacı ve bu etkinliğin oluşturduğu tüm `event_out` stok hareketleri görünür.
   - **↩ Artan ürün iadesi al** düğmesine tıklayıp örn. `SU-01` ürününden `12` adet iade girin → depoya `+12` adet `Etkinlik iadesi` hareketi işlenir ve etkinlik net maliyeti düşer.
2. Planlanan `ETK-2026-002` (*Boğaziçi Seminer İkramı*, 50 kişi) etkinliğine tıklayın:
   - Tabloda gereken miktarlar, depo mevcudu ve sevk sonrası kritik seviyeye inecek kalemler önceden analiz edilir.
   - **📦 Depodan sevk et (Stoktan düş)** düğmesine basın → tüm reçete hammaddeleri ve ürünler tek atomik işlemde depodan düşülür (herhangi bir kalem yetersizse hiçbir stok düşmez ve **Eksik ürünler** tablosu açılır).

## 5) Fatura & e-Fatura (UBL-TR XML / JSON) Entegrasyonu ile Sarf/Ambalaj Stok Girişi
1. **Faturalar & İrsaliye** ekranını açın:
   - Üstteki özet kartlarında toplam alış tutarının yanında **Sarf & Ambalaj giriş satırı** ve net tutarı ayrı izlenir; listedeki **📦 Sarf & Ambalaj faturaları** hızlı filtresiyle yalnızca sarf/ambalaj alımları (örn. `OZK-2026-0142` — *Özkan Ambalaj & Sarf San.*) süzülür.
2. **Manuel / Barkodlu Fatura Girişi:**
   - **Fatura / İrsaliye Girişi** sekmesinde barkod okutarak veya listeden ürün seçerek (`koli`, `paket`, `kg`, `lt`, `adet`) fatura kaydedildiğinde stoklar birim dönüşümüyle artar ve ağırlıklı ortalama maliyet güncellenir.
3. **📥 e-Fatura (UBL-TR XML / JSON) Entegrasyonu:**
   - **📥 e-Fatura / JSON Entegrasyonu** sekmesine geçin.
   - `.xml` (GİB UBL-TR `<Invoice>`) veya `.json` dosyasını seçebilir ya da **Örnek UBL-TR XML e-Faturası** / **Örnek JSON e-Faturası** düğmeleriyle tek tıkla örnek sarf/ambalaj faturası oluşturabilirsiniz.
   - **e-Faturayı doğrula ve stoğa aktar** (`POST /api/invoices/import`) düğmesine bastığınızda tedarikçi VKN (`company_tax_no`), ürün kodu (`AMB-01` vb.) ve EAN-13 barkodu otomatik eşleştirilir, koli/paket miktarları taban birime çevrilerek stoklara girilir ve kritik stoktan çıkan sarf/ambalaj kalemleri yeşil özet kutusunda raporlanır.

## 6) Firma Bazlı Aylık Tüketim Raporları ve Stok Hareketleri
- **Aylık Tüketim Raporu** menüsüne (veya **Firmalar** tablosundaki `📊 Aylık tüketim` düğmesine) tıklayın:
  - **3 Rapor Görünümü:** `Firma × Ay Tüketim Raporu` (örn. `2026-11` *Boğaziçi Kongre Merkezi* ve `2026-12` *Teknopark Yazılım A.Ş.*), `Firma Bazlı Genel Sıralama` ve `Aylık Trend & En Çok Tüketilen Ürünler`.
  - Her satırda **Gıda maliyeti**, **Sarf & Ambalaj maliyeti**, **İade mahsubu**, **Net tüketim maliyeti**, **Kişi başı ortalama maliyet** ve toplam içindeki **% pay** hesaplanır; satıra tıklandığında o firmanın o aydaki ürün bazlı net tüketim tablosu, kategori dağılımı ve ilgili etkinlikleri açılır.
  - Üstteki hızlı filtrelerle (`Gıda` / `Sarf & Ambalaj`), Ay (`YYYY-AA`), Yıl, Firma ve Kategori seçimleriyle raporu daraltabilir, **📥 CSV (Excel) İndir** (`GET /api/reports/monthly-consumption.csv`) ile UTF-8 BOM'lu Excel uyumlu tablo indirebilirsiniz.
- **Stok Hareketleri** ekranında 4 sekme bulunur: **Hareket Defteri & İzleme**, **Yeni Stok Hareketi Kaydet** (`POST /api/stock/movements`), **Sayım Düzeltmesi** ve **Stok & Kritik Seviye**.
- **Rol Ayrımı (`etkinlik / Alfa!Etkin2026` — Etkinlik sorumlusu):** Etkinlik planlayabilir (`event.write`) ve aylık tüketim raporlarını görebilir (`report.read`), ancak depo sevkiyatı/iadesi (`event.dispatch`), doğrudan stok hareketi (`stock.move`) veya etkinlik iptali (`event.cancel`) yapamaz.

## 7) Güvenlik, RBAC ve Veri Bütünlüğü (Tamper Tespiti)
- **Brute-force & Hız Sınırı:** 5 hatalı girişte hesap 15 dk kilitlenir; dakikada 10'u aşan giriş denemesinde IP `429` alır.
- **HttpOnly + SameSite=Strict Çerez & CSRF:** Oturum çerezi JS'den okunamaz, yazma istekleri CSRF belirteci zorunludur.
- **Değiştirilemez SHA-256 Audit & HMAC Mühürleri:**
  ```bash
  python3 tamper_demo.py --home ./demo_data stock
  python3 -m cateringsoft --home ./demo_data verify   # -> [İHLAL] materials#1 uygulama dışından değiştirilmiş
  ```

## 8) Masaüstü Uygulaması
```bash
python3 build_desktop.py
```
`dist/CateringSoft.app` (macOS) veya `dist/CateringSoft.exe` (Windows) tek tıkla yerel sunucuyu başlatır, hataları `logs/errors.log` dosyasına kaydeder ve tarayıcıyı açar.
