/* Dovino – client-side search over data/index.json (no account, no backend). */
(function () {
  'use strict';
  const $ = (s) => document.querySelector(s);
  const ZONES = [
    ['Duomo', 45.4642, 9.19], ['Brera', 45.4722, 9.1877], ['Navigli', 45.4521, 9.1765], ['Isola', 45.4877, 9.1886],
    ['Porta Romana', 45.4523, 9.2036], ['Porta Venezia', 45.4748, 9.2051], ['Città Studi', 45.4772, 9.2265],
    ['Sempione / Arco della Pace', 45.4757, 9.1724], ['Stazione Centrale', 45.4861, 9.2044], ['Porta Genova', 45.4533, 9.1699],
    ['CityLife', 45.4778, 9.1557], ['Lambrate', 45.4847, 9.2371], ['Porta Ticinese', 45.4571, 9.1808],
  ];
  const STOP = new Set(['di', 'del', 'della', 'dei', 'delle', 'd', 'la', 'il', 'le', 'lo', 'i', 'e', 'a', 'da', 'doc', 'docg', 'igt', 'igp', 'aoc', 'vino', 'vini']);
  const state = { q: '', pos: { label: 'Duomo', lat: 45.4642, lon: 9.19 }, annata: '', maxPrice: '', maxKm: '', priced: '', sort: 'dist', view: 'list', shown: 40 };
  let DATA = null, ROWS = [], map = null, layer = null;

  const norm = (s) => (s || '').toLowerCase().normalize('NFD').replace(/[̀-ͯ]/g, '').replace(/[^a-z0-9]+/g, ' ').trim();
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const euro = (n) => '€ ' + (Number.isInteger(n) ? n : n.toFixed(2).replace('.', ','));
  const fmtName = (ml) => ml === 750 ? '' : ml === 1500 ? 'Magnum 1,5 L' : ml === 375 ? 'Mezza 0,375 L' : (ml / 1000).toString().replace('.', ',') + ' L';
  const nice = (s) => (s && (s === s.toUpperCase() || s === s.toLowerCase())) ? s.toLowerCase().replace(/(^|[\s\-'’(«"“])([a-zà-ú])/g, (m, a, b) => a + b.toUpperCase()) : s;
  const km = (a, b, c, d) => { const R = 6371, r = Math.PI / 180, x = Math.sin((c - a) * r / 2) ** 2 + Math.cos(a * r) * Math.cos(c * r) * Math.sin((d - b) * r / 2) ** 2; return 2 * R * Math.asin(Math.sqrt(x)); };
  const kmTxt = (k) => k < 1 ? Math.round(k * 100) * 10 + ' m' : k.toFixed(1).replace('.', ',') + ' km';
  const dateIt = (iso) => iso ? iso.slice(8, 10) + '/' + iso.slice(5, 7) + '/' + iso.slice(0, 4) : '';

  function lev1(a, b) {            // true if edit distance <= 1
    if (a === b) return true;
    const la = a.length, lb = b.length;
    if (Math.abs(la - lb) > 1) return false;
    let i = 0, j = 0, d = 0;
    while (i < la && j < lb) {
      if (a[i] === b[j]) { i++; j++; continue; }
      if (++d > 1) return false;
      if (la > lb) i++; else if (lb > la) j++; else { i++; j++; }
    }
    return d + (la - i) + (lb - j) <= 1;
  }
  function tokMatch(t, words, str) {
    if ((' ' + str).includes(' ' + t)) return true;          // prefix of some word
    if (t.length < 5) return false;
    for (const w of words) if (Math.abs(w.length - t.length) <= 1 && lev1(t, w)) return true;
    return false;
  }

  function parseQuery(q) {
    let year = null;
    const toks = [];
    for (const t of norm(q).split(' ')) {
      if (!t) continue;
      if (/^(19|20)\d\d$/.test(t)) { year = +t; continue; }
      if (STOP.has(t)) continue;
      toks.push(t);
    }
    return { toks, year };
  }

  function search() {
    const { toks, year } = parseQuery(state.q);
    const wantYear = state.annata ? +state.annata : year;
    if (!toks.length && !wantYear) return { exact: [], other: [], venues: new Map(), wantYear, empty: true };
    const maxP = state.maxPrice ? +state.maxPrice : null, maxK = state.maxKm ? +state.maxKm : null;
    const seen = new Set(), hits = [];
    for (const r of ROWS) {
      let ok = true, inWine = true;
      for (const t of toks) {
        if (!tokMatch(t, r.words, r.str)) { ok = false; break; }
        if (inWine && !tokMatch(t, r.wwords, r.wstr)) inWine = false;
      }
      if (!ok) continue;
      const price = r.pb != null ? r.pb : r.pg;
      if (maxP != null && (price == null || price > maxP)) continue;
      if (state.priced && price == null) continue;
      if (maxK != null && r.d > maxK) continue;
      const key = r.v + '|' + r.wid + '|' + r.y + '|' + r.f + '|' + price;
      if (seen.has(key)) continue;
      seen.add(key);
      hits.push({ r, price, tier: inWine ? 0 : 1 });
    }
    const byPrice = (a, b) => (a.price == null) - (b.price == null) || (a.price || 0) - (b.price || 0);
    // wine-name matches first, then listings with a price, then by distance or price
    hits.sort((a, b) => a.tier - b.tier || (a.price == null) - (b.price == null)
      || (state.sort === 'dist' ? a.r.d - b.r.d || byPrice(a, b) : byPrice(a, b) || a.r.d - b.r.d));
    const exact = [], other = [], venues = new Map();
    for (const h of hits) {
      (wantYear && h.r.y !== wantYear ? other : exact).push(h);
      const v = venues.get(h.r.v) || { n: 0, min: null };
      v.n++; if (h.price != null && (v.min == null || h.price < v.min)) v.min = h.price;
      venues.set(h.r.v, v);
    }
    return { exact, other, venues, wantYear, empty: false };
  }

  function card(h) {
    const r = h.r, v = DATA.venues[r.v];
    const sub = [nice(r.p), r.y || 'annata non indicata', fmtName(r.f)].filter(Boolean).join(' · ');
    let price;
    if (r.pb != null) price = `<div class="price">${euro(r.pb)}<small>bottiglia${r.pg != null ? ' · calice ' + euro(r.pg) : ''}</small></div>`;
    else if (r.pg != null) price = `<div class="price">${euro(r.pg)}<small>al calice</small></div>`;
    else price = '<div class="price nd">prezzo non indicato</div>';
    const link = `carta/${v.id}.html?q=${encodeURIComponent(r.w)}`;
    return `<article class="card"><div class="w">${esc(nice(r.w))}</div><div class="p">${esc(sub)}</div>
      <div class="row"><div><div class="venue"><b>${esc(v.name)}</b> · ${kmTxt(r.d)}</div>
      <div class="meta">Presente nella carta online, controllata il ${dateIt(v.checked)}</div>
      <a class="btn ghost small" style="margin-top:8px" href="${link}">Apri la carta</a></div>${price}</div></article>`;
  }

  function render() {
    const res = search();
    const out = $('#results'), bar = $('#bar');
    document.body.classList.toggle('has-q', !res.empty);
    $('#intro').hidden = !res.empty;
    $('#filters').hidden = res.empty;
    if (res.empty) {
      bar.hidden = false;
      $('#count').textContent = DATA.venues.length + ' locali · ' + ROWS.length.toLocaleString('it-IT') + ' vini in carta';
      out.innerHTML = '';
    } else {
      const n = res.exact.length + res.other.length;
      bar.hidden = false;
      $('#count').textContent = n ? `${n.toLocaleString('it-IT')} risultati in ${res.venues.size} local${res.venues.size === 1 ? 'e' : 'i'}` : 'Nessun risultato';
      let html = '', left = state.shown;
      if (!n) html = '<p class="empty">Nessun locale ha questo vino nella carta online. Prova con meno parole, senza annata o allargando la distanza.</p>';
      if (res.wantYear && res.exact.length) html += `<div class="group-title">Annata ${res.wantYear}</div>`;
      for (const h of res.exact) { if (left-- <= 0) break; html += card(h); }
      if (res.other.length && left > 0) {
        html += `<div class="group-title">Altre annate o annata non indicata (${res.other.length})</div>`;
        for (const h of res.other) { if (left-- <= 0) break; html += card(h); }
      }
      if (n > state.shown) html += `<p style="text-align:center"><button class="ghost" id="more">Mostra altri risultati</button></p>`;
      out.innerHTML = html;
      const more = $('#more'); if (more) more.onclick = () => { state.shown += 60; render(); };
    }
    out.hidden = state.view !== 'list';
    $('#map').hidden = state.view !== 'map';
    document.querySelectorAll('.tabs button').forEach((b) => b.setAttribute('aria-pressed', b.dataset.view === state.view));
    if (state.view === 'map') drawMap(res);
    const u = new URL(location.href);
    state.q ? u.searchParams.set('q', state.q) : u.searchParams.delete('q');
    history.replaceState(null, '', u);
  }

  function drawMap(res) {
    if (!window.L) return;
    if (!map) {
      map = L.map('map', { scrollWheelZoom: false }).setView([state.pos.lat, state.pos.lon], 13);
      L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', { maxZoom: 19, attribution: '&copy; OpenStreetMap' }).addTo(map);
      layer = L.layerGroup().addTo(map);
    }
    setTimeout(() => map.invalidateSize(), 50);
    layer.clearLayers();
    const pts = [[state.pos.lat, state.pos.lon]];
    L.marker(pts[0], { icon: L.divIcon({ className: '', html: '<span class="pin me">Tu</span>' }) }).addTo(layer);
    DATA.venues.forEach((v, i) => {
      if (v.lat == null) return;
      const hit = res.venues.get(i);
      if (!res.empty && !hit) return;
      const label = res.empty ? esc(v.name) : (hit.min != null ? 'da ' + euro(hit.min) : hit.n + ' vini');
      const d = km(state.pos.lat, state.pos.lon, v.lat, v.lon);
      const q = res.empty ? '' : '?q=' + encodeURIComponent(state.q);
      L.marker([v.lat, v.lon], { icon: L.divIcon({ className: '', html: `<span class="pin">${label}</span>` }) })
        .bindPopup(`<b>${esc(v.name)}</b><br>${esc(v.address || '')}<br>${kmTxt(d)} · ${res.empty ? v.n + ' vini in carta' : hit.n + ' risultati'}<br><a href="carta/${v.id}.html${q}">Apri la carta</a>`)
        .addTo(layer);
      pts.push([v.lat, v.lon]);
    });
    if (pts.length > 1) map.fitBounds(pts, { padding: [30, 30], maxZoom: 15 });
  }

  function setPos(label, lat, lon) {
    state.pos = { label, lat, lon };
    for (const r of ROWS) { const v = DATA.venues[r.v]; r.d = v.lat == null ? 999 : km(lat, lon, v.lat, v.lon); }
    $('#posLabel').textContent = label;
    render();
  }

  function init() {
    const zone = $('#zone');
    zone.innerHTML = ZONES.map((z, i) => `<option value="${i}">${z[0]}</option>`).join('');
    zone.onchange = () => { const z = ZONES[+zone.value]; setPos(z[0], z[1], z[2]); };
    $('#geo').onclick = () => {
      if (!navigator.geolocation) return alert('Il tuo browser non permette di rilevare la posizione.');
      navigator.geolocation.getCurrentPosition(
        (p) => setPos('la tua posizione', p.coords.latitude, p.coords.longitude),
        () => alert('Non è stato possibile rilevare la posizione. Scegli una zona dal menu.'),
        { enableHighAccuracy: true, timeout: 8000 });
    };
    const inp = $('#q');
    let t;
    inp.oninput = () => { clearTimeout(t); t = setTimeout(() => { state.q = inp.value; state.shown = 40; render(); }, 160); };
    $('#form').onsubmit = (e) => { e.preventDefault(); state.q = inp.value; state.shown = 40; render(); inp.blur(); };
    document.querySelectorAll('.chips button').forEach((b) => b.onclick = () => { inp.value = state.q = b.textContent; state.shown = 40; render(); window.scrollTo({ top: 0 }); });
    for (const id of ['annata', 'maxPrice', 'maxKm', 'sort', 'priced']) $('#' + id).onchange = (e) => { state[id] = e.target.value; state.shown = 40; render(); };
    $('#reset').onclick = () => { for (const id of ['annata', 'maxPrice', 'maxKm', 'priced']) { state[id] = ''; $('#' + id).value = ''; } render(); };
    document.querySelectorAll('.tabs button').forEach((b) => b.onclick = () => { state.view = b.dataset.view; render(); });

    fetch('data/index.json').then((r) => r.json()).then((d) => {
      DATA = d;
      const years = new Set();
      ROWS = d.rows.map((a) => {
        const r = { v: a[0], w: a[1], p: a[2], y: a[3], f: a[4], pb: a[5], pg: a[6], x: a[7], wid: a[8], d: 0 };
        r.wstr = norm(r.w + ' ' + (r.x || '')); r.wwords = r.wstr.split(' ');
        r.str = r.wstr + ' ' + norm(r.p); r.words = r.str.split(' ');
        if (r.y) years.add(r.y);
        return r;
      });
      $('#annata').innerHTML = '<option value="">Qualsiasi</option>' + [...years].sort((a, b) => b - a).map((y) => `<option>${y}</option>`).join('');
      state.q = new URL(location.href).searchParams.get('q') || '';
      inp.value = state.q;
      setPos(state.pos.label, state.pos.lat, state.pos.lon);
    }).catch(() => { $('#results').innerHTML = '<p class="empty">Non riesco a caricare i dati. Riprova tra poco.</p>'; });
  }
  document.addEventListener('DOMContentLoaded', init);
})();
