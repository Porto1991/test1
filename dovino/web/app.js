/* Dovino – client-side search over data/index.json (no account, no backend).
   window.DV = {lang, root, home, aroundKm, t} is set by each page. */
(function () {
  'use strict';
  const $ = (s) => document.querySelector(s);
  const DV = window.DV || { lang: 'it', root: '', home: '', aroundKm: 10, t: {} };
  const T = DV.t;
  const fmt = (s, o) => String(s).replace(/\{(\w+)\}/g, (m, k) => (o[k] != null ? o[k] : m));
  const EXAMPLES = ['Barolo', 'Brunello', 'Sassicaia', 'Franciacorta', 'Etna Rosso', 'Chablis', 'Mascarello', 'Champagne', 'Amarone'];
  const STOP = new Set(['di', 'del', 'della', 'dei', 'delle', 'd', 'la', 'il', 'le', 'lo', 'i', 'e', 'a', 'da', 'doc', 'docg', 'igt', 'igp', 'aoc', 'vino', 'vini', 'wine', 'the', 'of']);
  const NUM = DV.lang === 'it' ? 'it-IT' : 'en-GB';
  const ALL_TYPES = ['enoteca', 'wine bar', 'ristorante'];
  function loadTypes() { try { const t = JSON.parse(localStorage.getItem('dovino.types')); if (Array.isArray(t) && t.length) return new Set(t); } catch (e) { /* ignore */ } return new Set(ALL_TYPES); }
  function saveTypes(t) { try { localStorage.setItem('dovino.types', JSON.stringify([...t])); } catch (e) { /* ignore */ } }
  const state = { q: '', pos: null, annata: '', maxPrice: '', maxKm: '', priced: '', sort: 'dist', view: 'list', shown: 40, types: loadTypes() };
  let DATA = null, ROWS = [], map = null, layer = null, onPos = () => {};

  const norm = (s) => (s || '').toLowerCase().normalize('NFD').replace(/[̀-ͯ]/g, '').replace(/[^a-z0-9]+/g, ' ').trim();
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const euro = (n) => '€ ' + (Number.isInteger(n) ? n : n.toFixed(2).replace('.', ','));
  const fmtName = (ml) => ml === 750 ? '' : ml === 1500 ? 'Magnum 1,5 L' : ml === 375 ? '0,375 L' : (ml / 1000).toString().replace('.', ',') + ' L';
  const nice = (s) => (s && (s === s.toUpperCase() || s === s.toLowerCase())) ? s.toLowerCase().replace(/(^|[\s\-'’(«"“])([a-zà-ú])/g, (m, a, b) => a + b.toUpperCase()) : s;
  const km = (a, b, c, d) => { const R = 6371, r = Math.PI / 180, x = Math.sin((c - a) * r / 2) ** 2 + Math.cos(a * r) * Math.cos(c * r) * Math.sin((d - b) * r / 2) ** 2; return 2 * R * Math.asin(Math.sqrt(x)); };
  const kmTxt = (k) => k < 1 ? Math.round(k * 100) * 10 + ' m' : k.toFixed(1).replace('.', DV.lang === 'it' ? ',' : '.') + ' km';
  const dateFmt = (iso) => iso ? iso.slice(8, 10) + '/' + iso.slice(5, 7) + '/' + iso.slice(0, 4) : '';
  const typeLine = (v) => [T.types && T.types[v.type], v.type === 'ristorante' ? T.takeaway : ''].filter(Boolean).join(' · ');

  /* ---------- sheets, language choice, company details ---------- */
  function initChrome() {
    document.querySelectorAll('dialog.sheet').forEach((d) => {
      d.addEventListener('click', (e) => { if (e.target === d || e.target.closest('[data-close]')) d.close(); });
    });
    const co = $('#coBtn'); if (co) co.onclick = () => $('#coSheet').showModal();
    document.querySelectorAll('[data-lang]').forEach((a) => a.addEventListener('click', () => {
      const l = a.dataset.lang, other = l === 'it' ? 'en' : 'it';
      document.cookie = `dv_${l}=1; max-age=31536000; path=/; SameSite=Lax`;
      document.cookie = `dv_${other}=; max-age=0; path=/`;
    }));
  }

  /* ---------- position: set once, kept for this visit ---------- */
  function loadPos() { try { return JSON.parse(sessionStorage.getItem('dovino.pos')); } catch (e) { return null; } }
  function savePos(p) { try { p ? sessionStorage.setItem('dovino.pos', JSON.stringify(p)) : sessionStorage.removeItem('dovino.pos'); } catch (e) { /* private mode */ } }
  function setPos(p) {
    state.pos = p; savePos(p);
    $('#posLabel').textContent = p ? (p.label === 'me' ? T.nearMe : fmt(T.near, { x: p.label })) : T.posNotSet;
    $('#posBtn').textContent = p ? T.change : T.set;
    onPos();
  }
  function initPos() {
    const sheet = $('#posSheet'), msg = $('#addrMsg'), geo = $('#geo');
    $('#posBtn').onclick = () => { msg.textContent = ''; sheet.showModal(); };
    $('#posClear').onclick = () => { setPos(null); sheet.close(); };
    geo.onclick = () => {
      if (!navigator.geolocation) { msg.textContent = T.geoNo; return; }
      geo.textContent = T.detecting;
      navigator.geolocation.getCurrentPosition(
        (p) => { geo.textContent = T.useMine; setPos({ label: 'me', lat: p.coords.latitude, lon: p.coords.longitude }); sheet.close(); },
        () => { geo.textContent = T.useMine; msg.textContent = T.geoFail; },
        { enableHighAccuracy: true, timeout: 8000 });
    };
    $('#addrForm').onsubmit = (ev) => {
      ev.preventDefault();
      const q = $('#addr').value.trim();
      if (!q) return;
      msg.textContent = T.searching;
      const sel = $('#addrCity'), city = sel ? sel.value : 'Milano';
      // OpenStreetMap Nominatim, biased to Milan
      const u = 'https://nominatim.openstreetmap.org/search?format=jsonv2&limit=1&countrycodes=it&addressdetails=1'
        + '&accept-language=' + DV.lang + '&q=' + encodeURIComponent(q + ', ' + city);
      fetch(u).then((r) => r.json()).then((res) => {
        if (!res.length) { msg.textContent = T.addrNotFound; return; }
        const a = res[0].address || {};
        const label = [a.road || a.pedestrian || a.square || res[0].name, a.house_number].filter(Boolean).join(' ') || res[0].display_name.split(',')[0];
        msg.textContent = '';
        setPos({ label, lat: +res[0].lat, lon: +res[0].lon, city });
        sheet.close();
      }).catch(() => { msg.textContent = T.addrNotFound; });
    };
    setPos(loadPos());
  }

  /* ---------- map locked to the user's city (Paolo 19/11, point 4) ---------- */
  const TILES = 'https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png';
  const TILE_ATTR = '&copy; OpenStreetMap';
  function userCity() {
    const names = Object.keys(DV.cities || {});
    if (!names.length) return null;
    if (!state.pos) return names[0];
    let best = names[0], bd = Infinity;
    for (const c of names) {
      const b = DV.cities[c].bounds; if (!b) continue;
      if (state.pos.lat >= b[0][0] && state.pos.lat <= b[1][0] && state.pos.lon >= b[0][1] && state.pos.lon <= b[1][1]) return c;
      const d = km(state.pos.lat, state.pos.lon, (b[0][0] + b[1][0]) / 2, (b[0][1] + b[1][1]) / 2);
      if (d < bd) { bd = d; best = c; }
    }
    return best;
  }
  function cityMap(el) {
    const m = L.map(el, { scrollWheelZoom: false, minZoom: 11, maxBoundsViscosity: 1 });
    L.tileLayer(TILES, { maxZoom: 19, attribution: TILE_ATTR }).addTo(m);
    const badge = L.control({ position: 'topright' });
    badge.onAdd = () => { const d = L.DomUtil.create('div', 'mapbadge'); m._badge = d; return d; };
    badge.addTo(m);
    m._layer = L.layerGroup().addTo(m);
    return m;
  }
  function lockToCity(m, city, pts, count) {
    const b = DV.cities[city] && DV.cities[city].bounds;
    if (b) { m.setMaxBounds(L.latLngBounds(b).pad(0.05)); }
    m._badge.textContent = fmt(count === 1 ? T.inCity1 : T.inCity, { n: count, c: DV.cities[city].name });
    if (pts.length) m.fitBounds(pts, { padding: [30, 30], maxZoom: 15 });
    else if (b) m.fitBounds(b);
    setTimeout(() => m.invalidateSize(), 50);
  }
  const inBounds = (city, lat, lon) => {
    const b = DV.cities[city] && DV.cities[city].bounds;
    return !b || (lat >= b[0][0] && lat <= b[1][0] && lon >= b[0][1] && lon <= b[1][1]);
  };

  /* ---------- enoteche.html: venues ordered by distance ---------- */
  function initVenues() {
    const box = $('#venues'), items = [...box.children];
    onPos = () => {
      const p = state.pos;
      items.forEach((a) => {
        const lat = parseFloat(a.dataset.lat), lon = parseFloat(a.dataset.lon);
        a._d = p && !isNaN(lat) ? km(p.lat, p.lon, lat, lon) : null;
        a.querySelector('.dist').textContent = a._d == null ? '' : kmTxt(a._d);
      });
      if (p) items.slice().sort((a, b) => (a._d == null) - (b._d == null) || a._d - b._d).forEach((a) => box.appendChild(a));
      if (vmap) drawVenuesMap();
    };
    let vmap = null;
    function drawVenuesMap() {
      if (!window.L) return;
      if (!vmap) vmap = cityMap('vmap');
      const city = userCity(), pts = [];
      vmap._layer.clearLayers();
      if (state.pos) L.marker([state.pos.lat, state.pos.lon], { icon: L.divIcon({ className: '', html: `<span class="pin me">${T.you}</span>` }) }).addTo(vmap._layer);
      items.forEach((a) => {
        const lat = parseFloat(a.dataset.lat), lon = parseFloat(a.dataset.lon);
        if (isNaN(lat) || a.dataset.city !== city) return;
        const name = a.querySelector('a b').textContent, vt = a.querySelector('.vt'), link = a.querySelector('a').getAttribute('href');
        const addr = a.querySelector('.maplink');
        L.marker([lat, lon], { icon: L.divIcon({ className: '', html: '<span class="dot"></span>', iconSize: [16, 16] }) })
          .bindPopup(`<b>${esc(name)}</b><br>${vt ? esc(vt.firstChild ? vt.firstChild.textContent || '' : '') : ''}${addr ? '<br>' + addr.outerHTML : ''}<br><a href="${link}">${T.openCarta}</a>`)
          .addTo(vmap._layer);
        pts.push([lat, lon]);
      });
      lockToCity(vmap, city, pts, pts.length);
    }
    document.querySelectorAll('#vtabs button').forEach((b) => b.onclick = () => {
      const isMap = b.dataset.view === 'map';
      document.querySelectorAll('#vtabs button').forEach((x) => x.setAttribute('aria-pressed', x === b));
      box.hidden = isMap; $('#vmap').hidden = !isMap; $('#vmapNote').hidden = !isMap;
      if (isMap) drawVenuesMap();
    });
    initPos();
    if (!state.pos) $('#posSheet').showModal();
  }

  /* ---------- search ---------- */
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
    const maxP = state.maxPrice ? +state.maxPrice : null, maxK = state.maxKm && state.pos ? +state.maxKm : null;
    const byDist = state.sort === 'dist' && state.pos;
    const seen = new Set(), hits = [];
    const allTypes = state.types.size === ALL_TYPES.length;
    for (const r of ROWS) {
      if (!allTypes && !state.types.has(DATA.venues[r.v].type || 'enoteca')) continue;
      let ok = true, inWine = true;
      for (const t of toks) {
        if (!tokMatch(t, r.words, r.str)) { ok = false; break; }
        if (inWine && !tokMatch(t, r.wwords, r.wstr)) inWine = false;
      }
      if (!ok) continue;
      const price = r.pb != null ? r.pb : r.pg;
      if (maxP != null && (price == null || price > maxP)) continue;
      if (state.priced && price == null) continue;
      if (maxK != null && (r.d == null || r.d > maxK)) continue;
      const key = r.v + '|' + r.wid + '|' + r.y + '|' + r.f + '|' + price;
      if (seen.has(key)) continue;
      seen.add(key);
      hits.push({ r, price, tier: inWine ? 0 : 1 });
    }
    const byPrice = (a, b) => (a.price == null) - (b.price == null) || (a.price || 0) - (b.price || 0);
    // wine-name matches first, then listings with a price, then by distance or price
    hits.sort((a, b) => a.tier - b.tier || (a.price == null) - (b.price == null)
      || (byDist ? a.r.d - b.r.d || byPrice(a, b) : byPrice(a, b) || (a.r.d || 0) - (b.r.d || 0)));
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
    const sub = [nice(r.p), r.y || T.vintageNd, fmtName(r.f)].filter(Boolean).join(' · ');
    let price;
    if (r.pb != null) price = `<div class="price">${euro(r.pb)}<small>${T.bottle}</small></div>`;
    else if (r.pg != null) price = `<div class="price">${euro(r.pg)}<small>${T.byGlass}</small></div>`;
    else price = `<div class="price nd">${T.priceNd}</div>`;
    const link = `carta/${v.id}.html?w=${encodeURIComponent(r.w)}`;
    const tl = typeLine(v);
    return `<article class="card"><div class="w">${esc(nice(r.w))}</div><div class="p">${esc(sub)}</div>
      <div class="row"><div><div class="venue"><b>${esc(v.name)}</b>${r.d != null ? ' · ' + kmTxt(r.d) : ''}</div>
      ${tl ? `<div class="vt">${esc(tl)}</div>` : ''}
      <div class="meta">${fmt(T.checked, { d: dateFmt(v.checked) })}</div>
      <a class="btn ghost small" style="margin-top:8px" href="${link}">${T.openCarta}</a></div>${price}</div></article>`;
  }

  /* active filters stay visible as labels; one tap removes them */
  function renderActive() {
    const labels = [];
    if (state.annata) labels.push(['annata', T.vintage + ' ' + state.annata]);
    if (state.maxPrice) labels.push(['maxPrice', fmt(T.upTo, { p: state.maxPrice })]);
    if (state.maxKm) labels.push(['maxKm', state.maxKm < 1 ? fmt(T.withinM, { n: state.maxKm * 1000 }) : fmt(T.withinKm, { n: state.maxKm })]);
    if (state.priced) labels.push(['priced', T.onlyPriced]);
    if (state.types.size < ALL_TYPES.length) labels.push(['types', [...state.types].map((x) => T.types[x]).join(' · ')]);
    $('#active').innerHTML = labels.map(([k, t]) => `<button type="button" class="chip on" data-k="${k}" aria-label="${esc(T.removeFilter + ': ' + t)}">${esc(t)} <span aria-hidden="true">×</span></button>`).join('');
    document.querySelectorAll('#filterBtn,#filterBtn2').forEach((b) => b.classList.toggle('has', labels.length > 0));
    $('#filterBtn2').textContent = labels.length ? fmt(T.filtersN, { n: labels.length }) : T.filters;
  }

  /* "1.248 vini intorno a te": listings within aroundKm, with a short count-up */
  let aroundTimer = null;
  function renderAround(hasQuery) {
    const el = $('#around');
    if (!state.pos || hasQuery || !ROWS.length) { el.hidden = true; return; }
    let n = 0; const vs = new Set();
    for (const r of ROWS) if (r.d != null && r.d <= DV.aroundKm) { n++; vs.add(r.v); }
    const nv = vs.size;
    el.hidden = false;
    clearInterval(aroundTimer);
    const t0 = performance.now(), dur = 900;
    const draw = (k) => { el.textContent = fmt(k === 1 ? T.around1 : T.around, { v: nv, n: k.toLocaleString(NUM) }); };
    aroundTimer = setInterval(() => {
      const p = Math.min(1, (performance.now() - t0) / dur), k = Math.round(n * (1 - Math.pow(1 - p, 3)));
      draw(k); if (p >= 1) clearInterval(aroundTimer);
    }, 30);
  }

  function render() {
    if (!DATA) return;
    const res = search();
    const out = $('#results');
    document.body.classList.toggle('has-q', !res.empty);
    $('#bar').hidden = $('#tabs').hidden = res.empty;
    renderActive();
    renderAround(!res.empty);
    $('#sort').value = state.sort === 'dist' && !state.pos ? 'price' : state.sort;
    $('#sort').querySelector('option[value=dist]').disabled = !state.pos;
    if (res.empty) { out.innerHTML = ''; $('#map').hidden = true; out.hidden = false; }
    else {
      const n = res.exact.length + res.other.length;
      $('#count').textContent = n ? fmt(res.venues.size === 1 ? T.result1 : T.results, { n: n.toLocaleString(NUM), v: res.venues.size }) : T.noResults;
      let html = '', left = state.shown;
      if (!n) html = `<p class="empty">${T.noResultsLong}</p>`;
      if (state.maxKm && !state.pos) html += `<p class="note">${T.needPos}</p>`;
      if (res.wantYear && res.exact.length) html += `<div class="group-title">${T.vintage} ${res.wantYear}</div>`;
      for (const h of res.exact) { if (left-- <= 0) break; html += card(h); }
      if (res.other.length && left > 0) {
        html += `<div class="group-title">${T.other} (${res.other.length})</div>`;
        for (const h of res.other) { if (left-- <= 0) break; html += card(h); }
      }
      if (n > state.shown) html += `<p style="text-align:center"><button class="ghost" id="more">${T.more}</button></p>`;
      out.innerHTML = html;
      const more = $('#more'); if (more) more.onclick = () => { state.shown += 60; render(); };
      out.hidden = state.view !== 'list';
      $('#map').hidden = state.view !== 'map';
      document.querySelectorAll('.tabs button').forEach((b) => b.setAttribute('aria-pressed', b.dataset.view === state.view));
      if (state.view === 'map') drawMap(res);
    }
    const u = new URL(location.href);
    state.q ? u.searchParams.set('q', state.q) : u.searchParams.delete('q');
    history.replaceState(null, '', u);
  }

  function drawMap(res) {
    if (!window.L) return;
    if (!map) map = cityMap('map');
    const city = userCity(), pts = [];
    map._layer.clearLayers();
    const c = state.pos ? [state.pos.lat, state.pos.lon] : null;
    if (c && inBounds(city, c[0], c[1])) L.marker(c, { icon: L.divIcon({ className: '', html: `<span class="pin me">${T.you}</span>` }) }).addTo(map._layer);
    DATA.venues.forEach((v, i) => {
      const hit = res.venues.get(i);
      if (v.lat == null || !hit || v.city !== city) return;
      const label = hit.min != null ? fmt(T.from, { p: euro(hit.min) }) : fmt(T.nWines, { n: hit.n });
      const d = c ? kmTxt(km(c[0], c[1], v.lat, v.lon)) + ' · ' : '';
      const tl = typeLine(v);
      L.marker([v.lat, v.lon], { icon: L.divIcon({ className: '', html: `<span class="pin">${label}</span>` }) })
        .bindPopup(`<b>${esc(v.name)}</b>${tl ? '<br>' + esc(tl) : ''}<br>${esc(v.address || '')}<br>${d}${fmt(T.nResults, { n: hit.n })}<br><a href="carta/${v.id}.html?w=${encodeURIComponent(state.q)}">${T.openCarta}</a>`)
        .addTo(map._layer);
      pts.push([v.lat, v.lon]);
    });
    lockToCity(map, city, pts, pts.length);
  }

  function rotatePlaceholder(inp) {
    let ex = 0;
    setInterval(() => { ex = (ex + 1) % EXAMPLES.length; inp.placeholder = T.tryWith + ' ' + EXAMPLES[ex]; }, 2600);
  }

  function initSearch() {
    const inp = $('#q'), fsheet = $('#filterSheet');
    let t;
    rotatePlaceholder(inp);
    const run = () => { state.q = inp.value; state.shown = 40; render(); };
    inp.oninput = () => { clearTimeout(t); t = setTimeout(run, 160); };
    $('#form').onsubmit = (e) => { e.preventDefault(); clearTimeout(t); run(); inp.blur(); };
    $('#filterBtn').onclick = $('#filterBtn2').onclick = () => fsheet.showModal();
    for (const id of ['annata', 'maxPrice', 'maxKm', 'priced']) $('#' + id).onchange = (e) => { state[id] = e.target.value; state.shown = 40; render(); };
    $('#sort').onchange = (e) => { state.sort = e.target.value; render(); };
    $('#reset').onclick = () => {
      for (const id of ['annata', 'maxPrice', 'maxKm', 'priced']) { state[id] = ''; $('#' + id).value = ''; }
      state.types = new Set(ALL_TYPES); saveTypes(state.types); syncTypeChips(); render();
    };
    $('#active').onclick = (e) => {
      const b = e.target.closest('[data-k]'); if (!b) return;
      if (b.dataset.k === 'types') { state.types = new Set(ALL_TYPES); saveTypes(state.types); syncTypeChips(); }
      else { state[b.dataset.k] = ''; $('#' + b.dataset.k).value = ''; }
      render();
    };
    // venue type: several at once, at least one always on, remembered for later searches
    function syncTypeChips() { document.querySelectorAll('#typeChips .tchip').forEach((c) => c.setAttribute('aria-pressed', state.types.has(c.dataset.type))); }
    syncTypeChips();
    $('#typeChips').onclick = (e) => {
      const c = e.target.closest('.tchip'); if (!c) return;
      const t = c.dataset.type;
      if (state.types.has(t)) { if (state.types.size > 1) state.types.delete(t); } else state.types.add(t);
      saveTypes(state.types); syncTypeChips(); state.shown = 40; render();
    };
    fsheet.addEventListener('close', () => { if (state.maxKm && !state.pos) $('#posSheet').showModal(); });
    document.querySelectorAll('.tabs button').forEach((b) => b.onclick = () => { state.view = b.dataset.view; render(); });
    onPos = () => {
      for (const r of ROWS) { const v = DATA.venues[r.v]; r.d = state.pos && v.lat != null ? km(state.pos.lat, state.pos.lon, v.lat, v.lon) : null; }
      render();
    };
    initPos();
    fetch(DV.root + 'data/index.json').then((r) => r.json()).then((d) => {
      DATA = d;
      const years = new Set();
      ROWS = d.rows.map((a) => {
        const r = { v: a[0], w: a[1], p: a[2], y: a[3], f: a[4], pb: a[5], pg: a[6], x: a[7], wid: a[8], d: null };
        r.wstr = norm(r.w + ' ' + (r.x || '')); r.wwords = r.wstr.split(' ');
        r.str = r.wstr + ' ' + norm(r.p); r.words = r.str.split(' ');
        if (r.y) years.add(r.y);
        return r;
      });
      $('#annata').innerHTML = $('#annata').options[0].outerHTML + [...years].sort((a, b) => b - a).map((y) => `<option>${y}</option>`).join('');
      state.q = new URL(location.href).searchParams.get('q') || '';
      inp.value = state.q;
      onPos();
    }).catch(() => { $('#results').innerHTML = `<p class="empty">${T.loadErr}</p>`; });
  }

  document.addEventListener('DOMContentLoaded', () => {
    initChrome();
    if ($('#results')) initSearch();
    else {
      if ($('#q')) rotatePlaceholder($('#q'));
      if ($('#venues')) initVenues(); else initPos();
    }
  });
})();
