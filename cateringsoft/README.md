# CateringSoft — Çok Şirketli Catering, Etkinlik & Stok Takip Yazılımı

**Yalnızca Python standart kütüphanesi** ile yazılmış (sıfır harici bağımlılık), çok kiracılı (multi-tenant),
etkinlik ve fatura odaklı catering / stok / reçete / maliyet yönetim yazılımı. Web arayüzü + tek tıkla çalışan masaüstü paketi.

```
cateringsoft/
  app.py          HTTP çekirdeği: yönlendirme, oturum doğrulama, CSRF, güvenlik başlıkları, bütünlük gözcüsü
  api.py          REST uç noktaları (her biri açık RBAC izni ister)
  db.py           Master + şirket DB şemaları (v3), atomik v1->v3 şema göçü, Tx sınıfı, otomatik mühürleme
  tenants.py      İzole şirket (tenant) oluşturma / bulma, şema yükseltme, audit çapası
  units.py        Birim tanımları (`units` tablosu) ve ürün birim dönüşümleri (kg, g, lt, ml, adet, koli, çuval…)
  security.py     scrypt, parola politikası, IP hız sınırı, oturum deposu
  auth.py         Giriş, brute-force kilitleme, zamanlama eşitleme
  audit.py        SHA-256 hash zincirli değiştirilemez denetim logu
  integrity.py    HMAC-SHA256 satır mühürleri (veri değişirse anında yakalar)
  rbac.py         Rol / izin matrisi (6 rol × 23 izin)
  barcode.py      EAN-13 doğrulama / üretme / okuyucu girdisi
  services/       materials (kategoriler, ürünler, kritik stok, firmalar), events, invoices, recipes, production, stock, reports, users
  desktop.py            tkinter masaüstü kabuğu + hata yakalama
  static/               Tek sayfa web arayüzü (Ürünler, Stok Hareketleri, Etkinlikler, Aylık Tüketim Raporu, e-Fatura XML/JSON)
config/settings.json    Sunucu, veritabanı dizini (`./data`) ve güvenlik parametreleri
data/                   Ön yüklü çoklu şirket veritabanları (`master.db`, `tenants/alfa.db`, `tenants/beta.db`)
samples/                Örnek GİB UBL-TR XML (`ornek_efatura_ubl.xml`) ve JSON (`ornek_efatura.json`) e-Faturaları
requirements.txt        Çalışma zamanı bağımlılık bildirimi (%100 Python standart kütüphanesi — sıfır harici paket)
requirements-build.txt  Opsiyonel masaüstü derleme bağımlılığı (`pyinstaller`)
pyproject.toml          Standart Python paket ve proje yapılandırması
baslat_mac_linux.sh     macOS / Linux tek komutla bütünlük doğrulama + sunucu başlatıcı
baslat_windows.bat      Windows tek tıkla bütünlük doğrulama + sunucu başlatıcı
tests/                  98 birim, güvenlik, RBAC, çoklu şirket izolasyonu ve uçtan uca (E2E) testi
build_desktop.py        PyInstaller masaüstü paketleyici
```

## Veri Modeli (Şema v3)

Her kiracı şirket (`tenants/<kod>.db`) birbirinden tamamen izole SQLite veritabanına sahiptir:

| Tablo | Rolü ve İlişkileri |
|---|---|
| **`companies`** | Cari firmalar (`supplier` tedarikçi, `customer` müşteri/etkinlik sahibi, `both` her ikisi); vergi no, vergi dairesi, yetkili, iletişim bilgileri. |
| **`categories`** | Ürün kategorileri (`code`, `name`, `description`); ürünlerle `category_id` üzerinden ilişkili. |
| **`units` & `material_units`** | Taban birimler (`kg`, `lt`, `adet`), sabit katsayılı birimler (`g`, `ml`, `cl`, `duzine`, kullanıcı tanımlı `ton` vb.) ve ürüne özel ambalaj dönüşümleri (`koli`, `cuval`, `paket`…). |
| **`materials` (Ürünler)** | Ürün kartları: **`item_type`** (`food` gıda, `packaging` ambalaj, `consumable` sarf), `category_id`, `unit_id`/`base_unit`, EAN-13 `barcode`, **`critical_stock`** (kritik stok eşiği), `stock_qty`, ağırlıklı ortalama `avg_cost`, `last_cost`. |
| **`events` & `event_items`** | Catering etkinlikleri/organizasyonları (`kurumsal`, `dugun`, `kokteyl`, `seminer`, `davet`); müşteri `company_id`, kişi sayısı, mekan, durum (`planned`, `completed`, `cancelled`), doğrudan ürün (gıda + sarf/ambalaj) ve reçete kalemleri. |
| **`invoices` & `invoice_lines`** | Alış faturası (`invoice`), mal kabul (`goods_receipt`), satış/etkinlik faturası (`sale`), alış iade (`purchase_return`) ve **GİB UBL-TR XML / JSON e-Fatura entegrasyonu** (`POST /api/invoices/import`); VKN, ürün kodu ve barkod eşleştirmesiyle otomatik gıda ve sarf/ambalaj stok girişi. |
| **`stock_movements`** | Değiştirilemez (append-only) stok hareketleri: `direction` (`in`/`out`), `kind`, işlem birimi/miktarı (`tx_qty`, `tx_unit`), taban değişim (`qty_delta`), maliyet (`unit_cost`, `total_cost`), bakiye (`balance_after`) ve doğrudan **`invoice_id`**, **`event_id`**, **`company_id`** yabancı anahtarları. **Firma Bazlı Aylık Tüketim Raporları** (`GET /api/reports/monthly-consumption` ve `.csv`) bu defterden gıda ve sarf/ambalaj net tüketimlerini, iade mahsuplaşmalarını ve kişi başı maliyeti hesaplar. |
| **`recipes`, `recipe_items`, `production_orders`** | Fire oranlı reçeteler, porsiyon maliyet analizi ve opsiyonel `event_id` bağlantılı mutfak üretim emirleri. |
| **`audit_log` & `integrity_seals`** | SHA-256 zincirli denetim logu (master DB çapalı) + tüm iş tabloları için şirket anahtarlı HMAC-SHA256 satır mühürleri. |

## Kurulum ve Çalıştırma (Hazır Ödev Paketi)

Proje **Python 3.10+** standart kütüphanesiyle çalışır; `pip install` gerektirmez ve `data/` klasörü altında **alfa** ile **beta** şirketlerinin veritabanları hazır ve kriptografik olarak mühürlü gelir (`config/settings.json` otomatik olarak `./data` klasörüne bağlıdır):

```bash
cd cateringsoft
python3 -m unittest discover -s tests -t .          # tüm birim, güvenlik, RBAC ve E2E testlerini çalıştırır
python3 -m cateringsoft verify                      # data/ içindeki denetim zinciri + HMAC mühürlerini doğrular
python3 -m cateringsoft serve                       # localhost geliştirici moduyla doğrudan Admin olarak açılır -> http://127.0.0.1:8765
python3 -m cateringsoft --no-dev serve              # geliştirici modunu kapatarak klasik şifreli giriş ekranını zorunlu tutar
python3 -m cateringsoft desktop                     # masaüstü penceresi (canlı Geliştirici Modu anahtarı dahil)
python3 -m cateringsoft create-tenant acme "Acme Catering"
```

### ⚡ Geliştirici Modu (Localhost Bypass) ve Klasik Giriş Sistemi

- Standart kimlik doğrulama sistemi (`scrypt`, brute-force kilitleme, IP hız sınırı, CSRF, `HttpOnly; SameSite=Strict` çerezler) **tamamen korunmuştur**.
- `config/settings.json` içindeki `"dev_mode": true` (veya CLI `--dev` / `CATERINGSOFT_DEV_MODE=true`) aktif olduğunda, **yalnızca `localhost` / `127.0.0.1` / `::1`** üzerinden gelen yerel bağlantılarda şirket kodu, kullanıcı adı ve parola sormadan doğrudan **`admin` (Yönetici)** yetkisiyle içeri girilir ve üst çubuktan şirketler (`alfa` / `beta`) tek tıkla değiştirilebilir.
- Sağ üstten **Çıkış** düğmesine basıldığında klasik giriş ekranı açılır (`sef`, `denetci`, `depocu` gibi diğer rolleri parolayla test edebilir veya **⚡ Şifresiz Admin Olarak Giriş Yap** düğmesiyle tek tıkla geri dönebilirsiniz). Uzak IP'lerden, ters vekil (`X-Forwarded-For`) arkasından veya farklı `Host` başlıklarından gelen isteklerde bypass otomatik olarak devre dışıdır.

> **Hızlı Başlatma:** macOS/Linux'ta `./baslat_mac_linux.sh`, Windows'ta `baslat_windows.bat` dosyası doğrudan çalıştırılabilir. Sıfırdan temiz bir klasöre demo kurmak isterseniz `python3 -m cateringsoft --home ./yeni_veri seed-demo` komutunu kullanabilirsiniz.

### Masaüstü Paketi (Tek Tıkla Çalışır)

```bash
python3 -m pip install pyinstaller
python3 build_desktop.py        # önce testleri çalıştırır, sonra dist/ altına paketler
```

## Demo Hesapları (`seed-demo`)

| Şirket | Kullanıcı | Parola | Rol |
|---|---|---|---|
| alfa | admin | `Alfa!Yonetim2026` | Yönetici |
| alfa | etkinlik | `Alfa!Etkin2026` | Etkinlik sorumlusu |
| alfa | sef | `Alfa!Mutfak2026` | Mutfak şefi |
| alfa | depocu | `Alfa!Depo2026x` | Depocu |
| alfa | satinalma | `Alfa!Satin2026` | Satın alma |
| alfa | denetci | `Alfa!Denet2026` | Denetçi |
| beta | admin | `Beta!Yonetim2026` | Yönetici |

Adım adım canlı sunum rehberi için bkz. **[DEMO.md](DEMO.md)**.
