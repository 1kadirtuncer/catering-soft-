'use strict';
/* CateringSoft SPA — çerçevesiz, yalnızca textContent/DOM API (XSS'e karşı innerHTML ve inline style kullanılmaz) */
const state = { me: null, csrf: null, view: null, navParams: {} };
const $ = (s, r = document) => r.querySelector(s);

function h(tag, props = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith('on')) e.addEventListener(k.slice(2).toLowerCase(), v);
    else if (k === 'class') e.className = v;
    else if (k === 'value' || k === 'checked' || k === 'selected' || k === 'disabled') e[k] = v;
    else e.setAttribute(k, v === true ? '' : v);
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid === null || kid === undefined || kid === false) continue;
    e.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  return e;
}

let toastTimer;
function toast(msg, kind = '') {
  const t = $('#toast');
  t.textContent = msg; t.className = 'show ' + kind;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.className = ''; }, kind === 'err' ? 6000 : 3000);
}

async function api(method, url, body) {
  const opt = { method, headers: {}, credentials: 'same-origin' };
  if (body !== undefined) { opt.headers['Content-Type'] = 'application/json'; opt.body = JSON.stringify(body); }
  if (method !== 'GET') opt.headers['X-CSRF-Token'] = state.csrf || '';
  const r = await fetch(url, opt);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) {
    if (r.status === 401 && state.me) { state.me = null; renderLogin('Oturum sona erdi, tekrar giriş yapın.'); }
    const err = new Error(data.message || ('Hata ' + r.status));
    err.data = data; err.status = r.status;
    throw err;
  }
  return data;
}
const act = async (fn, okMsg) => { try { const r = await fn(); if (okMsg) toast(okMsg, 'ok'); return r; } catch (e) { toast(e.message, 'err'); return null; } };

const can = p => state.me && state.me.permissions.includes(p);
const fm = x => Number(x || 0).toLocaleString('tr-TR', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const fq = x => Number(x || 0).toLocaleString('tr-TR', { maximumFractionDigits: 4 });
const today = () => new Date().toISOString().slice(0, 10);
const badge = (t, k = '') => h('span', { class: 'badge ' + k }, t);

function table(heads, rows, opts = {}) {
  return h('table', {}, h('thead', {}, h('tr', {}, heads.map(x => h('th', { class: x.startsWith('#') ? 'num' : '' }, x.replace(/^#/, ''))))),
    h('tbody', {}, rows.length ? rows : h('tr', {}, h('td', { colspan: heads.length, class: 'muted' }, opts.empty || 'Kayıt yok'))));
}
const tr = (cells, props) => h('tr', props, cells.map(c => {
  const num = c && c.num; const v = num ? c.v : c;
  return h('td', { class: num ? 'num' : '' }, v);
}));
const N = v => ({ num: true, v });
const fld = (label, input) => h('div', {}, h('label', {}, label), input);
const opts = (list, sel) => list.map(([v, t]) => h('option', { value: v, selected: String(v) === String(sel) }, t));

// ------------------------------------------------------------------ giriş
function renderLogin(msg) {
  const app = $('#app'); app.replaceChildren();
  const t = h('input', { id: 'l-tenant', value: localStorage.getItem('tenant') || '', autocomplete: 'organization', required: true });
  const u = h('input', { id: 'l-user', autocomplete: 'username', required: true });
  const p = h('input', { id: 'l-pass', type: 'password', autocomplete: 'current-password', required: true });
  const err = h('div', { class: 'muted mt' }, msg || '');
  const devSlot = h('div');
  const form = h('form', { class: 'login', onsubmit: async ev => {
    ev.preventDefault();
    try {
      const r = await api('POST', '/api/login', { tenant: t.value, username: u.value, password: p.value });
      state.csrf = r.csrf; localStorage.setItem('tenant', t.value.trim().toLowerCase());
      await boot();
    } catch (e) { err.textContent = e.message; p.value = ''; }
  } },
    h('h1', {}, '🍽️ CateringSoft'), h('p', { class: 'muted' }, 'Catering, etkinlik & stok takip sistemi'),
    h('div', { class: 'field' }, fld('Şirket kodu', t)), h('div', { class: 'field' }, fld('Kullanıcı adı', u)),
    h('div', { class: 'field' }, fld('Parola', p)), h('button', { type: 'submit', class: 'full' }, 'Giriş yap'),
    err, devSlot);
  app.append(form);
  (t.value ? u : t).focus();

  api('GET', '/api/dev-status').then(ds => {
    if (!ds || !ds.enabled) return;
    const tList = (ds.tenants && ds.tenants.length) ? ds.tenants : [{ slug: ds.default_tenant || 'alfa', name: ds.default_tenant || 'alfa' }];
    const sel = h('select', { id: 'dev-tenant-sel' }, opts(tList.map(x => [x.slug, `${x.name} (${x.slug})`]), localStorage.getItem('tenant') || ds.default_tenant));
    const btn = h('button', { type: 'button', class: 'full mt', onclick: async () => {
      const r = await act(() => api('POST', '/api/dev-login', { tenant: sel.value }), 'Geliştirici (Admin) oturumu açıldı');
      if (r) { state.csrf = r.csrf; localStorage.setItem('tenant', r.tenant); await boot(); }
    } }, '⚡ Şifresiz Admin Olarak Giriş Yap');
    devSlot.replaceChildren(h('div', { class: 'devbox' },
      h('div', { class: 'between mb' }, h('b', {}, '⚡ Geliştirici Modu'), badge('Localhost', 'warn')),
      tList.length > 1 ? fld('Hedef şirket', sel) : null,
      btn));
  }).catch(() => {});
}

// ----------------------------------------------------------------- iskelet
const VIEWS = [
  ['dashboard', 'Özet', 'stock.read', vDashboard],
  ['products', 'Ürünler', 'material.read', vProducts],
  ['movements', 'Stok Hareketleri', 'stock.read', vMovements],
  ['events', 'Etkinlikler', 'event.read', vEvents],
  ['reports', 'Aylık Tüketim Raporu', 'report.read', vReports],
  ['suppliers', 'Firmalar', 'supplier.read', vCompanies],
  ['invoices', 'Faturalar & İrsaliye', 'invoice.read', vInvoices],
  ['recipes', 'Reçeteler', 'recipe.read', vRecipes],
  ['production', 'Üretim', 'production.read', vProduction],
  ['barcode', 'Barkod', 'barcode.use', vBarcode],
  ['users', 'Kullanıcılar', 'user.manage', vUsers],
  ['rbac', 'İzin Matrisi', 'user.manage', vRbac],
  ['audit', 'Denetim Logu', 'audit.read', vAudit],
];

async function boot() {
  try { state.me = await api('GET', '/api/me'); } catch { return renderLogin(); }
  state.csrf = state.me.csrf;
  const app = $('#app'); app.replaceChildren();
  const nav = h('nav', { class: 'side' }, h('div', { class: 'brand' }, '🍽️ CateringSoft'),
    h('div', { class: 'tenant' }, state.me.tenant.name),
    VIEWS.filter(v => can(v[2])).map(v => h('a', { 'data-v': v[0], onclick: () => show(v[0]) }, v[1])));
  let devSwitcher = null;
  if (state.me.dev_mode && Array.isArray(state.me.dev_tenants) && state.me.dev_tenants.length > 1) {
    devSwitcher = h('select', { class: 'devsel', title: 'Geliştirici Modu: Şifresiz şirket değiştir', onchange: async ev => {
      const r = await act(() => api('POST', '/api/dev-login', { tenant: ev.target.value }), 'Şirket değiştirildi (Admin)');
      if (r) { state.csrf = r.csrf; localStorage.setItem('tenant', r.tenant); await boot(); }
    } }, opts(state.me.dev_tenants.map(x => [x.slug, `Şirket: ${x.name}`]), state.me.tenant.slug));
  }
  const main = h('div', { class: 'main' },
    h('div', { class: 'topbar' },
      h('div', { class: 'row' },
        h('b', {}, state.me.user.full_name || state.me.user.username),
        badge(state.me.role_label),
        state.me.dev_mode ? badge('⚡ Geliştirici Modu (Localhost)', 'warn') : null),
      h('div', { class: 'row' },
        devSwitcher,
        h('button', { class: 'ghost small', onclick: changePassword }, 'Parola değiştir'),
        h('button', { class: 'ghost small', onclick: logout }, 'Çıkış'))),
    state.me.integrity_alarm ? h('div', { class: 'alarm' }, '⚠ VERİ BÜTÜNLÜĞÜ ALARMI: veritabanı uygulama dışından değiştirilmiş! Denetim logu sayfasından ayrıntıya bakın.') : null,
    state.me.user.must_change_password ? h('div', { class: 'alarm' }, 'Parolanızı değiştirmeniz gerekiyor.') : null,
    h('div', { id: 'view' }));
  app.append(h('div', { class: 'layout' }, nav, main));
  const first = VIEWS.find(v => can(v[2]));
  show(state.view && VIEWS.some(v => v[0] === state.view && can(v[2])) ? state.view : (first ? first[0] : null));
}

async function show(name, params = {}) {
  state.view = name;
  state.navParams = params || {};
  document.querySelectorAll('.side a').forEach(a => a.classList.toggle('active', a.dataset.v === name));
  const root = $('#view'); root.replaceChildren();
  const v = VIEWS.find(x => x[0] === name);
  if (!v) { root.append(h('div', { class: 'card' }, 'Bu hesaba tanımlı bir ekran yok.')); return; }
  root.append(h('h2', {}, v[1]));
  try { await v[3](root, state.navParams); } catch (e) { toast(e.message, 'err'); }
}

async function logout() { await act(() => api('POST', '/api/logout', {})); state.me = null; renderLogin(); }
async function changePassword() {
  const o = prompt('Mevcut parola:'); if (o === null) return;
  const n = prompt('Yeni parola (min 10, büyük/küçük harf, rakam, özel karakter):'); if (n === null) return;
  if (await act(() => api('POST', '/api/change-password', { old_password: o, new_password: n }), 'Parola değiştirildi')) boot();
}

const KIND = {
  opening: 'Açılış stoğu',
  manual_in: 'Manuel giriş',
  manual_out: 'Manuel çıkış / sarf',
  waste: 'Fire / zayi',
  purchase: 'Alış / Mal kabul',
  purchase_cancel: 'Alış iptali',
  purchase_return: 'Alış iade',
  purchase_return_cancel: 'Alış iade iptali',
  sale: 'Satış faturası',
  sale_cancel: 'Satış iptali',
  event_out: 'Etkinlik sevkiyatı',
  event_return: 'Etkinlik iadesi',
  event_cancel: 'Etkinlik iptali',
  production: 'Mutfak üretimi',
  adjustment: 'Sayım düzeltme',
};

const ITEM_TYPE_OPTS = [
  ['', 'Tüm ürün türleri'],
  ['food', 'Gıda / Hammadde'],
  ['sarf_ambalaj', 'Sarf & Ambalaj (Tümü)'],
  ['packaging', 'Ambalaj Malzemesi'],
  ['consumable', 'Sarf / Hijyen Malzemesi'],
];
const ITEM_TYPE_CREATE_OPTS = [
  ['food', 'Gıda / Hammadde'],
  ['packaging', 'Ambalaj Malzemesi'],
  ['consumable', 'Sarf / Hijyen Malzemesi'],
];
function typeBadge(m) {
  const t = m.item_type || 'food';
  if (t === 'packaging') return badge('Ambalaj', 'warn');
  if (t === 'consumable') return badge('Sarf', 'warn');
  return badge('Gıda');
}

function typePills(currentValue, onSelect, choices = ITEM_TYPE_OPTS) {
  return h('div', { class: 'pills' }, choices.map(([val, lbl]) =>
    h('button', { type: 'button', class: String(currentValue) === String(val) ? 'active' : '', onclick: () => onSelect(val) }, lbl)));
}

function stockBadge(m) {
  if (!m.active && m.active !== undefined) return badge('Pasif');
  if (m.stock_status === 'out_of_stock') return badge('Tükendi', 'bad');
  if (m.is_critical || m.low_stock) return badge('Kritik seviye', 'warn');
  return badge('Normal', 'ok');
}

function productUnitsList(m) {
  return [m.base_unit, ...(m.standard_units || []), ...(m.units || []).map(u => u.unit)];
}

function movTable(items, onRowClick = null) {
  return table(['Tarih', 'Ürün', 'Yön / Tür', '#İşlem miktarı', '#Taban değişim', '#Tutar', '#Bakiye', 'Etkinlik / Fatura / Firma', 'Not'], items.map(m => {
    const refs = [
      m.event_code ? badge('🎪 ' + m.event_code, 'warn') : null,
      m.invoice_no ? badge('🧾 ' + m.invoice_no) : null,
      m.company_name ? h('span', { class: 'muted' }, ' ' + m.company_name) : null,
    ].filter(Boolean);
    return tr([
      (m.movement_date || m.ts.slice(0, 10)),
      [h('b', {}, m.material_name), ' ', h('span', { class: 'mono muted' }, m.material_code)],
      [badge(m.direction === 'in' ? 'GİRİŞ' : 'ÇIKIŞ', m.direction === 'in' ? 'ok' : 'bad'), ' ', KIND[m.kind] || m.kind],
      N(fq(m.tx_qty || Math.abs(Number(m.qty_delta))) + ' ' + (m.tx_unit || m.base_unit)),
      N((Number(m.qty_delta) > 0 ? '+' : '') + fq(m.qty_delta) + ' ' + m.base_unit),
      N(fm(m.total_cost || 0) + ' ₺'),
      N(fq(m.balance_after) + ' ' + m.base_unit),
      refs.length ? refs : '—',
      m.note || '',
    ], onRowClick ? { class: 'clickable', onclick: () => onRowClick(m) } : {});
  }));
}

function shortageCard(shortages) {
  return h('div', { class: 'card' }, h('h3', {}, 'Eksik ürünler'),
    table(['Ürün', '#Mevcut', '#Gereken', '#Eksik'],
      shortages.map(s => tr([s.name, N(fq(s.available) + ' ' + s.unit), N(fq(s.required)), N(fq(s.missing || ''))]))));
}

// ------------------------------------------------------------------ özet
async function vDashboard(root) {
  const d = await api('GET', '/api/dashboard');
  root.append(h('div', { class: 'stats' },
    h('div', { class: 'stat' }, h('b', {}, d.product_count), h('span', {}, `Aktif ürün (${d.category_count} kategori)`)),
    h('div', { class: 'stat' }, h('b', {}, fm(d.stock_value) + ' ₺'), h('span', {}, 'Toplam stok değeri')),
    h('div', { class: 'stat' }, h('b', {}, `${d.sarf_ambalaj_count || 0} kalem`), h('span', {}, `Sarf & Ambalaj · ${fm(d.sarf_ambalaj_value)} ₺`)),
    h('div', { class: 'stat' }, h('b', {}, d.event_count), h('span', {}, `Etkinlik (${d.planned_event_count} planlanan)`)),
    h('div', { class: 'stat' }, h('b', {}, d.invoice_count), h('span', {}, 'Fatura / irsaliye')),
    h('div', { class: 'stat' }, h('b', {}, d.low_stock.length), h('span', {}, `Kritik stok (${d.sarf_ambalaj_critical_count || 0} sarf/amb.)`))));
  root.append(h('div', { class: 'card' },
    h('div', { class: 'between mb' },
      h('h3', {}, 'Kritik stok seviyesindeki ürünler (Gıda & Sarf/Ambalaj)'),
      h('div', { class: 'row' },
        can('material.read') ? h('button', { class: 'small ghost', onclick: () => show('products', { item_type: 'sarf_ambalaj' }) }, 'Sarf & Ambalaj stokları →') : null,
        can('material.read') ? h('button', { class: 'small ghost', onclick: () => show('products', { critical: true }) }, 'Tüm kritik ürünler →') : null)),
    table(['Kod', 'Ürün', 'Tür', 'Kategori', '#Mevcut stok', '#Kritik seviye', '#Eksik', 'Durum'],
      d.low_stock.map(m => tr([
        m.code, m.name, typeBadge(m), m.category_name || '—',
        N(fq(m.stock_qty) + ' ' + m.base_unit), N(fq(m.critical_stock) + ' ' + m.base_unit),
        N(fq(m.critical_deficit) + ' ' + m.base_unit), stockBadge(m),
      ])), { empty: 'Kritik stok seviyesinin altında ürün yok 👍' })));
  root.append(h('div', { class: 'card' },
    h('div', { class: 'between mb' },
      h('h3', {}, 'Son stok hareketleri'),
      h('div', { class: 'row' },
        can('report.read') ? h('button', { class: 'small ghost', onclick: () => show('reports') }, '📊 Firma aylık tüketim raporu →') : null,
        h('button', { class: 'small ghost', onclick: () => show('movements') }, 'Tüm hareketler →'))),
    movTable(d.recent_movements)));
}

// ==================================================== 1) ÜRÜNLER YÖNETİMİ
async function vProducts(root, params = {}) {
  const statsBox = h('div', { class: 'stats' });
  const tabBar = h('div', { class: 'tabs' });
  const pane = h('div');
  let activeTab = params.tab || 'list';
  let categories = [];
  let selectedId = params.product_id || null;

  const flt = {
    q: h('input', { placeholder: 'Ara: ad, kod, kategori veya barkod' }),
    itype: h('select', {}, opts(ITEM_TYPE_OPTS, params.item_type || '')),
    cat: h('select'),
    unit: h('select', {}, opts([['', 'Tüm taban birimler'], ['kg', 'kg'], ['lt', 'lt'], ['adet', 'adet']])),
    status: h('select', {}, opts([['active', 'Aktif ürünler'], ['inactive', 'Pasif ürünler'], ['all', 'Tümü']])),
    crit: h('input', { type: 'checkbox', checked: Boolean(params.critical) }),
  };

  async function fetchCats() {
    categories = (await api('GET', '/api/categories?all=1')).items;
    const activeCats = categories.filter(c => c.active);
    flt.cat.replaceChildren(...opts([['', 'Tüm kategoriler'], ...activeCats.map(c => [c.id, c.name])], flt.cat.value));
    return activeCats;
  }

  function renderTabs() {
    const defs = [['list', 'Ürün Kartları'], ['categories', 'Kategoriler'], ['units', 'Birim Tanımları']];
    tabBar.replaceChildren(...defs.map(([id, lbl]) =>
      h('button', { class: activeTab === id ? 'active' : '', onclick: () => { activeTab = id; renderTabs(); renderPane(); } }, lbl)));
  }

  async function renderPane() {
    pane.replaceChildren();
    if (activeTab === 'categories') return renderCategoriesTab();
    if (activeTab === 'units') return renderUnitsTab();
    return renderProductsTab();
  }

  async function renderProductsTab() {
    const activeCats = await fetchCats();
    const listBox = h('div', { class: 'card' });
    const detailBox = h('div');

    if (can('material.write')) {
      const f = {
        code: h('input', { placeholder: 'Örn. AMB-03' }),
        name: h('input', { placeholder: 'Örn. Alüminyum Küvet / Zeytinyağı' }),
        itype: h('select', {}, opts(ITEM_TYPE_CREATE_OPTS)),
        cat: h('select', {}, opts([['', '— kategori seçin —'], ...activeCats.map(c => [c.id, c.name])])),
        base: h('select', {}, opts([['kg', 'kg (Kilogram)'], ['lt', 'lt (Litre)'], ['adet', 'adet (Adet)']])),
        barcode: h('input', { class: 'mono', maxlength: 13, placeholder: '13 haneli EAN-13' }),
        crit: h('input', { type: 'number', value: 5, step: 'any', min: 0 }),
        units: h('input', { placeholder: 'koli=100, paket=25' }),
        initQty: h('input', { type: 'number', value: 0, step: 'any', min: 0 }),
        initCost: h('input', { type: 'number', value: 0, step: 'any', min: 0 }),
      };
      pane.append(h('div', { class: 'card' }, h('h3', {}, 'Yeni ürün kartı oluştur (Gıda / Sarf / Ambalaj)'),
        h('div', { class: 'grid' },
          fld('Ürün kodu', f.code), fld('Ürün adı', f.name), fld('Ürün türü', f.itype), fld('Kategori', f.cat), fld('Taban birim', f.base),
          fld('Barkod (EAN-13)', f.barcode), fld('Kritik stok seviyesi', f.crit), fld('Özel birimler', f.units),
          can('stock.move') ? fld('Açılış stoğu (taban)', f.initQty) : null,
          can('stock.move') ? fld('Açılış birim maliyeti ₺', f.initCost) : null,
          h('div', { class: 'row' },
            can('barcode.use') ? h('button', { class: 'ghost', onclick: async () => { f.barcode.value = (await api('GET', '/api/barcode/generate')).barcode; } }, 'Barkod üret') : null,
            h('button', { onclick: async () => {
              const ulist = f.units.value.split(',').map(s => s.trim()).filter(Boolean).map(s => {
                const [unit, factor] = s.split('='); return { unit: (unit || '').trim(), factor: (factor || '').trim() };
              });
              const body = {
                code: f.code.value, name: f.name.value, item_type: f.itype.value, category_id: f.cat.value || null,
                base_unit: f.base.value, barcode: f.barcode.value, critical_stock: f.crit.value, units: ulist,
              };
              if (can('stock.move') && Number(f.initQty.value) > 0) {
                body.initial_stock = f.initQty.value;
                body.initial_cost = f.initCost.value;
              }
              const created = await act(() => api('POST', '/api/products', body), 'Ürün kartı oluşturuldu');
              if (created) {
                f.code.value = f.name.value = f.barcode.value = f.units.value = '';
                f.initQty.value = f.initCost.value = '0';
                selectedId = created.id;
                await loadList();
                await openDetail(created.id);
              }
            } }, 'Ürünü kaydet')))));
    }

    async function loadList() {
      const qs = new URLSearchParams({ status: flt.status.value });
      if (flt.q.value) qs.set('q', flt.q.value);
      if (flt.itype.value) qs.set('item_type', flt.itype.value);
      if (flt.cat.value) qs.set('category_id', flt.cat.value);
      if (flt.unit.value) qs.set('base_unit', flt.unit.value);
      if (flt.crit.checked) qs.set('critical', '1');
      const d = await api('GET', '/api/products?' + qs.toString());
      const s = d.summary || {};
      statsBox.replaceChildren(
        h('div', { class: 'stat' }, h('b', {}, s.total ?? d.items.length), h('span', {}, 'Listelenen ürün')),
        h('div', { class: 'stat' }, h('b', {}, s.sarf_ambalaj_count ?? 0), h('span', {}, `Sarf & Ambalaj (${fm(s.sarf_ambalaj_value)} ₺)`)),
        h('div', { class: 'stat' }, h('b', {}, s.critical_count ?? 0), h('span', {}, `Kritik seviyede (${s.sarf_ambalaj_critical_count ?? 0} sarf/amb.)`)),
        h('div', { class: 'stat' }, h('b', {}, fm(s.total_stock_value) + ' ₺'), h('span', {}, 'Listelenen stok değeri')),
      );
      listBox.replaceChildren(
        h('h3', {}, 'Ürün listesi'),
        typePills(flt.itype.value, val => { flt.itype.value = val; loadList(); }),
        h('div', { class: 'row mb' }, flt.q, flt.itype, flt.cat, flt.unit, flt.status,
          h('label', { class: 'inline' }, flt.crit, 'Yalnızca kritik stoktakiler')),
        table(['Kod', 'Ürün', 'Tür', 'Kategori', 'Barkod', '#Stok', '#Kritik seviye', '#Ort. maliyet', '#Değer', 'Durum', 'Birim dönüşümleri'],
          d.items.map(m => tr([
            h('span', { class: 'mono' }, m.code),
            h('b', {}, m.name),
            typeBadge(m),
            m.category_name || '—',
            h('span', { class: 'mono' }, m.barcode || '—'),
            N(fq(m.stock_qty) + ' ' + m.base_unit),
            N(fq(m.critical_stock) + ' ' + m.base_unit),
            N(fm(m.avg_cost) + ' ₺'),
            N(fm(m.stock_value) + ' ₺'),
            stockBadge(m),
            [...m.standard_units.map(u => badge(u)), ' ', ...m.units.map(u => badge(`1 ${u.unit}=${fq(u.factor)} ${m.base_unit}`, 'warn'))],
          ], {
            class: 'clickable' + (m.is_critical ? ' low' : '') + (selectedId === m.id ? ' selected' : ''),
            onclick: () => { selectedId = m.id; loadList(); openDetail(m.id); },
          })))
      );
    }

    async function openDetail(id) {
      const m = await api('GET', `/api/products/${id}?movements=1`);
      const editable = can('material.write');
      const ef = {
        code: h('input', { value: m.code, disabled: !editable }),
        name: h('input', { value: m.name, disabled: !editable }),
        itype: h('select', { disabled: !editable }, opts(ITEM_TYPE_CREATE_OPTS, m.item_type || 'food')),
        cat: h('select', { disabled: !editable }, opts([['', '— kategorisiz —'], ...categories.filter(c => c.active || c.id === m.category_id).map(c => [c.id, c.name])], m.category_id || '')),
        barcode: h('input', { class: 'mono', maxlength: 13, value: m.barcode || '', disabled: !editable }),
        crit: h('input', { type: 'number', step: 'any', min: 0, value: m.critical_stock, disabled: !editable }),
      };
      const newU = h('input', { placeholder: 'Birim (örn. koli)', size: 12 });
      const newF = h('input', { type: 'number', step: 'any', placeholder: `Kaç ${m.base_unit}?`, size: 12 });

      detailBox.replaceChildren(h('div', { class: 'card' },
        h('div', { class: 'between mb' },
          h('h3', {}, `Ürün detayı: ${m.code} — ${m.name}`),
          h('div', { class: 'row' },
            stockBadge(m),
            can('stock.read') ? h('button', { class: 'small ghost', onclick: () => show('movements', { product_id: m.id }) }, 'Tüm stok hareketleri →') : null,
            h('button', { class: 'small ghost', onclick: () => { selectedId = null; detailBox.replaceChildren(); loadList(); } }, 'Kapat'))),
        h('div', { class: 'grid' },
          fld('Ürün kodu', ef.code), fld('Ürün adı', ef.name), fld('Ürün türü', ef.itype), fld('Kategori', ef.cat),
          fld('Barkod (EAN-13)', ef.barcode), fld(`Kritik stok (${m.base_unit})`, ef.crit)),
        editable ? h('div', { class: 'row mt' },
          h('button', { onclick: async () => {
            const updated = await act(() => api('PUT', `/api/products/${id}`, {
              code: ef.code.value, name: ef.name.value, item_type: ef.itype.value, category_id: ef.cat.value || null,
              barcode: ef.barcode.value, critical_stock: ef.crit.value,
            }), 'Ürün kartı güncellendi');
            if (updated) { await loadList(); await openDetail(id); }
          } }, 'Değişiklikleri kaydet'),
          can('barcode.use') ? h('button', { class: 'ghost', onclick: async () => { ef.barcode.value = (await api('GET', '/api/barcode/generate')).barcode; } }, 'Yeni barkod üret') : null,
          h('button', { class: m.active ? 'danger small' : 'ghost small', onclick: async () => {
            if (await act(() => api('PUT', `/api/products/${id}`, { active: !m.active }), m.active ? 'Ürün pasifleştirildi' : 'Ürün aktifleştirildi')) {
              await loadList(); await openDetail(id);
            }
          } }, m.active ? 'Ürünü pasifleştir' : 'Ürünü aktifleştir')) : null,
        h('div', { class: 'subcard' },
          h('h4', {}, `Birim dönüşümleri (taban birim: ${m.base_unit})`),
          h('div', { class: 'row mb' },
            ...m.standard_units.map(u => badge(`Standart: ${u}`)),
            ...(m.units.length ? m.units.map(u => h('span', { class: 'chip' },
              `1 ${u.unit} = ${fq(u.factor)} ${m.base_unit}`,
              editable ? h('button', { title: 'Birim dönüşümünü kaldır', onclick: async () => {
                if (await act(() => api('DELETE', `/api/products/${id}/units/${encodeURIComponent(u.unit)}`), 'Birim dönüşümü kaldırıldı')) {
                  await loadList(); await openDetail(id);
                }
              } }, '✕') : null)) : [h('span', { class: 'muted' }, 'Özel ambalaj dönüşümü tanımlı değil')])),
          editable ? h('div', { class: 'row' }, newU, newF,
            h('button', { class: 'small', onclick: async () => {
              if (await act(() => api('POST', `/api/products/${id}/units`, { unit: newU.value, factor: newF.value }), 'Birim dönüşümü eklendi')) {
                await loadList(); await openDetail(id);
              }
            } }, '+ Dönüşüm ekle')) : null),
        m.recent_movements ? h('div', { class: 'mt' },
          h('h3', {}, `Son stok hareketleri (toplam ${m.movement_count})`),
          movTable(m.recent_movements)) : null
      ));
    }

    flt.q.oninput = () => loadList();
    flt.itype.onchange = () => loadList();
    flt.cat.onchange = () => loadList();
    flt.unit.onchange = () => loadList();
    flt.status.onchange = () => loadList();
    flt.crit.onchange = () => loadList();

    pane.append(listBox, detailBox);
    await loadList();
    if (selectedId) await openDetail(selectedId);
  }

  async function renderCategoriesTab() {
    await fetchCats();
    const box = h('div', { class: 'card' });
    const rows = categories.map(c => {
      if (!can('material.write')) {
        return tr([h('span', { class: 'mono' }, c.code), c.name, c.description || '—', N(c.product_count), c.active ? badge('Aktif', 'ok') : badge('Pasif', 'bad'), '']);
      }
      const ni = h('input', { value: c.name }), di = h('input', { value: c.description || '' });
      return tr([
        h('span', { class: 'mono' }, c.code), ni, di, N(c.product_count),
        c.active ? badge('Aktif', 'ok') : badge('Pasif', 'bad'),
        h('div', { class: 'row' },
          h('button', { class: 'small', onclick: async () => {
            if (await act(() => api('PUT', `/api/categories/${c.id}`, { name: ni.value, description: di.value }), 'Kategori güncellendi')) renderCategoriesTab();
          } }, 'Kaydet'),
          h('button', { class: 'small ghost', onclick: async () => {
            if (await act(() => api('PUT', `/api/categories/${c.id}`, { active: !c.active }), 'Durum güncellendi')) renderCategoriesTab();
          } }, c.active ? 'Pasifleştir' : 'Aktifleştir')),
      ]);
    });
    const kids = [h('h3', {}, 'Ürün kategorileri'), table(['Kod', 'Kategori adı', 'Açıklama', '#Aktif ürün', 'Durum', ''], rows)];
    if (can('material.write')) {
      const cc = h('input', { placeholder: 'Kod (opsiyonel)', size: 12 }), cn = h('input', { placeholder: 'Kategori adı' }), cd = h('input', { placeholder: 'Açıklama' });
      kids.push(h('div', { class: 'row mt' }, cc, cn, cd,
        h('button', { onclick: async () => {
          if (await act(() => api('POST', '/api/categories', { code: cc.value, name: cn.value, description: cd.value }), 'Kategori oluşturuldu')) renderCategoriesTab();
        } }, '+ Yeni kategori')));
    }
    box.replaceChildren(...kids);
    pane.replaceChildren(box);
  }

  async function renderUnitsTab() {
    const udata = await api('GET', '/api/units?all=1');
    const dimLabel = { mass: 'Ağırlık', volume: 'Hacim', count: 'Adet', package: 'Ambalaj (ürüne özel)' };
    const box = h('div', { class: 'card' });
    const rows = udata.items.map(u => tr([
      h('span', { class: 'mono' }, u.code),
      u.name,
      dimLabel[u.dimension] || u.dimension,
      u.is_base ? badge('Taban birim', 'ok') : (u.factor_to_base ? `1 ${u.code} = ${fq(u.factor_to_base)} ${u.base_code}` : 'Ürün kartında tanımlanır'),
      u.active ? badge('Aktif', 'ok') : badge('Pasif', 'bad'),
      (can('material.write') && !u.is_base) ? h('button', { class: 'small ghost', onclick: async () => {
        if (await act(() => api('PUT', `/api/units/${u.id}`, { active: !u.active }), 'Birim güncellendi')) renderUnitsTab();
      } }, u.active ? 'Pasifleştir' : 'Aktifleştir') : '',
    ]));
    const kids = [h('h3', {}, 'Birim tanımları'), table(['Kod', 'Birim adı', 'Boyut', 'Sabit dönüşüm', 'Durum', ''], rows)];
    if (can('material.write')) {
      const uc = h('input', { placeholder: 'Kod (örn. ton, bidon)', size: 14 });
      const un = h('input', { placeholder: 'Ad (örn. Ton, Bidon)', size: 14 });
      const ud = h('select', {}, opts([['package', 'Ambalaj (ürüne özel)'], ['mass', 'Ağırlık (-> kg)'], ['volume', 'Hacim (-> lt)'], ['count', 'Adet (-> adet)']]));
      const uf = h('input', { type: 'number', step: 'any', placeholder: 'Katsayı (ambalajda boş)', size: 16 });
      kids.push(h('div', { class: 'row mt' }, uc, un, ud, uf,
        h('button', { onclick: async () => {
          const body = { code: uc.value, name: un.value, dimension: ud.value };
          if (ud.value !== 'package') body.factor_to_base = uf.value;
          if (await act(() => api('POST', '/api/units', body), 'Birim tanımlandı')) renderUnitsTab();
        } }, '+ Birim tanımla')));
    }
    box.replaceChildren(...kids);
    pane.replaceChildren(box);
  }

  root.append(statsBox, tabBar, pane);
  renderTabs();
  await renderPane();
}

// =========================================== 2) STOK HAREKETLERİ YÖNETİMİ
async function vMovements(root, params = {}) {
  const statsBox = h('div', { class: 'stats' });
  const tabBar = h('div', { class: 'tabs' });
  const pane = h('div');
  let activeTab = params.tab || 'ledger';
  let offset = 0;
  const limit = 40;

  const [matsRes, catsRes, evsRes, compsRes, invsRes, stockRes] = await Promise.all([
    can('material.read') ? api('GET', '/api/products?status=all') : Promise.resolve({ items: [] }),
    can('material.read') ? api('GET', '/api/categories') : Promise.resolve({ items: [] }),
    can('event.read') ? api('GET', '/api/events') : Promise.resolve({ items: [] }),
    can('supplier.read') ? api('GET', '/api/companies') : Promise.resolve({ items: [] }),
    can('invoice.read') ? api('GET', '/api/invoices') : Promise.resolve({ items: [] }),
    api('GET', '/api/stock'),
  ]);
  const allProducts = matsRes.items;
  const activeProducts = allProducts.filter(m => m.active);
  const byProdId = Object.fromEntries(activeProducts.map(m => [m.id, m]));

  const flt = {
    q: h('input', { placeholder: 'Ara: ürün, kod, belge no, not' }),
    itype: h('select', {}, opts(ITEM_TYPE_OPTS, params.item_type || '')),
    prod: h('select', {}, opts([['', 'Tüm ürünler'], ...allProducts.map(m => [m.id, `${m.code} · ${m.name}`])], params.product_id || '')),
    cat: h('select', {}, opts([['', 'Tüm kategoriler'], ...catsRes.items.map(c => [c.id, c.name])])),
    dir: h('select', {}, opts([['', 'Giriş + Çıkış'], ['in', 'Yalnızca Giriş (+)'], ['out', 'Yalnızca Çıkış (−)']])),
    kind: h('select', {}, opts([['', 'Tüm hareket türleri'], ...Object.entries(KIND)])),
    ev: h('select', {}, opts([['', 'Tüm etkinlikler'], ...evsRes.items.map(e => [e.id, `${e.code} · ${e.name}`])], params.event_id || '')),
    inv: h('select', {}, opts([['', 'Tüm faturalar'], ...invsRes.items.map(i => [i.id, `${i.invoice_no} (${i.company_name})`])], params.invoice_id || '')),
    comp: h('select', {}, opts([['', 'Tüm firmalar'], ...compsRes.items.map(c => [c.id, c.name])])),
    from: h('input', { type: 'date' }),
    to: h('input', { type: 'date' }),
  };

  function renderTabs() {
    const defs = [['ledger', 'Hareket Defteri & İzleme']];
    if (can('stock.move')) defs.push(['create', 'Yeni Stok Hareketi Kaydet']);
    if (can('stock.adjust')) defs.push(['adjust', 'Sayım Düzeltmesi']);
    defs.push(['critical', `Stok & Kritik Seviye (${stockRes.critical_count})`]);
    tabBar.replaceChildren(...defs.map(([id, lbl]) =>
      h('button', { class: activeTab === id ? 'active' : '', onclick: () => { activeTab = id; renderTabs(); renderPane(); } }, lbl)));
  }

  async function renderPane() {
    pane.replaceChildren();
    if (activeTab === 'create' && can('stock.move')) return renderCreateMovementTab();
    if (activeTab === 'adjust' && can('stock.adjust')) return renderAdjustTab();
    if (activeTab === 'critical') return renderStockSummaryTab();
    return renderLedgerTab();
  }

  async function renderLedgerTab() {
    const box = h('div', { class: 'card' });
    const detail = h('div');

    async function loadLedger() {
      const qs = new URLSearchParams({ limit: String(limit), offset: String(offset) });
      if (flt.q.value) qs.set('q', flt.q.value);
      if (flt.itype.value) qs.set('item_type', flt.itype.value);
      if (flt.prod.value) qs.set('product_id', flt.prod.value);
      if (flt.cat.value) qs.set('category_id', flt.cat.value);
      if (flt.dir.value) qs.set('direction', flt.dir.value);
      if (flt.kind.value) qs.set('kind', flt.kind.value);
      if (flt.ev.value) qs.set('event_id', flt.ev.value);
      if (flt.inv.value) qs.set('invoice_id', flt.inv.value);
      if (flt.comp.value) qs.set('company_id', flt.comp.value);
      if (flt.from.value) qs.set('date_from', flt.from.value);
      if (flt.to.value) qs.set('date_to', flt.to.value);

      const d = await api('GET', '/api/stock/movements?' + qs.toString());
      const s = d.summary || {};
      statsBox.replaceChildren(
        h('div', { class: 'stat' }, h('b', {}, d.total), h('span', {}, 'Eşleşen hareket')),
        h('div', { class: 'stat' }, h('b', {}, `${s.in_count || 0} (+)`), h('span', {}, `Giriş · ${fm(s.total_in_cost)} ₺`)),
        h('div', { class: 'stat' }, h('b', {}, `${s.out_count || 0} (−)`), h('span', {}, `Çıkış · ${fm(s.total_out_cost)} ₺`)),
        h('div', { class: 'stat' }, h('b', {}, stockRes.critical_count), h('span', {}, 'Kritik stok uyarısı')),
      );

      box.replaceChildren(
        h('div', { class: 'between mb' },
          h('h3', {}, 'Stok hareketleri defteri'),
          h('button', { class: 'small ghost', onclick: () => {
            Object.values(flt).forEach(el => { el.value = ''; });
            offset = 0; loadLedger();
          } }, 'Filtreleri temizle')),
        typePills(flt.itype.value, val => { flt.itype.value = val; offset = 0; loadLedger(); }),
        h('div', { class: 'grid mb' },
          fld('Arama', flt.q), fld('Ürün türü', flt.itype), fld('Ürün', flt.prod), fld('Kategori', flt.cat), fld('Yön', flt.dir), fld('Hareket türü', flt.kind),
          fld('Etkinlik', flt.ev), fld('Fatura', flt.inv), fld('Firma', flt.comp), fld('Başlangıç', flt.from), fld('Bitiş', flt.to)),
        movTable(d.items, async (mov) => {
          const full = await api('GET', `/api/stock/movements/${mov.id}`);
          detail.replaceChildren(h('div', { class: 'card' },
            h('div', { class: 'between' },
              h('h3', {}, `Hareket #${full.id} — ${full.material_name} (${full.material_code})`),
              h('button', { class: 'small ghost', onclick: () => detail.replaceChildren() }, 'Kapat')),
            h('p', { class: 'muted' },
              `Tarih: ${full.movement_date} · Kayıt: ${full.ts.replace('T', ' ').slice(0, 19)} · Kullanıcı: ${full.username} · ` +
              `İşlem: ${fq(full.tx_qty)} ${full.tx_unit} → Taban değişim: ${full.qty_delta} ${full.base_unit} · ` +
              `Birim maliyet: ${fm(full.unit_cost)} ₺ · Toplam: ${fm(full.total_cost)} ₺ · Sonraki bakiye: ${fq(full.balance_after)} ${full.base_unit}`),
            h('div', { class: 'row' },
              full.event_id && can('event.read') ? h('button', { class: 'small ghost', onclick: () => show('events', { event_id: full.event_id }) }, `🎪 Etkinliğe git (${full.event_code})`) : null,
              full.invoice_id && can('invoice.read') ? h('button', { class: 'small ghost', onclick: () => show('invoices', { invoice_id: full.invoice_id }) }, `🧾 Faturaya git (${full.invoice_no})`) : null,
              can('material.read') ? h('button', { class: 'small ghost', onclick: () => show('products', { product_id: full.material_id }) }, '📦 Ürün kartına git') : null)));
        }),
        h('div', { class: 'row mt' },
          h('button', { class: 'small ghost', disabled: offset === 0, onclick: () => { offset = Math.max(0, offset - limit); loadLedger(); } }, '← Yeni'),
          h('span', { class: 'muted' }, d.total ? `${offset + 1}-${Math.min(offset + limit, d.total)} / ${d.total}` : '0 kayıt'),
          h('button', { class: 'small ghost', disabled: offset + limit >= d.total, onclick: () => { offset += limit; loadLedger(); } }, 'Eski →'))
      );
    }

    Object.entries(flt).forEach(([k, el]) => {
      const fn = () => { offset = 0; loadLedger(); };
      if (k === 'q') el.oninput = fn; else el.onchange = fn;
    });
    pane.append(detail, box);
    await loadLedger();
  }

  function renderCreateMovementTab() {
    const errBox = h('div');
    const kindChoices = [
      ['manual_in', 'Manuel Stok Girişi (+)'],
      ['manual_out', 'Manuel Stok Çıkışı / Sarf (−)'],
      ['waste', 'Fire / Zayi Çıkışı (−)'],
    ];
    if (can('event.dispatch')) {
      kindChoices.push(['event_out', 'Etkinlik Ek Sevkiyatı (−)'], ['event_return', 'Etkinlikten Ürün İadesi (+)']);
    }
    const lines = [];
    const f = {
      kind: h('select', {}, opts(kindChoices)),
      date: h('input', { type: 'date', value: today() }),
      ev: h('select', {}, opts([['', '— etkinlik seçin (opsiyonel) —'], ...evsRes.items.filter(e => e.status !== 'cancelled').map(e => [e.id, `${e.code} · ${e.name}`])])),
      comp: h('select', {}, opts([['', '— firma seçin (opsiyonel) —'], ...compsRes.items.filter(c => c.active).map(c => [c.id, c.name])])),
      note: h('input', { placeholder: 'Hareket açıklaması (zorunlu)' }),
    };
    const bc = h('input', { class: 'mono', placeholder: 'Barkod okutun / yazıp Enter', maxlength: 13, onkeydown: async ev => {
      if (ev.key !== 'Enter') return; ev.preventDefault();
      const r = await act(() => api('POST', '/api/barcode/scan', { barcode: bc.value })); bc.value = '';
      if (!r) return;
      if (!r.valid || !r.material) return toast(r.message, 'err');
      addLine(r.material); toast(r.material.name + ' eklendi', 'ok');
    } });
    const pick = h('select', {}, opts([['', '— ürün seçip satır ekle —'], ...activeProducts.map(m => [m.id, `${m.code} · ${m.name} (stok: ${fq(m.stock_qty)} ${m.base_unit})`])]));
    pick.addEventListener('change', () => { if (pick.value) { addLine(byProdId[pick.value]); pick.value = ''; } });
    const lbox = h('div');

    function addLine(m) {
      const ex = lines.find(l => l.m.id === m.id);
      if (ex) ex.qty = String(Number(ex.qty) + 1);
      else lines.push({ m, qty: '1', unit: m.base_unit, price: '' });
      drawLines();
    }
    function drawLines() {
      const isIn = f.kind.value === 'manual_in';
      lbox.replaceChildren(table(
        ['Ürün', '#Mevcut stok', 'Miktar', 'Birim', isIn ? 'Birim fiyat ₺ (opsiyonel)' : 'Maliyet', ''],
        lines.map((l, ix) => tr([
          `${l.m.code} · ${l.m.name}`,
          N(`${fq(l.m.stock_qty)} ${l.m.base_unit}`),
          h('input', { type: 'number', step: 'any', min: 0, value: l.qty, size: 7, oninput: e => { l.qty = e.target.value; } }),
          h('select', { onchange: e => { l.unit = e.target.value; } }, opts(productUnitsList(l.m).map(u => [u, u]), l.unit)),
          isIn ? h('input', { type: 'number', step: 'any', min: 0, placeholder: 'Ort. maliyet', value: l.price, size: 9, oninput: e => { l.price = e.target.value; } })
               : h('span', { class: 'muted' }, `Ort. ${fm(l.m.avg_cost)} ₺/${l.m.base_unit}`),
          h('button', { class: 'small ghost', onclick: () => { lines.splice(ix, 1); drawLines(); } }, '✕'),
        ]))
      ));
    }
    f.kind.addEventListener('change', drawLines);
    drawLines();

    pane.append(errBox, h('div', { class: 'card' },
      h('h3', {}, 'Doğrudan stok hareketi kaydet'),
      h('div', { class: 'grid' },
        fld('Hareket türü', f.kind), fld('Hareket tarihi', f.date),
        fld('İlişkili etkinlik', f.ev), fld('İlişkili firma', f.comp), fld('Açıklama', f.note)),
      h('div', { class: 'grid mt' },
        can('barcode.use') ? fld('📟 Barkod okuyucu', bc) : null,
        fld('Listeden ürün ekle', pick)),
      h('div', { class: 'mt' }, lbox),
      h('div', { class: 'row mt' },
        h('button', { onclick: async () => {
          errBox.replaceChildren();
          const body = {
            kind: f.kind.value, movement_date: f.date.value,
            event_id: f.ev.value || null, company_id: f.comp.value || null, note: f.note.value,
            lines: lines.map(l => ({
              product_id: l.m.id, qty: l.qty, unit: l.unit,
              ...(f.kind.value === 'manual_in' && l.price !== '' ? { unit_price: l.price } : {}),
            })),
          };
          try {
            const res = await api('POST', '/api/stock/movements', body);
            const warn = res.critical_alerts && res.critical_alerts.length
              ? ` (${res.critical_alerts.length} ürün kritik seviyede!)` : '';
            toast('Stok hareketi kaydedildi' + warn, 'ok');
            show('movements');
          } catch (err) {
            toast(err.message, 'err');
            if (err.data && err.data.shortages) errBox.append(shortageCard(err.data.shortages));
          }
        } }, 'Hareketi kaydet'))));
  }

  function renderAdjustTab() {
    if (!activeProducts.length) {
      pane.append(h('div', { class: 'card muted' }, 'Henüz aktif ürün yok.'));
      return;
    }
    const prodSel = h('select', {}, opts(activeProducts.map(m => [m.id, `${m.code} · ${m.name} (mevcut: ${fq(m.stock_qty)} ${m.base_unit})`])));
    const unitSel = h('select');
    const qtyInp = h('input', { type: 'number', step: 'any', min: 0, value: 0 });
    const reasonInp = h('input', { placeholder: 'Örn. Ay sonu depo sayım farkı' });
    function syncUnits() {
      const m = byProdId[prodSel.value] || activeProducts[0];
      unitSel.replaceChildren(...opts(productUnitsList(m).map(u => [u, u]), m.base_unit));
      qtyInp.value = m.stock_qty;
    }
    prodSel.addEventListener('change', syncUnits);
    syncUnits();
    pane.append(h('div', { class: 'card' },
      h('h3', {}, 'Fiziksel stok sayım düzeltmesi'),
      h('p', { class: 'muted' }, 'Depodaki fiili sayım miktarını girin; sistem aradaki farkı otomatik giriş veya çıkış hareketi olarak kaydeder.'),
      h('div', { class: 'grid' },
        fld('Ürün', prodSel), fld('Sayılan yeni miktar', qtyInp), fld('Birim', unitSel), fld('Sayım gerekçesi', reasonInp),
        h('button', { onclick: async () => {
          if (await act(() => api('POST', '/api/stock/adjust', {
            product_id: prodSel.value, new_qty: qtyInp.value, unit: unitSel.value, reason: reasonInp.value,
          }), 'Stok sayım düzeltmesi işlendi')) show('movements');
        } }, 'Sayımı uygula'))));
  }

  async function renderStockSummaryTab() {
    const critOnly = h('input', { type: 'checkbox' });
    const typeSel = h('select', {}, opts(ITEM_TYPE_OPTS));
    const box = h('div', { class: 'card' });
    async function loadSummary() {
      const qs = new URLSearchParams();
      if (critOnly.checked) qs.set('critical', '1');
      if (typeSel.value) qs.set('item_type', typeSel.value);
      const d = await api('GET', '/api/stock?' + qs.toString());
      box.replaceChildren(
        h('div', { class: 'between mb' },
          h('h3', {}, `Güncel stok ve kritik seviyeler — Toplam: ${fm(d.total_value)} ₺ (Sarf & Ambalaj: ${fm(d.sarf_ambalaj_value)} ₺)`),
          h('div', { class: 'row' }, typeSel, h('label', { class: 'inline' }, critOnly, 'Sadece kritik seviyedekiler'))),
        table(['Kod', 'Ürün', 'Tür', 'Kategori', '#Mevcut stok', '#Kritik seviye', '#Kritik eksik', '#Ort. maliyet', '#Değer', 'Durum'],
          d.items.map(m => tr([
            h('span', { class: 'mono' }, m.code), m.name, typeBadge(m), m.category_name || '—',
            N(fq(m.stock_qty) + ' ' + m.base_unit), N(fq(m.critical_stock) + ' ' + m.base_unit),
            N(fq(m.critical_deficit) + ' ' + m.base_unit), N(fm(m.avg_cost) + ' ₺'), N(fm(m.stock_value) + ' ₺'),
            stockBadge(m),
          ], {
            class: 'clickable' + (m.is_critical ? ' low' : ''),
            onclick: () => { flt.prod.value = String(m.id); activeTab = 'ledger'; renderTabs(); renderPane(); },
          })))
      );
    }
    critOnly.onchange = () => loadSummary();
    typeSel.onchange = () => loadSummary();
    pane.append(box);
    await loadSummary();
  }

  root.append(statsBox, tabBar, pane);
  renderTabs();
  await renderPane();
}

// ================================================= 3) ETKİNLİKLER YÖNETİMİ
const EV_STATUS = { planned: ['Planlandı', 'warn'], completed: ['Sevk edildi', 'ok'], cancelled: ['İptal', 'bad'] };
async function vEvents(root, params = {}) {
  const statsBox = h('div', { class: 'stats' });
  const formHost = h('div');
  const errBox = h('div');
  const listBox = h('div', { class: 'card' });
  const detailBox = h('div');

  const [d0, matsRes, recsRes, compsRes] = await Promise.all([
    api('GET', '/api/events'),
    can('material.read') ? api('GET', '/api/products') : Promise.resolve({ items: [] }),
    can('recipe.read') ? api('GET', '/api/recipes') : Promise.resolve({ items: [] }),
    can('supplier.read') ? api('GET', '/api/companies?type=customer&active=1') : Promise.resolve({ items: [] }),
  ]);
  const mats = matsRes.items, recs = recsRes.items.filter(r => r.active), comps = compsRes.items;
  const byMatId = Object.fromEntries(mats.map(m => [m.id, m]));
  let selectedId = params.event_id || null;

  const flt = {
    q: h('input', { placeholder: 'Ara: kod, etkinlik adı, mekan, firma' }),
    status: h('select', {}, opts([['', 'Tüm durumlar'], ['planned', 'Planlananlar'], ['completed', 'Sevk edilenler'], ['cancelled', 'İptal edilenler']])),
    type: h('select', {}, opts([['', 'Tüm türler'], ...Object.entries(d0.event_types)])),
    from: h('input', { type: 'date' }),
    to: h('input', { type: 'date' }),
  };

  function buildEditor(editingEvent = null) {
    formHost.replaceChildren();
    if (!can('event.write')) return;
    const isEdit = Boolean(editingEvent);
    const items = isEdit ? editingEvent.items.map(it => it.item_kind === 'recipe'
      ? { kind: 'recipe', r: { id: it.recipe_id, name: it.item_name }, qty: String(it.qty) }
      : { kind: 'product', m: byMatId[it.material_id] || { id: it.material_id, name: it.item_name, base_unit: it.base_unit, standard_units: [], units: [] }, qty: String(it.qty), unit: it.unit }) : [];

    const f = {
      code: h('input', { value: isEdit ? editingEvent.code : '', disabled: isEdit, placeholder: 'Otomatik (ETK-...)' }),
      name: h('input', { value: isEdit ? editingEvent.name : '', placeholder: 'Örn. ABC Holding Lansman Kokteyli' }),
      type: h('select', {}, opts(Object.entries(d0.event_types), isEdit ? editingEvent.event_type : 'kurumsal')),
      comp: h('select', {}, opts([['', '— müşteri firma (opsiyonel) —'], ...comps.map(c => [c.id, c.name])], isEdit ? (editingEvent.company_id || '') : '')),
      date: h('input', { type: 'date', value: isEdit ? editingEvent.event_date : today() }),
      guests: h('input', { type: 'number', value: isEdit ? editingEvent.guest_count : 100, min: 1 }),
      loc: h('input', { value: isEdit ? (editingEvent.location || '') : '', placeholder: 'Mekan / salon' }),
      note: h('input', { value: isEdit ? (editingEvent.note || '') : '' }),
      dispatch: h('input', { type: 'checkbox' }),
    };
    const bc = h('input', { class: 'mono', placeholder: 'Barkod okutun / Enter', maxlength: 13, onkeydown: async ev => {
      if (ev.key !== 'Enter') return; ev.preventDefault();
      const r = await act(() => api('POST', '/api/barcode/scan', { barcode: bc.value })); bc.value = '';
      if (!r || !r.valid || !r.material) return r && toast(r.message, 'err');
      items.push({ kind: 'product', m: byMatId[r.material.id] || r.material, qty: '1', unit: r.material.base_unit });
      drawItems();
    } });
    const pickMat = h('select', {}, opts([['', '— doğrudan ürün ekle —'], ...mats.map(m => [m.id, `${m.code} · ${m.name} (stok: ${fq(m.stock_qty)} ${m.base_unit})`])]));
    const pickRec = h('select', {}, opts([['', '— reçete ekle —'], ...recs.map(r => [r.id, `${r.name} (${r.yield_portions} pors.)`])]));
    const ibox = h('div', { class: 'mt' });

    pickMat.addEventListener('change', () => {
      if (!pickMat.value) return;
      const m = byMatId[pickMat.value];
      items.push({ kind: 'product', m, qty: '1', unit: m.base_unit });
      pickMat.value = ''; drawItems();
    });
    pickRec.addEventListener('change', () => {
      if (!pickRec.value) return;
      const r = recs.find(x => x.id == pickRec.value);
      items.push({ kind: 'recipe', r, qty: String(f.guests.value || r.yield_portions) });
      pickRec.value = ''; drawItems();
    });

    function drawItems() {
      ibox.replaceChildren(table(['Tür', 'Kalem', 'Miktar / Porsiyon', 'Birim', ''], items.map((it, ix) => {
        if (it.kind === 'recipe') {
          return tr([badge('Reçete'), it.r.name,
            h('input', { type: 'number', min: 1, value: it.qty, size: 7, oninput: ev => { it.qty = ev.target.value; } }),
            'porsiyon',
            h('button', { class: 'small ghost', onclick: () => { items.splice(ix, 1); drawItems(); } }, '✕')]);
        }
        return tr([badge('Ürün', 'warn'), it.m.name,
          h('input', { type: 'number', step: 'any', min: 0, value: it.qty, size: 7, oninput: ev => { it.qty = ev.target.value; } }),
          h('select', { onchange: ev => { it.unit = ev.target.value; } }, opts(productUnitsList(it.m).map(u => [u, u]), it.unit)),
          h('button', { class: 'small ghost', onclick: () => { items.splice(ix, 1); drawItems(); } }, '✕')]);
      })));
    }
    drawItems();

    formHost.append(h('div', { class: 'card' },
      h('div', { class: 'between mb' },
        h('h3', {}, isEdit ? `Etkinlik planını düzenle: ${editingEvent.code}` : 'Yeni etkinlik planla'),
        isEdit ? h('button', { class: 'small ghost', onclick: () => buildEditor(null) }, 'Yeni etkinlik moduna dön') : null),
      h('div', { class: 'grid' },
        fld('Etkinlik kodu', f.code), fld('Etkinlik adı', f.name), fld('Etkinlik türü', f.type), fld('Müşteri firma', f.comp),
        fld('Tarih', f.date), fld('Kişi sayısı', f.guests), fld('Mekan', f.loc), fld('Not', f.note)),
      h('div', { class: 'grid mt' },
        can('barcode.use') ? fld('📟 Barkodla ürün ekle', bc) : null,
        fld('Listeden ürün ekle', pickMat), fld('Reçete ekle', pickRec)),
      ibox,
      h('div', { class: 'row mt' },
        (!isEdit && can('event.dispatch')) ? h('label', { class: 'inline' }, f.dispatch, 'Kaydederken depodan hemen düş (Sevk et)') : null,
        h('button', { onclick: async () => {
          errBox.replaceChildren();
          const body = {
            ...(isEdit ? {} : { code: f.code.value }),
            name: f.name.value, event_type: f.type.value, company_id: f.comp.value || null,
            event_date: f.date.value, guest_count: f.guests.value, location: f.loc.value, note: f.note.value,
            ...(!isEdit && can('event.dispatch') ? { dispatch: f.dispatch.checked } : {}),
            items: items.map(it => it.kind === 'recipe'
              ? { item_kind: 'recipe', recipe_id: it.r.id, qty: it.qty }
              : { item_kind: 'product', product_id: it.m.id, qty: it.qty, unit: it.unit }),
          };
          try {
            const ev = isEdit
              ? await api('PUT', `/api/events/${editingEvent.id}`, body)
              : await api('POST', '/api/events', body);
            toast(isEdit ? 'Etkinlik planı güncellendi' : (f.dispatch.checked ? 'Etkinlik kaydedildi ve sevk edildi' : 'Etkinlik planlandı'), 'ok');
            selectedId = ev.id;
            buildEditor(null);
            await loadList();
            await openEvent(ev.id);
          } catch (err) {
            toast(err.message, 'err');
            if (err.data && err.data.shortages) errBox.append(shortageCard(err.data.shortages));
          }
        } }, isEdit ? 'Plan değişikliklerini kaydet' : 'Etkinliği kaydet'))));
  }

  async function loadList() {
    const qs = new URLSearchParams();
    if (flt.q.value) qs.set('q', flt.q.value);
    if (flt.status.value) qs.set('status', flt.status.value);
    if (flt.type.value) qs.set('event_type', flt.type.value);
    if (flt.from.value) qs.set('date_from', flt.from.value);
    if (flt.to.value) qs.set('date_to', flt.to.value);
    const d = await api('GET', '/api/events?' + qs.toString());
    const s = d.summary || {};
    statsBox.replaceChildren(
      h('div', { class: 'stat' }, h('b', {}, s.planned_count ?? 0), h('span', {}, 'Planlanan etkinlik')),
      h('div', { class: 'stat' }, h('b', {}, s.completed_count ?? 0), h('span', {}, 'Sevk edilen etkinlik')),
      h('div', { class: 'stat' }, h('b', {}, s.cancelled_count ?? 0), h('span', {}, 'İptal edilen')),
      h('div', { class: 'stat' }, h('b', {}, fm(s.completed_total_cost) + ' ₺'), h('span', {}, 'Gerçekleşen etkinlik maliyeti')),
    );
    listBox.replaceChildren(
      h('h3', {}, 'Etkinlik listesi'),
      h('div', { class: 'row mb' }, flt.q, flt.status, flt.type, flt.from, flt.to),
      table(['Kod', 'Tarih', 'Etkinlik', 'Tür', 'Müşteri firma', '#Kişi', '#Kalem', '#Hareket', '#Maliyet', 'Durum'], d.items.map(e => {
        const [stTxt, stCls] = EV_STATUS[e.status] || [e.status, ''];
        return tr([
          h('span', { class: 'mono' }, e.code), e.event_date, h('b', {}, e.name), e.event_type_label,
          e.company_name || '—', N(e.guest_count), N(e.item_count), N(e.movement_count),
          N(fm(e.total_cost) + ' ₺'), badge(stTxt, stCls),
        ], {
          class: 'clickable' + (selectedId === e.id ? ' selected' : ''),
          onclick: () => { selectedId = e.id; loadList(); openEvent(e.id); },
        });
      }))
    );
  }

  async function openEvent(id) {
    errBox.replaceChildren();
    const e = await api('GET', '/api/events/' + id);
    const [stTxt, stCls] = EV_STATUS[e.status] || [e.status, ''];
    const opPanels = [];

    // Planlanan etkinlik: düzenle & sevk et paneli
    if (e.status === 'planned') {
      const dispDate = h('input', { type: 'date', value: e.event_date });
      const dispNote = h('input', { placeholder: 'Sevkiyat notu (opsiyonel)' });
      opPanels.push(h('div', { class: 'subcard' },
        h('div', { class: 'row' },
          can('event.write') ? h('button', { class: 'ghost', onclick: () => buildEditor(e) }, '✎ Planı düzenle') : null,
          can('event.dispatch') ? [
            fld('Sevk tarihi', dispDate), fld('Sevk notu', dispNote),
            h('button', { onclick: async () => {
              errBox.replaceChildren();
              try {
                await api('POST', `/api/events/${id}/dispatch`, { movement_date: dispDate.value, note: dispNote.value });
                toast('Etkinlik sevkiyatı tamamlandı, stoktan düşüldü', 'ok');
                await loadList(); await openEvent(id);
              } catch (err) {
                toast(err.message, 'err');
                if (err.data && err.data.shortages) errBox.append(shortageCard(err.data.shortages));
              }
            } }, '📦 Depodan sevk et (Stoktan düş)'),
          ] : null)));
    }

    // Sevk edilmiş etkinlik: kart içi iade ve ek sevkiyat formları
    if (e.status === 'completed' && can('event.dispatch') && e.dispatched_summary.length) {
      const retProd = h('select', {}, opts(e.dispatched_summary.map(s => [s.material_id, `${s.code} · ${s.name} (net kullanılan: ${fq(s.net_used_qty)} ${s.base_unit})`])));
      const retUnit = h('select');
      const retQty = h('input', { type: 'number', step: 'any', min: 0, value: 1, size: 7 });
      const retNote = h('input', { value: 'Etkinlik sonu artan ürün iadesi' });
      const syncRetUnit = () => {
        const m = byMatId[retProd.value];
        const ul = m ? productUnitsList(m) : ['adet'];
        retUnit.replaceChildren(...opts(ul.map(u => [u, u]), m ? m.base_unit : 'adet'));
      };
      retProd.addEventListener('change', syncRetUnit);
      syncRetUnit();
      opPanels.push(h('div', { class: 'subcard' },
        h('h4', {}, '↩ Etkinlikten artan sağlam ürün iadesi al'),
        h('div', { class: 'grid' },
          fld('Ürün', retProd), fld('İade miktarı', retQty), fld('Birim', retUnit), fld('Açıklama', retNote),
          h('button', { class: 'ghost', onclick: async () => {
            if (await act(() => api('POST', `/api/events/${id}/return`, {
              lines: [{ product_id: retProd.value, qty: retQty.value, unit: retUnit.value }],
              note: retNote.value,
            }), 'İade depoya alındı')) { await loadList(); await openEvent(id); }
          } }, 'İadeyi depoya al'))));
    }

    if (e.status === 'completed' && can('stock.move') && can('event.dispatch') && mats.length) {
      const exProd = h('select', {}, opts(mats.map(m => [m.id, `${m.code} · ${m.name} (stok: ${fq(m.stock_qty)} ${m.base_unit})`])));
      const exUnit = h('select');
      const exQty = h('input', { type: 'number', step: 'any', min: 0, value: 1, size: 7 });
      const exNote = h('input', { value: 'Etkinlik ek ürün sevkiyatı' });
      const syncExUnit = () => {
        const m = byMatId[exProd.value] || mats[0];
        exUnit.replaceChildren(...opts(productUnitsList(m).map(u => [u, u]), m.base_unit));
      };
      exProd.addEventListener('change', syncExUnit);
      syncExUnit();
      opPanels.push(h('div', { class: 'subcard' },
        h('h4', {}, '➕ Etkinliğe ek ürün çıkışı yap'),
        h('div', { class: 'grid' },
          fld('Ürün', exProd), fld('Ek miktar', exQty), fld('Birim', exUnit), fld('Açıklama', exNote),
          h('button', { class: 'ghost', onclick: async () => {
            if (await act(() => api('POST', '/api/stock/movements', {
              kind: 'event_out', event_id: id, movement_date: e.event_date, note: exNote.value,
              lines: [{ product_id: exProd.value, qty: exQty.value, unit: exUnit.value }],
            }), 'Ek ürün sevkiyatı kaydedildi')) { await loadList(); await openEvent(id); }
          } }, 'Ek çıkış kaydet'))));
    }

    if (e.status !== 'cancelled' && can('event.cancel')) {
      const cancelReason = h('input', { placeholder: 'İptal gerekçesi (en az 3 karakter)' });
      opPanels.push(h('div', { class: 'subcard' },
        h('div', { class: 'row' },
          cancelReason,
          h('button', { class: 'danger small', onclick: async () => {
            if (await act(() => api('POST', `/api/events/${id}/cancel`, { reason: cancelReason.value }), 'Etkinlik iptal edildi')) {
              await loadList(); await openEvent(id);
            }
          } }, 'Etkinliği iptal et (Stokları geri al)'))));
    }

    detailBox.replaceChildren(h('div', { class: 'card' },
      h('div', { class: 'between' },
        h('h3', {}, `${e.code} — ${e.name}`),
        h('div', { class: 'row' },
          badge(stTxt, stCls),
          can('stock.read') ? h('button', { class: 'small ghost', onclick: () => show('movements', { event_id: id }) }, 'Hareket defterinde aç →') : null)),
      h('p', { class: 'muted' }, `${e.event_date} · ${e.event_type_label} · ${e.guest_count} kişi · Firma: ${e.company_name || '—'} · Mekan: ${e.location || '—'} · Maliyet: ${fm(e.total_cost)} ₺`),
      e.cancel_reason ? h('p', {}, badge('İPTAL GEREKÇESİ', 'bad'), ' ' + e.cancel_reason) : null,
      ...opPanels,
      h('h3', { class: 'mt' }, 'Planlanan etkinlik kalemleri (ürün & reçete)'),
      table(['Tür', 'Kalem', '#Miktar', '#Tahmini / Gerçekleşen tutar', ''], e.items.map(it => tr([
        it.item_kind === 'recipe' ? badge('Reçete') : badge('Ürün', 'warn'),
        it.item_name, N(fq(it.qty) + ' ' + it.unit), N(fm(it.line_cost) + ' ₺'),
        (e.status === 'planned' && can('event.write')) ? h('button', { class: 'small ghost', onclick: async () => {
          if (await act(() => api('DELETE', `/api/events/${id}/items/${it.id}`), 'Kalem silindi')) { await loadList(); await openEvent(id); }
        } }, '✕') : '',
      ]))),
      e.status === 'planned' ? [
        h('h3', { class: 'mt' }, 'Toplam hammadde ihtiyacı ve depo yeterlilik analizi'),
        table(['Kod', 'Ürün', '#Gereken', '#Depo mevcut', '#Kritik seviye', 'Durum'], e.requirements.map(r => tr([
          r.code, r.name, N(fq(r.required) + ' ' + r.base_unit), N(fq(r.available) + ' ' + r.base_unit),
          N(fq(r.critical_stock) + ' ' + r.base_unit),
          Number(r.shortage) > 0 ? badge(`Eksik: ${fq(r.shortage)} ${r.base_unit}`, 'bad')
            : (r.will_be_critical ? badge('Sevk sonrası kritik', 'warn') : badge('Yeterli', 'ok')),
        ]))),
      ] : null,
      e.dispatched_summary.length ? [
        h('h3', { class: 'mt' }, 'Sevk, iade ve net tüketim özeti'),
        table(['Kod', 'Ürün', '#Sevk edilen', '#İade alınan', '#Net kullanılan', '#Net maliyet'], e.dispatched_summary.map(s => tr([
          s.code, s.name, N(fq(s.dispatched_qty) + ' ' + s.base_unit), N(fq(s.returned_qty) + ' ' + s.base_unit),
          N(fq(s.net_used_qty) + ' ' + s.base_unit), N(fm(s.net_cost) + ' ₺'),
        ]))),
      ] : null,
      h('h3', { class: 'mt' }, 'Etkinliğe ait stok hareketleri'),
      movTable(e.movements),
      e.invoices.length ? [
        h('h3', { class: 'mt' }, 'Etkinliğe bağlı faturalar'),
        table(['Tarih', 'Belge no', 'Tür', 'Firma', '#Toplam', 'Durum'], e.invoices.map(iv => tr([
          iv.invoice_date, iv.invoice_no, iv.doc_type, iv.company_name, N(fm(iv.grand_total) + ' ₺'), iv.status,
        ]))),
      ] : null
    ));
  }

  flt.q.oninput = () => loadList();
  flt.status.onchange = () => loadList();
  flt.type.onchange = () => loadList();
  flt.from.onchange = () => loadList();
  flt.to.onchange = () => loadList();

  buildEditor(null);
  root.append(statsBox, formHost, errBox, listBox, detailBox);
  await loadList();
  if (selectedId) await openEvent(selectedId);
}

// ================================= 4) FİRMA BAZLI AYLIK TÜKETİM RAPORU
async function vReports(root, params = {}) {
  const statsBox = h('div', { class: 'stats' });
  const filterCard = h('div', { class: 'card' });
  const tabBar = h('div', { class: 'tabs' });
  const pane = h('div');
  const detailBox = h('div');
  let activeTab = params.tab || 'monthly';
  let selectedKey = null;

  const [compsRes, catsRes] = await Promise.all([
    can('supplier.read') ? api('GET', '/api/companies') : Promise.resolve({ items: [] }),
    can('material.read') ? api('GET', '/api/categories') : Promise.resolve({ items: [] }),
  ]);

  const flt = {
    month: h('select'),
    year: h('select'),
    comp: h('select', {}, opts([
      ['', 'Tüm firmalar'],
      ...compsRes.items.map(c => [c.id, `${c.code || ''} · ${c.name}`]),
      ['unassigned', 'Firma Atanmamış (İç Tüketim)'],
    ], params.company_id || '')),
    cat: h('select', {}, opts([['', 'Tüm kategoriler'], ...catsRes.items.map(c => [c.id, c.name])])),
    itype: params.item_type || '',
    unassigned: h('input', { type: 'checkbox', checked: true }),
  };
  const csvLink = h('a', { class: 'btnlink', href: '/api/reports/monthly-consumption.csv' }, '📥 CSV (Excel) İndir');

  function buildQuery() {
    const qs = new URLSearchParams();
    if (flt.month.value) qs.set('month', flt.month.value);
    else if (flt.year.value) qs.set('year', flt.year.value);
    if (flt.comp.value) qs.set('company_id', flt.comp.value);
    if (flt.cat.value) qs.set('category_id', flt.cat.value);
    if (flt.itype) qs.set('item_type', flt.itype);
    if (!flt.unassigned.checked) qs.set('include_unassigned', '0');
    return qs;
  }

  let reportData = null;

  function renderReportTabs() {
    const defs = [
      ['monthly', 'Firma × Ay Tüketim Raporu'],
      ['companies', 'Firma Bazlı Genel Sıralama'],
      ['trends', 'Aylık Trend & En Çok Tüketilen Ürünler'],
    ];
    tabBar.replaceChildren(...defs.map(([id, lbl]) =>
      h('button', { class: activeTab === id ? 'active' : '', onclick: () => { activeTab = id; renderReportTabs(); drawTab(); } }, lbl)));
  }

  function openBucketDetail(row) {
    selectedKey = row.period + '|' + (row.company_id ?? '0');
    detailBox.replaceChildren(h('div', { class: 'card' },
      h('div', { class: 'between mb' },
        h('h3', {}, `${row.period} · ${row.company_name} (${row.company_code}) — Ürün Bazlı Tüketim Detayı`),
        h('button', { class: 'small ghost', onclick: () => { selectedKey = null; detailBox.replaceChildren(); drawTab(); } }, 'Kapat')),
      h('p', { class: 'muted' },
        `Etkinlik: ${row.event_count} · Misafir: ${row.guest_count} kişi · ` +
        `Gıda: ${fm(row.food_net_cost)} ₺ · Sarf & Ambalaj: ${fm(row.sarf_ambalaj_net_cost)} ₺ · ` +
        `İade mahsubu: ${fm(row.return_cost)} ₺ · Net tüketim: ${fm(row.net_cost)} ₺` +
        (row.cost_per_guest ? ` · Kişi başı ortalama: ${fm(row.cost_per_guest)} ₺` : '')),
      h('h4', {}, 'Tüketilen ürünler (net miktar ve maliyet)'),
      table(['Kod', 'Ürün', 'Tür', 'Kategori', '#Brüt çıkış', '#İade', '#Net tüketim', '#Net maliyet'], row.products.map(p => tr([
        h('span', { class: 'mono' }, p.code),
        p.name,
        typeBadge(p),
        p.category_name,
        N(`${fq(p.gross_out_qty)} ${p.base_unit}`),
        N(`${fq(p.returned_qty)} ${p.base_unit}`),
        N(h('b', {}, `${fq(p.net_qty)} ${p.base_unit}`)),
        N(`${fm(p.net_cost)} ₺`),
      ]))),
      row.categories.length ? [
        h('h4', { class: 'mt' }, 'Kategori bazlı maliyet dağılımı'),
        table(['Kategori', '#Ürün çeşidi', '#Net maliyet'], row.categories.map(c => tr([
          c.category_name, N(c.product_count), N(`${fm(c.net_cost)} ₺`),
        ]))),
      ] : null,
      row.events.length ? [
        h('h4', { class: 'mt' }, 'Bu aydaki tamamlanan etkinlikler'),
        table(['Kod', 'Tarih', 'Etkinlik adı', '#Kişi sayısı', '#Etkinlik maliyeti', ''], row.events.map(ev => tr([
          h('span', { class: 'mono' }, ev.code), ev.event_date, ev.name, N(ev.guest_count), N(`${fm(ev.total_cost)} ₺`),
          can('event.read') ? h('button', { class: 'small ghost', onclick: () => show('events', { event_id: ev.id }) }, 'Etkinliğe git →') : '',
        ]))),
      ] : null
    ));
  }

  function drawTab() {
    pane.replaceChildren();
    if (!reportData) return;
    if (activeTab === 'companies') {
      pane.append(h('div', { class: 'card' },
        h('h3', {}, 'Firma bazlı toplam tüketim sıralaması (seçili dönem)'),
        table(['Kod', 'Firma', '#Aktif ay', '#Etkinlik', '#Misafir', '#Gıda maliyeti', '#Sarf & Ambalaj', '#Net toplam', '#Kişi başı ₺', 'Pay %'],
          reportData.by_company.map(c => tr([
            h('span', { class: 'mono' }, c.company_code),
            h('b', {}, c.company_name),
            N(c.months_active),
            N(c.event_count),
            N(c.guest_count),
            N(`${fm(c.food_net_cost)} ₺`),
            N(`${fm(c.sarf_ambalaj_net_cost)} ₺`),
            N(h('b', {}, `${fm(c.net_cost)} ₺`)),
            N(c.cost_per_guest ? `${fm(c.cost_per_guest)} ₺` : '—'),
            [h('progress', { class: 'sharebar', max: '100', value: Number(c.share_pct) }), `${c.share_pct}%`],
          ], {
            class: 'clickable',
            onclick: () => {
              flt.comp.value = c.company_id === null ? 'unassigned' : String(c.company_id);
              activeTab = 'monthly'; renderReportTabs(); loadReport();
            },
          })), { empty: 'Seçili filtrelerde firma tüketim kaydı bulunamadı' })));
      return;
    }

    if (activeTab === 'trends') {
      pane.append(
        h('div', { class: 'card' },
          h('h3', {}, 'Aylık toplam tüketim trendi'),
          table(['Ay', '#Aktif firma', '#Etkinlik', '#Misafir', '#Gıda tüketimi', '#Sarf & Ambalaj', '#Toplam net maliyet'],
            reportData.by_month.map(m => tr([
              h('b', {}, m.period), N(m.company_count), N(m.event_count), N(m.guest_count),
              N(`${fm(m.food_net_cost)} ₺`), N(`${fm(m.sarf_ambalaj_net_cost)} ₺`), N(h('b', {}, `${fm(m.net_cost)} ₺`)),
            ], {
              class: 'clickable',
              onclick: () => { flt.month.value = m.period; activeTab = 'monthly'; renderReportTabs(); loadReport(); },
            })), { empty: 'Aylık tüketim verisi yok' })),
        h('div', { class: 'card' },
          h('h3', {}, 'Seçili dönemde en çok tüketilen ürünler'),
          table(['Kod', 'Ürün', 'Tür', 'Kategori', '#Tüketen firma', '#Net tüketim miktarı', '#Net maliyet'],
            reportData.top_products.map(p => tr([
              h('span', { class: 'mono' }, p.code), p.name, typeBadge(p), p.category_name,
              N(p.company_count), N(`${fq(p.net_qty)} ${p.base_unit}`), N(h('b', {}, `${fm(p.net_cost)} ₺`)),
            ])), { empty: 'Ürün tüketim kaydı yok' }))
      );
      return;
    }

    pane.append(h('div', { class: 'card' },
      h('h3', {}, 'Firma × Ay net tüketim tablosu (ürün kırılımı için satıra tıklayın)'),
      table(['Ay', 'Firma', '#Etkinlik', '#Misafir', '#Ürün çeşidi', '#Gıda ₺', '#Sarf/Amb. ₺', '#İade ₺', '#Net tüketim ₺', '#Kişi başı ₺', 'Pay %'],
        reportData.rows.map(r => {
          const rkey = r.period + '|' + (r.company_id ?? '0');
          return tr([
            badge(r.period),
            [h('b', {}, r.company_name), ' ', h('span', { class: 'mono muted' }, r.company_code)],
            N(r.event_count),
            N(r.guest_count),
            N(r.product_variety),
            N(`${fm(r.food_net_cost)} ₺`),
            N(`${fm(r.sarf_ambalaj_net_cost)} ₺`),
            N(`${fm(r.return_cost)} ₺`),
            N(h('b', {}, `${fm(r.net_cost)} ₺`)),
            N(r.cost_per_guest ? `${fm(r.cost_per_guest)} ₺` : '—'),
            [h('progress', { class: 'sharebar', max: '100', value: Number(r.share_pct) }), `${r.share_pct}%`],
          ], {
            class: 'clickable' + (selectedKey === rkey ? ' selected' : ''),
            onclick: () => { openBucketDetail(r); drawTab(); },
          });
        }), { empty: 'Seçili kriterlere uygun tüketim kaydı bulunamadı' })));
  }

  async function loadReport() {
    const qs = buildQuery();
    const qsStr = qs.toString();
    csvLink.href = '/api/reports/monthly-consumption.csv' + (qsStr ? '?' + qsStr : '');
    reportData = await api('GET', '/api/reports/monthly-consumption' + (qsStr ? '?' + qsStr : ''));

    const months = reportData.available_months || [];
    const years = [...new Set(months.map(m => m.slice(0, 4)))];
    const curMonth = flt.month.value;
    const curYear = flt.year.value;
    flt.month.replaceChildren(...opts([['', 'Tüm aylar'], ...months.map(m => [m, m])], curMonth));
    flt.year.replaceChildren(...opts([['', 'Tüm yıllar'], ...years.map(y => [y, y])], curYear));

    const s = reportData.summary || {};
    statsBox.replaceChildren(
      h('div', { class: 'stat' }, h('b', {}, `${fm(s.total_net_cost)} ₺`), h('span', {}, `Toplam net tüketim (${s.month_count || 0} ay)`)),
      h('div', { class: 'stat' }, h('b', {}, `${fm(s.food_net_cost)} ₺`), h('span', {}, 'Gıda / Hammadde net tüketim')),
      h('div', { class: 'stat' }, h('b', {}, `${fm(s.sarf_ambalaj_net_cost)} ₺`), h('span', {}, `Sarf & Ambalaj (%${s.sarf_ambalaj_share_pct || '0.00'})`)),
      h('div', { class: 'stat' }, h('b', {}, `${s.active_company_count || 0} firma`), h('span', {}, `${s.total_events || 0} etkinlik · ${s.total_guests || 0} misafir`)),
      h('div', { class: 'stat' }, h('b', {}, s.avg_cost_per_guest ? `${fm(s.avg_cost_per_guest)} ₺` : '—'), h('span', {}, 'Kişi başı ortalama maliyet')),
    );

    filterCard.replaceChildren(
      h('div', { class: 'between mb' },
        h('h3', {}, 'Rapor filtreleri'),
        h('div', { class: 'row' },
          h('button', { class: 'small ghost', onclick: () => {
            flt.month.value = flt.year.value = flt.comp.value = flt.cat.value = '';
            flt.itype = ''; flt.unassigned.checked = true; selectedKey = null; detailBox.replaceChildren();
            loadReport();
          } }, 'Filtreleri sıfırla'),
          csvLink)),
      typePills(flt.itype, val => { flt.itype = val; selectedKey = null; detailBox.replaceChildren(); loadReport(); }),
      h('div', { class: 'grid' },
        fld('Ay (YYYY-AA)', flt.month),
        fld('Yıl', flt.year),
        fld('Firma', flt.comp),
        fld('Kategori', flt.cat),
        h('label', { class: 'inline' }, flt.unassigned, 'Firma atanmamış iç tüketimi dahil et'))
    );

    drawTab();
    if (selectedKey) {
      const match = reportData.rows.find(r => (r.period + '|' + (r.company_id ?? '0')) === selectedKey);
      if (match) openBucketDetail(match); else detailBox.replaceChildren();
    }
  }

  flt.month.onchange = () => { if (flt.month.value) flt.year.value = ''; selectedKey = null; detailBox.replaceChildren(); loadReport(); };
  flt.year.onchange = () => { if (flt.year.value) flt.month.value = ''; selectedKey = null; detailBox.replaceChildren(); loadReport(); };
  flt.comp.onchange = () => { selectedKey = null; detailBox.replaceChildren(); loadReport(); };
  flt.cat.onchange = () => { selectedKey = null; detailBox.replaceChildren(); loadReport(); };
  flt.unassigned.onchange = () => { selectedKey = null; detailBox.replaceChildren(); loadReport(); };

  root.append(statsBox, filterCard, tabBar, pane, detailBox);
  renderReportTabs();
  await loadReport();
}

// ------------------------------------------------------------ firmalar
const CTYPE_LABEL = { supplier: 'Tedarikçi', customer: 'Müşteri (Etkinlik/Satış)', both: 'Tedarikçi + Müşteri' };
async function vCompanies(root) {
  const box = h('div', { class: 'card' });
  const typeFilter = h('select', { onchange: () => load() }, opts([['', 'Tüm firmalar'], ['supplier', 'Tedarikçiler'], ['customer', 'Müşteriler'], ['both', 'Her ikisi']]));
  const q = h('input', { placeholder: 'Ara: firma adı, kod, vergi no', oninput: () => load() });

  async function load() {
    const qs = new URLSearchParams();
    if (typeFilter.value) qs.set('type', typeFilter.value);
    if (q.value) qs.set('q', q.value);
    const d = await api('GET', '/api/companies?' + qs.toString());
    box.replaceChildren(
      h('div', { class: 'row mb' }, typeFilter, q),
      table(['Kod', 'Firma adı', 'Tür', 'Vergi no / Daire', 'Yetkili / İletişim', 'Durum', ''], d.items.map(s => tr([
        h('span', { class: 'mono' }, s.code || '—'),
        s.name,
        badge(CTYPE_LABEL[s.company_type] || s.company_type, s.company_type === 'customer' ? 'warn' : 'ok'),
        [s.tax_no || '—', s.tax_office ? ` (${s.tax_office})` : ''],
        [s.contact_name ? s.contact_name + ' · ' : '', s.phone || s.email || '—'],
        s.active ? badge('Aktif', 'ok') : badge('Pasif', 'bad'),
        h('div', { class: 'row' },
          can('report.read') ? h('button', { class: 'small ghost', onclick: () => show('reports', { company_id: s.id }) }, '📊 Aylık tüketim') : null,
          can('supplier.write') ? h('button', { class: 'small ghost', onclick: async () => {
            if (await act(() => api('PUT', `/api/companies/${s.id}`, { active: !s.active }), 'Firma güncellendi')) load();
          } }, s.active ? 'Pasifleştir' : 'Aktifleştir') : null),
      ])))
    );
  }
  if (can('supplier.write')) {
    const f = {
      name: h('input'),
      type: h('select', {}, opts([['supplier', 'Tedarikçi'], ['customer', 'Müşteri (Etkinlik/Satış)'], ['both', 'Her ikisi']])),
      tax: h('input', { maxlength: 11 }), office: h('input'),
      contact: h('input'), phone: h('input'), email: h('input'), address: h('input'),
    };
    root.append(h('div', { class: 'card' }, h('h3', {}, 'Yeni firma kartı'), h('div', { class: 'grid' },
      fld('Firma adı', f.name), fld('Firma türü', f.type), fld('Vergi no', f.tax), fld('Vergi dairesi', f.office),
      fld('Yetkili kişi', f.contact), fld('Telefon', f.phone), fld('E-posta', f.email), fld('Adres', f.address),
      h('button', { onclick: async () => {
        const body = {
          name: f.name.value, company_type: f.type.value, tax_no: f.tax.value, tax_office: f.office.value,
          contact_name: f.contact.value, phone: f.phone.value, email: f.email.value, address: f.address.value,
        };
        if (await act(() => api('POST', '/api/companies', body), 'Firma kaydedildi')) {
          Object.entries(f).forEach(([k, el]) => { if (k !== 'type') el.value = ''; });
          load();
        }
      } }, 'Kaydet'))));
  }
  root.append(box); await load();
}

// ---------------------------------------------------------------- faturalar
const DOC_LABEL = {
  invoice: 'Alış faturası (+Stok)',
  goods_receipt: 'Mal kabul irsaliyesi (+Stok)',
  sale: 'Satış / Etkinlik faturası (−Stok)',
  purchase_return: 'Alış iade faturası (−Stok)',
};
async function vInvoices(root, params = {}) {
  const statsBox = h('div', { class: 'stats' });
  const tabBar = h('div', { class: 'tabs' });
  const formPane = h('div');
  const list = h('div', { class: 'card' }), detail = h('div'), errBox = h('div');
  let activeTab = params.tab || 'manual';
  const flt = {
    q: h('input', { placeholder: 'Ara: belge no, firma, not' }),
    doc: h('select', {}, opts([['', 'Tüm belge türleri'], ...Object.entries(DOC_LABEL)])),
    itype: h('select', {}, opts([['', 'Tüm içerikler'], ['sarf_ambalaj', 'Sarf & Ambalaj içerenler'], ['food', 'Gıda içerenler']])),
  };

  async function load() {
    const qs = new URLSearchParams();
    if (flt.q.value) qs.set('q', flt.q.value);
    if (flt.doc.value) qs.set('doc_type', flt.doc.value);
    if (flt.itype.value) qs.set('item_type', flt.itype.value);
    const d = await api('GET', '/api/invoices?' + qs.toString());
    const s = d.summary || {};
    statsBox.replaceChildren(
      h('div', { class: 'stat' }, h('b', {}, s.purchase_invoice_count ?? 0), h('span', {}, 'İşlenen alış / mal kabul')),
      h('div', { class: 'stat' }, h('b', {}, fm(s.purchase_grand_total) + ' ₺'), h('span', {}, 'Toplam alış tutarı')),
      h('div', { class: 'stat' }, h('b', {}, s.sarf_ambalaj_entry_lines ?? 0), h('span', {}, 'Sarf & Ambalaj giriş satırı')),
      h('div', { class: 'stat' }, h('b', {}, fm(s.sarf_ambalaj_entry_net) + ' ₺'), h('span', {}, 'Sarf & Ambalaj net giriş')),
    );
    list.replaceChildren(
      h('h3', {}, 'Faturalar ve irsaliyeler'),
      typePills(flt.itype.value, val => { flt.itype.value = val; load(); }, [
        ['', 'Tüm faturalar'],
        ['sarf_ambalaj', '📦 Sarf & Ambalaj faturaları'],
        ['packaging', 'Ambalaj faturaları'],
        ['consumable', 'Sarf faturaları'],
        ['food', 'Gıda faturaları'],
      ]),
      h('div', { class: 'row mb' }, flt.q, flt.doc, flt.itype),
      table(['Tarih', 'Belge no', 'Tür', 'Firma', 'Sarf/Amb.', 'Etkinlik', '#Genel toplam', 'Durum'], d.items.map(i =>
        tr([
          i.invoice_date, h('b', {}, i.invoice_no), DOC_LABEL[i.doc_type] || i.doc_type, i.company_name,
          i.sarf_ambalaj_line_count ? badge(`${i.sarf_ambalaj_line_count} kalem`, 'warn') : '—',
          i.event_code ? badge(i.event_code, 'warn') : '—',
          N(fm(i.grand_total) + ' ₺'),
          i.status === 'posted' ? badge('İşlendi', 'ok') : badge('İptal', 'bad'),
        ], { class: 'clickable', onclick: () => open(i.id) }))));
  }
  async function open(id) {
    const i = await api('GET', '/api/invoices/' + id);
    detail.replaceChildren(h('div', { class: 'card' },
      h('h3', {}, `${i.invoice_no} — ${i.company_name}`),
      h('p', { class: 'muted' }, `${DOC_LABEL[i.doc_type] || i.doc_type} · Tarih: ${i.invoice_date}${i.due_date ? ' · Vade: ' + i.due_date : ''}${i.event_code ? ' · Etkinlik: ' + i.event_code + ' (' + i.event_name + ')' : ''} · Ara toplam ${fm(i.net_total)} · KDV ${fm(i.vat_total)} · Genel ${fm(i.grand_total)} ₺ · giren: ${i.created_by}`),
      table(['Ürün', 'Tür', '#Miktar', '#Birim fiyat', '#KDV %', '#Taban miktar', '#Birim maliyet', '#Güncel stok'], i.lines.map(l => tr([
        `${l.material_code} · ${l.material_name}`, typeBadge(l),
        N(fq(l.qty) + ' ' + l.unit), N(fm(l.unit_price)), N(l.vat_rate),
        N(fq(l.base_qty) + ' ' + l.base_unit), N(fq(l.base_unit_cost)),
        N(`${fq(l.current_stock || 0)} ${l.base_unit}`),
      ]))),
      h('h3', { class: 'mt' }, 'Faturanın oluşturduğu stok hareketleri'),
      movTable(i.movements || []),
      i.status === 'cancelled' ? h('p', {}, badge('İPTAL', 'bad'), ' ' + (i.cancel_reason || '')) : (can('invoice.cancel') ?
        h('button', { class: 'danger small mt', onclick: async () => {
          const r = prompt('İptal gerekçesi:'); if (!r) return;
          if (await act(() => api('POST', `/api/invoices/${id}/cancel`, { reason: r }), 'Fatura iptal edildi, stok hareketleri terslendi')) { load(); open(id); }
        } }, 'Faturayı iptal et') : null)));
  }

  flt.q.oninput = () => load();
  flt.doc.onchange = () => load();
  flt.itype.onchange = () => load();

  root.append(statsBox);

  if (can('invoice.create')) {
    const [compsRes, mats, evsRes] = await Promise.all([
      api('GET', '/api/companies?active=1'),
      api('GET', '/api/products'),
      can('event.read') ? api('GET', '/api/events') : Promise.resolve({ items: [] }),
    ]);
    const allComps = compsRes.items.filter(c => c.active);
    const byId = Object.fromEntries(mats.items.map(m => [m.id, m]));

    function renderInvTabs() {
      const defs = [
        ['manual', 'Fatura / İrsaliye Girişi'],
        ['import', '📥 e-Fatura / JSON Entegrasyonu'],
      ];
      tabBar.replaceChildren(...defs.map(([id, lbl]) =>
        h('button', { class: activeTab === id ? 'active' : '', onclick: () => { activeTab = id; renderInvTabs(); renderFormPane(); } }, lbl)));
    }

    function renderFormPane() {
      formPane.replaceChildren();
      if (activeTab === 'import') {
        const autoComp = h('input', { type: 'checkbox' });
        const payloadArea = h('textarea', {
          class: 'codebox',
          placeholder: 'GİB UBL-TR e-Fatura XML (<Invoice>...</Invoice>) veya JSON fatura verisini buraya yapıştırın ya da dosya yükleyin...',
        });
        const fileInp = h('input', {
          type: 'file', accept: '.xml,.json,application/xml,text/xml,application/json',
          onchange: () => {
            const f0 = fileInp.files && fileInp.files[0];
            if (!f0) return;
            const reader = new FileReader();
            reader.onload = () => { payloadArea.value = String(reader.result || ''); toast(`${f0.name} yüklendi`, 'ok'); };
            reader.readAsText(f0, 'utf-8');
          },
        });
        const impResult = h('div');
        const fillXmlSample = () => {
          const sampleSup = allComps.find(c => c.company_type !== 'customer');
          const sarfProds = mats.items.filter(m => m.is_sarf_ambalaj);
          const p1 = sarfProds[0] || mats.items[0];
          const p2 = sarfProds[1] || mats.items[1] || p1;
          const vkn = (sampleSup && sampleSup.tax_no) || '3332221110';
          const sname = (sampleSup && sampleSup.name) || 'Özkan Ambalaj & Sarf San.';
          const invNo = 'GIB2026' + String(Math.floor(100000000 + Math.random() * 899999999));
          const u1 = (p1 && p1.units && p1.units[0]) ? p1.units[0].unit : (p1 ? p1.base_unit : 'adet');
          const u2 = (p2 && p2.units && p2.units[0]) ? p2.units[0].unit : (p2 ? p2.base_unit : 'adet');
          payloadArea.value = [
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"',
            '         xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2"',
            '         xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2">',
            `  <cbc:ID>${invNo}</cbc:ID>`,
            `  <cbc:IssueDate>${today()}</cbc:IssueDate>`,
            '  <cbc:Note>UBL-TR e-Fatura sarf ve ambalaj stok girisi</cbc:Note>',
            '  <cac:AccountingSupplierParty><cac:Party>',
            `    <cac:PartyIdentification><cbc:ID schemeID="VKN">${vkn}</cbc:ID></cac:PartyIdentification>`,
            `    <cac:PartyName><cbc:Name>${sname}</cbc:Name></cac:PartyName>`,
            '  </cac:Party></cac:AccountingSupplierParty>',
            p1 ? [
              '  <cac:InvoiceLine>',
              '    <cbc:ID>1</cbc:ID>',
              `    <cbc:InvoicedQuantity unitCode="${u1}">${2}</cbc:InvoicedQuantity>`,
              '    <cac:TaxTotal><cac:TaxSubtotal><cbc:Percent>20</cbc:Percent></cac:TaxSubtotal></cac:TaxTotal>',
              `    <cac:Item><cac:SellersItemIdentification><cbc:ID>${p1.code}</cbc:ID></cac:SellersItemIdentification></cac:Item>`,
              '    <cac:Price><cbc:PriceAmount currencyID="TRY">620</cbc:PriceAmount></cac:Price>',
              '  </cac:InvoiceLine>',
            ].join('\n') : '',
            (p2 && p2 !== p1) ? [
              '  <cac:InvoiceLine>',
              '    <cbc:ID>2</cbc:ID>',
              `    <cbc:InvoicedQuantity unitCode="${u2}">${2}</cbc:InvoicedQuantity>`,
              '    <cac:TaxTotal><cac:TaxSubtotal><cbc:Percent>20</cbc:Percent></cac:TaxSubtotal></cac:TaxTotal>',
              p2.barcode
                ? `    <cac:Item><cac:StandardItemIdentification><cbc:ID>${p2.barcode}</cbc:ID></cac:StandardItemIdentification></cac:Item>`
                : `    <cac:Item><cac:SellersItemIdentification><cbc:ID>${p2.code}</cbc:ID></cac:SellersItemIdentification></cac:Item>`,
              '    <cac:Price><cbc:PriceAmount currencyID="TRY">480</cbc:PriceAmount></cac:Price>',
              '  </cac:InvoiceLine>',
            ].join('\n') : '',
            '</Invoice>',
          ].filter(Boolean).join('\n');
        };
        const fillJsonSample = () => {
          const sampleSup = allComps.find(c => c.company_type !== 'customer');
          const sarfProds = mats.items.filter(m => m.is_sarf_ambalaj);
          const targetProds = sarfProds.length ? sarfProds : mats.items.slice(0, 2);
          const sample = {
            doc_type: 'invoice',
            invoice_no: 'EFAT-' + Math.floor(1000 + Math.random() * 9000),
            invoice_date: today(),
            ...(sampleSup && sampleSup.tax_no ? { company_tax_no: sampleSup.tax_no } : { company_name: sampleSup ? sampleSup.name : 'Yeni Ambalaj Tedarik A.Ş.' }),
            note: 'e-Fatura JSON entegrasyonu ile sarf/ambalaj stok girişi',
            lines: targetProds.slice(0, 2).map(p => ({
              ...(p.barcode ? { barcode: p.barcode } : { product_code: p.code }),
              qty: 2,
              unit: p.units && p.units.length ? p.units[0].unit : p.base_unit,
              unit_price: 550,
              vat_rate: 20,
            })),
          };
          payloadArea.value = JSON.stringify(sample, null, 2);
        };
        formPane.append(h('div', { class: 'card' },
          h('div', { class: 'between mb' },
            h('h3', {}, '📥 e-Fatura (UBL-TR XML / JSON) Entegrasyonu'),
            h('div', { class: 'row' },
              h('button', { class: 'small ghost', onclick: fillXmlSample }, 'Örnek UBL-TR XML e-Faturası'),
              h('button', { class: 'small ghost', onclick: fillJsonSample }, 'Örnek JSON e-Faturası'))),
          h('p', { class: 'muted' }, 'GİB UBL-TR e-Fatura (.xml) veya ERP (.json) dosyasını seçin ya da yapıştırın. Tedarikçi VKN/ad, ürün EAN-13 barkodu ve ürün kodu otomatik eşleştirilip sarf/ambalaj ve gıda stoklarına işlenir.'),
          h('div', { class: 'mb' }, fld('e-Fatura dosyası yükle (.xml veya .json)', fileInp)),
          payloadArea,
          h('div', { class: 'row mt' },
            can('supplier.write') ? h('label', { class: 'inline' }, autoComp, 'Kayıtsız tedarikçi firmayı VKN/ad ile otomatik oluştur') : null,
            h('button', { onclick: async () => {
              errBox.replaceChildren(); impResult.replaceChildren();
              const raw = payloadArea.value.trim();
              if (!raw) return toast('Lütfen e-Fatura XML veya JSON verisi girin', 'err');
              let payload;
              if (raw.startsWith('<')) {
                payload = { xml: raw };
              } else {
                let parsed;
                try { parsed = JSON.parse(raw); } catch { return toast('Geçersiz XML veya JSON formatı', 'err'); }
                payload = Array.isArray(parsed) ? { invoices: parsed } : { ...parsed };
              }
              if (can('supplier.write') && autoComp.checked) payload.auto_create_company = true;
              try {
                const res = await api('POST', '/api/invoices/import', payload);
                toast(`${res.imported_count} e-Fatura stoğa işlendi`, 'ok');
                const resolved = (res.summary && res.summary.resolved_critical) || [];
                impResult.append(h('div', { class: 'result ok' },
                  h('b', {}, `✔ ${res.imported_count} e-Fatura başarıyla entegre edildi. `),
                  `Sarf/Ambalaj satırı: ${res.summary.sarf_ambalaj_lines} (${fm(res.summary.sarf_ambalaj_net_total)} ₺). `,
                  resolved.length ? `Kritik stoktan çıkan ürünler: ${resolved.map(x => `${x.code} (${fq(x.new_stock)} ${x.base_unit})`).join(', ')}` : ''));
                await load();
                if (res.invoices && res.invoices[0]) await open(res.invoices[0].id);
              } catch (err) {
                toast(err.message, 'err');
                if (err.data && err.data.shortages) errBox.append(shortageCard(err.data.shortages));
              }
            } }, 'e-Faturayı doğrula ve stoğa aktar')),
          impResult));
        return;
      }

      const lines = [];
      const f = {
        type: h('select', {}, opts(Object.entries(DOC_LABEL))),
        no: h('input'), date: h('input', { type: 'date', value: today() }),
        due: h('input', { type: 'date' }),
        comp: h('select'),
        ev: h('select', {}, opts([['', '— etkinlik bağlantısı (opsiyonel) —'], ...evsRes.items.filter(e => e.status !== 'cancelled').map(e => [e.id, `${e.code} · ${e.name}`])])),
        note: h('input'),
      };
      function refreshCompanyList() {
        const wantCustomer = f.type.value === 'sale';
        const filtered = allComps.filter(c => wantCustomer ? (c.company_type === 'customer' || c.company_type === 'both')
                                                           : (c.company_type === 'supplier' || c.company_type === 'both'));
        f.comp.replaceChildren(...opts(filtered.map(c => [c.id, `${c.name} (${CTYPE_LABEL[c.company_type]})`])));
      }
      f.type.addEventListener('change', refreshCompanyList);
      refreshCompanyList();

      const bc = h('input', { class: 'mono', placeholder: 'Barkodu okutun veya yazıp Enter', maxlength: 13, onkeydown: async ev => {
        if (ev.key !== 'Enter') return; ev.preventDefault();
        const r = await act(() => api('POST', '/api/barcode/scan', { barcode: bc.value })); bc.value = '';
        if (!r) return;
        if (!r.valid || !r.material) return toast(r.message, 'err');
        addLine(r.material); toast(r.material.name + ' eklendi', 'ok');
      } });
      const pick = h('select', {}, opts([['', '— ürün seç (Gıda / Sarf / Ambalaj) —'], ...mats.items.map(m => [m.id, `${m.code} · ${m.name} [${m.item_type_label}]`])]));
      pick.addEventListener('change', () => { if (pick.value) { addLine(byId[pick.value]); pick.value = ''; } });
      const lbox = h('div'), totals = h('b');
      function addLine(m) {
        const ex = lines.find(l => l.m.id === m.id);
        if (ex) ex.qty = String(Number(ex.qty) + 1); else lines.push({ m, qty: '1', unit: m.base_unit, price: '0', vat: m.is_sarf_ambalaj ? '20' : '1' });
        draw();
      }
      function recalc() {
        let net = 0, vat = 0;
        lines.forEach(l => { const n = Number(l.qty) * Number(l.price); net += n; vat += n * Number(l.vat) / 100; });
        totals.textContent = `Ara toplam ${fm(net)} · KDV ${fm(vat)} · Genel ${fm(net + vat)} ₺`;
      }
      function draw() {
        recalc();
        lbox.replaceChildren(table(['Ürün', 'Tür', 'Miktar', 'Birim', 'Birim fiyat', 'KDV %', ''], lines.map((l, ix) => {
          const bind = (k) => h('input', { type: 'number', step: 'any', value: l[k], size: 7, oninput: e => { l[k] = e.target.value; recalc(); } });
          const us = productUnitsList(l.m);
          return tr([l.m.name, typeBadge(l.m), bind('qty'), h('select', { onchange: e => { l.unit = e.target.value; } }, opts(us.map(u => [u, u]), l.unit)), bind('price'), bind('vat'),
            h('button', { class: 'small ghost', onclick: () => { lines.splice(ix, 1); draw(); } }, '✕')]);
        })));
      }
      formPane.append(h('div', { class: 'card' }, h('h3', {}, 'Yeni fatura / irsaliye ile stok girişi'),
        h('div', { class: 'grid' },
          fld('Belge türü', f.type), fld('Fatura / Belge no', f.no), fld('Tarih', f.date), fld('Vade tarihi', f.due),
          fld('Firma', f.comp), fld('İlişkili etkinlik', f.ev), fld('Not', f.note)),
        h('div', { class: 'grid mt' }, fld('📟 Barkod okuyucu / simülasyon', bc), fld('veya listeden ürün ekle', pick)),
        lbox,
        h('div', { class: 'row mt' }, totals, h('button', { onclick: async () => {
          errBox.replaceChildren();
          const body = {
            doc_type: f.type.value, invoice_no: f.no.value, invoice_date: f.date.value,
            due_date: f.due.value || null, company_id: f.comp.value, event_id: f.ev.value || null, note: f.note.value,
            lines: lines.map(l => ({ material_id: l.m.id, qty: l.qty, unit: l.unit, unit_price: l.price, vat_rate: l.vat })),
          };
          try {
            const r = await api('POST', '/api/invoices', body);
            toast('Belge işlendi, stok hareketleri oluşturuldu', 'ok');
            lines.length = 0; f.no.value = ''; draw(); load(); open(r.id);
          } catch (err) {
            toast(err.message, 'err');
            if (err.data && err.data.shortages) errBox.append(shortageCard(err.data.shortages));
          }
        } }, 'Kaydet ve stoğa işle'))));
      draw();
    }

    root.append(tabBar, formPane);
    renderInvTabs();
    renderFormPane();
  }
  root.append(errBox, list, detail);
  await load();
  if (params.invoice_id) await open(params.invoice_id);
}

// ----------------------------------------------------------------- reçeteler
async function vRecipes(root) {
  const list = h('div', { class: 'card' }), detail = h('div');
  async function load() {
    const d = await api('GET', '/api/recipes');
    list.replaceChildren(h('h3', {}, 'Reçeteler'), table(['Reçete', '#Porsiyon', '#Toplam maliyet', '#Porsiyon maliyeti', '#Satış', '#Maliyet %'], d.items.map(r =>
      tr([r.name, N(r.yield_portions), N(fm(r.total_cost)), N(fm(r.cost_per_portion)), N(fm(r.sale_price)), N(r.food_cost_pct ? r.food_cost_pct + '%' : '—')], { class: 'clickable', onclick: () => open(r.id) }))));
  }
  async function open(id) {
    const r = await api('GET', '/api/recipes/' + id);
    detail.replaceChildren(h('div', { class: 'card' }, h('h3', {}, `${r.name} — ${r.yield_portions} porsiyon`),
      table(['Ürün', '#Miktar', '#Fire %', '#Brüt (taban)', '#Birim maliyet', '#Tutar'], r.lines.map(l => tr([l.name, N(fq(l.qty) + ' ' + l.unit), N(l.waste_pct),
        N(fq(l.gross_base_qty) + ' ' + l.base_unit), N(fm(l.unit_cost)), N(fm(l.cost))]))),
      h('p', {}, h('b', {}, `Toplam ${fm(r.total_cost)} ₺ · Porsiyon maliyeti ${fm(r.cost_per_portion)} ₺`))));
  }
  if (can('recipe.write')) {
    const mats = (await api('GET', '/api/products')).items;
    const items = [];
    const f = { name: h('input'), yield: h('input', { type: 'number', value: 10, min: 1 }), price: h('input', { type: 'number', value: 0, step: 'any' }) };
    const pick = h('select', {}, opts([['', '— ürün ekle —'], ...mats.map(m => [m.id, m.name])]));
    pick.addEventListener('change', () => { if (pick.value) { const m = mats.find(x => x.id == pick.value); if (!items.some(i => i.m.id === m.id)) items.push({ m, qty: '1', unit: m.base_unit, waste: '0' }); pick.value = ''; draw(); } });
    const box = h('div');
    function draw() {
      box.replaceChildren(table(['Ürün', 'Miktar', 'Birim', 'Fire %', ''], items.map((it, ix) => tr([it.m.name,
        h('input', { type: 'number', step: 'any', value: it.qty, size: 7, oninput: e => { it.qty = e.target.value; } }),
        h('select', { onchange: e => { it.unit = e.target.value; } }, opts(productUnitsList(it.m).map(u => [u, u]), it.unit)),
        h('input', { type: 'number', step: 'any', value: it.waste, size: 5, oninput: e => { it.waste = e.target.value; } }),
        h('button', { class: 'small ghost', onclick: () => { items.splice(ix, 1); draw(); } }, '✕')]))));
    }
    root.append(h('div', { class: 'card' }, h('h3', {}, 'Yeni reçete'), h('div', { class: 'grid' }, fld('Ad', f.name), fld('Porsiyon (verim)', f.yield), fld('Satış fiyatı ₺', f.price), fld('Ürün', pick)), box,
      h('button', { class: 'mt', onclick: async () => { const x = await act(() => api('POST', '/api/recipes', { name: f.name.value, yield_portions: f.yield.value, sale_price: f.price.value,
        items: items.map(i => ({ material_id: i.m.id, qty: i.qty, unit: i.unit, waste_pct: i.waste })) }), 'Reçete kaydedildi'); if (x) { items.length = 0; draw(); f.name.value = ''; load(); open(x.id); } } }, 'Reçeteyi kaydet')));
    draw();
  }
  root.append(list, detail); await load();
}

// -------------------------------------------------------------------- üretim
async function vProduction(root) {
  const list = h('div', { class: 'card' }), res = h('div');
  async function load() {
    const d = await api('GET', '/api/production');
    list.replaceChildren(h('h3', {}, 'Üretim kayıtları'), table(['#', 'Tarih', 'Reçete', 'Etkinlik', '#Porsiyon', '#Toplam maliyet', '#Porsiyon maliyeti', 'Yapan'],
      d.items.map(o => tr([o.id, o.production_date, o.recipe_name, o.event_code ? badge(o.event_code, 'warn') : '—', N(o.portions), N(fm(o.total_cost)), N(fm(o.unit_cost)), o.created_by]))));
  }
  if (can('production.run')) {
    const [recRes, evRes] = await Promise.all([
      api('GET', '/api/recipes'),
      can('event.read') ? api('GET', '/api/events') : Promise.resolve({ items: [] }),
    ]);
    const rec = recRes.items.filter(r => r.active);
    const evs = evRes.items.filter(e => e.status !== 'cancelled');
    const f = {
      r: h('select', {}, opts(rec.map(r => [r.id, `${r.name} (${r.yield_portions} porsiyon)`]))),
      ev: h('select', {}, opts([['', '— etkinlik seçin (opsiyonel) —'], ...evs.map(e => [e.id, `${e.code} · ${e.name}`])])),
      p: h('input', { type: 'number', value: 50, min: 1 }),
      d: h('input', { type: 'date', value: today() }),
      n: h('input'),
    };
    root.append(h('div', { class: 'card' }, h('h3', {}, 'Üretim yap — stoktan düş'), h('div', { class: 'grid' },
      fld('Reçete', f.r), fld('İlişkili etkinlik', f.ev), fld('Porsiyon', f.p), fld('Tarih', f.d), fld('Not', f.n),
      h('button', { onclick: async () => {
        res.replaceChildren();
        try {
          const o = await api('POST', '/api/production', {
            recipe_id: f.r.value, event_id: f.ev.value || null,
            portions: f.p.value, production_date: f.d.value, note: f.n.value,
          });
          toast('Üretim tamamlandı, stok düşüldü', 'ok');
          res.append(h('div', { class: 'card' }, h('h3', {}, `Üretim #${o.id}: ${o.portions} porsiyon — maliyet ${fm(o.total_cost)} ₺ (porsiyon ${fm(o.unit_cost)} ₺)`),
            table(['Ürün', '#Düşülen'], o.movements.map(m => tr([m.material_name, N(fq(m.qty_delta) + ' ' + m.base_unit)])))));
          load();
        } catch (e) {
          toast(e.message, 'err');
          if (e.data && e.data.shortages) res.append(shortageCard(e.data.shortages));
        }
      } }, 'Üret'))));
  }
  root.append(res, list); await load();
}

// ---------------------------------------------------------------------- barkod
async function scanAndShow(code, out) {
  const r = await api('POST', '/api/barcode/scan', { barcode: code });
  out.replaceChildren(h('div', { class: 'result ' + (r.valid && r.material ? 'ok' : 'bad') },
    h('b', {}, r.valid ? '✔ Geçerli EAN-13' : '✘ Geçersiz'), ' ', h('span', { class: 'mono' }, r.barcode), h('div', {}, r.message),
    r.material ? h('div', {}, `${r.material.name} (${r.material.code}) — stok: ${fq(r.material.stock_qty)} ${r.material.base_unit} (kritik: ${fq(r.material.critical_stock)} ${r.material.base_unit})`) : null));
  return r;
}
async function vBarcode(root) {
  const out = h('div');
  const mats = can('material.read') ? (await api('GET', '/api/products')).items.filter(m => m.barcode) : [];
  const inp = h('input', { class: 'mono', maxlength: 14, placeholder: '13 haneli barkod', onkeydown: ev => { if (ev.key === 'Enter') go(); } });
  const go = () => act(() => scanAndShow(inp.value, out));
  const pick = h('select', {}, opts([['', '— kayıtlı ürün barkodu —'], ...mats.map(m => [m.barcode, `${m.name} (${m.barcode})`])]));
  pick.addEventListener('change', () => { if (pick.value) { inp.value = pick.value; go(); } });
  root.append(h('div', { class: 'card' }, h('h3', {}, 'Barkod okuyucu / simülasyon'),
    h('p', { class: 'muted' }, 'USB/Bluetooth barkod okuyucu klavye gibi çalışır: kutuya odaklanıp okutun ya da sayfada herhangi bir yerde okutun (hızlı rakam dizisi + Enter otomatik yakalanır). Elle simülasyon için aşağıya yazın.'),
    h('div', { class: 'row' }, inp, h('button', { onclick: go }, 'Okut'),
      h('button', { class: 'ghost', onclick: async () => { inp.value = (await api('GET', '/api/barcode/generate')).barcode; go(); } }, 'Rastgele geçerli EAN-13 üret'),
      h('button', { class: 'ghost', onclick: () => { const v = inp.value.replace(/\D/g, ''); if (v.length === 13) { inp.value = v.slice(0, 12) + ((Number(v[12]) + 1) % 10); go(); } else toast('Önce 13 haneli bir barkod girin', 'err'); } }, 'Hatalı hane simüle et')),
    h('div', { class: 'mt' }, pick), out));
  inp.focus();
}
// Küresel okuyucu yakalama: <60 ms aralıklı rakamlar + Enter
let scanBuf = '', scanLast = 0;
document.addEventListener('keydown', ev => {
  if (!state.me || !can('barcode.use')) return;
  const tg = ev.target.tagName;
  if (tg === 'INPUT' || tg === 'TEXTAREA' || tg === 'SELECT') return;
  const t = performance.now();
  if (t - scanLast > 60) scanBuf = '';
  scanLast = t;
  if (/^\d$/.test(ev.key)) scanBuf += ev.key;
  else if (ev.key === 'Enter' && scanBuf.length >= 8) {
    const code = scanBuf; scanBuf = '';
    api('POST', '/api/barcode/scan', { barcode: code }).then(r => toast(`${r.valid ? '✔' : '✘'} ${code} — ${r.material ? r.material.name : r.message}`, r.valid && r.material ? 'ok' : 'err')).catch(e => toast(e.message, 'err'));
  }
});

// ---------------------------------------------------------------- kullanıcılar
async function vUsers(root) {
  const box = h('div', { class: 'card' });
  const d0 = await api('GET', '/api/users');
  async function load() {
    const d = await api('GET', '/api/users');
    box.replaceChildren(table(['Kullanıcı', 'Ad', 'Rol', 'Durum', 'Son giriş', ''], d.items.map(u => tr([u.username, u.full_name,
      h('select', { onchange: async e => { if (!await act(() => api('PUT', '/api/users/' + u.id, { role: e.target.value }), 'Rol güncellendi')) load(); } }, opts(Object.entries(d.roles), u.role)),
      u.locked_until * 1000 > Date.now() ? badge('Kilitli', 'bad') : (u.active ? badge('Aktif', 'ok') : badge('Pasif', 'bad')), (u.last_login || '—').replace('T', ' ').slice(0, 16),
      h('div', { class: 'row' },
        h('button', { class: 'small ghost', onclick: async () => { if (await act(() => api('PUT', '/api/users/' + u.id, { active: !u.active }), 'Güncellendi')) load(); } }, u.active ? 'Pasifleştir' : 'Aktifleştir'),
        h('button', { class: 'small ghost', onclick: async () => { const p = prompt('Yeni geçici parola:'); if (p) act(() => api('POST', `/api/users/${u.id}/reset-password`, { new_password: p }), 'Parola sıfırlandı (ilk girişte değişmeli)'); } }, 'Parola sıfırla'))]))));
  }
  const f = { u: h('input'), n: h('input'), r: h('select', {}, opts(Object.entries(d0.roles))), p: h('input', { type: 'password' }) };
  root.append(h('div', { class: 'card' }, h('h3', {}, 'Yeni kullanıcı'), h('div', { class: 'grid' }, fld('Kullanıcı adı', f.u), fld('Ad soyad', f.n), fld('Rol', f.r), fld('Geçici parola', f.p),
    h('button', { onclick: async () => { if (await act(() => api('POST', '/api/users', { username: f.u.value, full_name: f.n.value, role: f.r.value, password: f.p.value }), 'Kullanıcı oluşturuldu')) { f.u.value = f.n.value = f.p.value = ''; load(); } } }, 'Oluştur'))));
  root.append(box); await load();
}

// ------------------------------------------------------------- izin matrisi
async function vRbac(root) {
  const d = await api('GET', '/api/rbac');
  const roles = Object.keys(d.roles), edit = can('rbac.manage');
  const cells = {};
  const rows = Object.entries(d.permissions).map(([perm, label]) => tr([label, h('span', { class: 'mono muted' }, perm),
    ...roles.map(r => { const c = h('input', { type: 'checkbox', checked: d.matrix[r].includes(perm), disabled: r === 'admin' || !edit }); cells[r + '|' + perm] = c; return h('div', {}, c); })]));
  root.append(h('div', { class: 'card' }, h('p', { class: 'muted' }, 'Yönetici (admin) rolü kilitlenmeyi önlemek için daima tüm izinlere sahiptir.'),
    table(['İzin', 'Kod', ...roles.map(r => d.roles[r])], rows),
    edit ? h('p', { class: 'mt' }, h('button', { onclick: async () => {
      const matrix = {}; roles.filter(r => r !== 'admin').forEach(r => { matrix[r] = Object.keys(d.permissions).filter(p => cells[r + '|' + p].checked); });
      if (await act(() => api('PUT', '/api/rbac', { matrix }), 'İzin matrisi kaydedildi')) show('rbac');
    } }, 'Kaydet')) : null));
}

// -------------------------------------------------------------------- denetim
async function vAudit(root) {
  const vbox = h('div'), box = h('div', { class: 'card' });
  let offset = 0; const limit = 25;
  async function verify() {
    const r = await api('GET', '/api/audit/verify');
    vbox.replaceChildren(h('div', { class: 'result ' + (r.ok ? 'ok' : 'bad') },
      h('b', {}, r.ok ? `✔ Bütünlük doğrulandı: ${r.audit.entries} log kaydı zinciri sağlam, veri satırları mühürlü ve değişmemiş.` : '✘ BÜTÜNLÜK İHLALİ TESPİT EDİLDİ'),
      ...r.audit.issues.map(i => h('div', {}, `Log #${i.id}: ${i.problem}`)),
      ...r.data_issues.map(i => h('div', {}, `${i.table}#${i.id}: ${i.problem}`))));
  }
  async function load() {
    const d = await api('GET', `/api/audit?limit=${limit}&offset=${offset}`);
    box.replaceChildren(table(['#', 'Zaman (UTC)', 'Kullanıcı', 'İşlem', 'Varlık', 'Ayrıntı', 'IP', 'Hash'], d.items.map(a => tr([a.id, a.ts.replace('T', ' ').slice(0, 19), a.username, badge(a.action),
      a.entity + (a.entity_id ? '#' + a.entity_id : ''), h('span', { class: 'mono' }, a.details), a.ip, h('span', { class: 'mono hash', title: a.hash }, a.hash.slice(0, 16) + '…')]))),
      h('div', { class: 'row mt' }, h('button', { class: 'small ghost', disabled: offset === 0, onclick: () => { offset = Math.max(0, offset - limit); load(); } }, '← Yeni'),
        h('span', { class: 'muted' }, `${offset + 1}-${Math.min(offset + limit, d.total)} / ${d.total}`),
        h('button', { class: 'small ghost', disabled: offset + limit >= d.total, onclick: () => { offset += limit; load(); } }, 'Eski →')));
  }
  root.append(h('div', { class: 'card' }, h('div', { class: 'row' }, h('button', { onclick: () => act(verify) }, '🔍 Bütünlüğü şimdi doğrula'),
    h('span', { class: 'muted' }, 'SHA-256 hash zinciri + HMAC satır mühürleri kontrol edilir.')), vbox), box);
  await load();
}

boot();
