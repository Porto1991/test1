/* Dovino – client-side search over data/index.json (no account, no backend).
   window.DV = {lang, root, home, aroundKm, radiusKm, everywhere, cities, t} is set by each page.

   data/index.json rows: [venue, wine, producer, vintage, ml, price bottle (in sala), price glass, extra text, wine id,
                          price take-away?]  (the 10th column is present only when the list gives a take-away price) */
(function () {
  'use strict';
  const $ = (s) => document.querySelector(s);
  const DV = window.DV || { lang: 'it', root: '', home: '', aroundKm: 10, radiusKm: 50, t: {} };
  const T = DV.t;
  const fmt = (s, o) => String(s).replace(/\{(\w+)\}/g, (m, k) => (o[k] != null ? o[k] : m));
  const EXAMPLES = ['Barolo', 'Brunello', 'Sassicaia', 'Franciacorta', 'Etna Rosso', 'Chablis', 'Mascarello', 'Champagne', 'Amarone'];
  const STOP = new Set(['di', 'del', 'della', 'dei', 'delle', 'd', 'la', 'il', 'le', 'lo', 'i', 'e', 'a', 'da', 'doc', 'docg', 'igt', 'igp', 'aoc', 'vino', 'vini', 'wine', 'the', 'of']);
  const NUM = DV.lang === 'it' ? 'it-IT' : 'en-GB';
  const ALL_TYPES = ['enoteca', 'wine bar', 'ristorante'];
  const RADII = [5, 10, 25, 50, 100];
  const DEF_RADIUS = String(DV.radiusKm || 50);
  const EUR_PER = { EUR: 1, DKK: 0.134 };          // rough rates: only to order prices in different currencies
  const CITIES = DV.cities || {};
  function loadTypes() { try { const t = JSON.parse(localStorage.getItem('dovino.types')); if (Array.isArray(t) && t.length) return new Set(t); } catch (e) { /* ignore */ } return new Set(ALL_TYPES); }
  function saveTypes(t) { try { localStorage.setItem('dovino.types', JSON.stringify([...t])); } catch (e) { /* ignore */ } }
  function loadArea() { try { return JSON.parse(sessionStorage.getItem('dovino.area')) || {}; } catch (e) { return {}; } }
  function saveArea() { try { sessionStorage.setItem('dovino.area', JSON.stringify({ radius: state.radius, city: state.city, cityAuto: state.cityAuto })); } catch (e) { /* ignore */ } }
  const area = loadArea();
  const state = {
    q: '', pos: null, annata: '', maxPrice: '', priced: '', sort: 'dist', view: 'list', shown: 40, types: loadTypes(),
    radius: area.radius || DEF_RADIUS,                       // km, or 'all' (Paolo 22/11, 11)
    city: area.city && CITIES[area.city] ? area.city : '',    // '' = all cities (Paolo 22/11, 13)
    cityAuto: area.cityAuto !== false,                       // city follows the position until the user picks one
  };
  let DATA = null, ROWS = [], map = null, onPos = () => {};

  const norm = (s) => (s || '').toLowerCase().normalize('NFD').replace(/[̀-ͯ]/g, '').replace(/[^a-z0-9]+/g, ' ').trim();
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  /* price in the venue's currency: "€ 45", "€ 7,50", "450 kr" */
  const money = (n, cur) => {
    const v = Number.isInteger(n) ? String(n) : n.toFixed(2).replace('.', ',');
    cur = cur || 'EUR';
    return cur === 'EUR' ? '€ ' + v : (cur === 'DKK' || cur === 'SEK' || cur === 'NOK') ? v + ' kr' : cur + ' ' + v;
  };
  const fmtName = (ml) => ml === 750 ? '' : ml === 1500 ? 'Magnum 1,5 L' : ml === 375 ? '0,375 L' : (ml / 1000).toString().replace('.', ',') + ' L';
  const nice = (s) => (s && (s === s.toUpperCase() || s === s.toLowerCase())) ? s.toLowerCase().replace(/(^|[\s\-'’(«"“])([a-zà-ú])/g, (m, a, b) => a + b.toUpperCase()) : s;
  const km = (a, b, c, d) => { const R = 6371, r = Math.PI / 180, x = Math.sin((c - a) * r / 2) ** 2 + Math.cos(a * r) * Math.cos(c * r) * Math.sin((d - b) * r / 2) ** 2; return 2 * R * Math.asin(Math.sqrt(x)); };
  const kmTxt = (k) => k < 1 ? Math.round(k * 100) * 10 + ' m' : (k < 100 ? k.toFixed(1) : String(Math.round(k))).replace('.', DV.lang === 'it' ? ',' : '.') + ' km';
  const dateFmt = (iso) => iso ? iso.slice(8, 10) + '/' + iso.slice(5, 7) + '/' + iso.slice(0, 4) : '';
  const typeLine = (v) => [T.types && T.types[v.type], v.type === 'ristorante' ? T.takeaway : ''].filter(Boolean).join(' · ');
  const cityName = (c) => (CITIES[c] && CITIES[c].name) || c;
  const radiusTxt = (r) => r === 'all' ? DV.everywhere : fmt(T.kmShort, { n: r });
  const boundsCentre = (b) => [(b[0][0] + b[1][0]) / 2, (b[0][1] + b[1][1]) / 2];
  /* where a venue is: its own point, else the centre of its city (never "0 km away") */
  function venuePoint(v) {
    if (v.lat != null && v.lon != null) return [v.lat, v.lon];
    const b = CITIES[v.city] && CITIES[v.city].bounds;
    return b ? boundsCentre(b) : null;
  }

  /* ---------- opening hours (Paolo 22/11, 12): OSM syntax -> "Lun–Sab 10:00–20:00" ---------- */
  const OSM_DAYS = ['Mo', 'Tu', 'We', 'Th', 'Fr', 'Sa', 'Su'];
  function dayTxt(d) {
    const i = OSM_DAYS.indexOf(d);
    if (i >= 0) return T.days[i];
    if (d === 'PH') return T.holidays;
    return null;
  }
  function hoursLines(oh) {
    oh = (oh || '').trim();
    if (!oh) return null;
    if (oh === '24/7') return [T.always];
    const out = [];
    // "Tu-Sa 09:00-19:30, Mo 15:30-19:30": a comma after a time also starts a new rule
    for (let rule of oh.replace(/(\d)\s*,\s*(?=(?:Mo|Tu|We|Th|Fr|Sa|Su|PH)\b)/g, '$1;').split(';')) {
      rule = rule.trim(); if (!rule) continue;
      const m = rule.match(/^((?:(?:Mo|Tu|We|Th|Fr|Sa|Su|PH)(?:\s*-\s*(?:Mo|Tu|We|Th|Fr|Sa|Su))?\s*,?\s*)+)\s*(.*)$/);
      let days, rest;
      if (m) { days = m[1].trim().replace(/,$/, ''); rest = m[2].trim(); } else { days = ''; rest = rule; }
      if (rest && !/^(off|closed|\d{1,2}:\d\d\s*-\s*\d{1,2}:\d\d(\+)?(\s*,\s*\d{1,2}:\d\d\s*-\s*\d{1,2}:\d\d(\+)?)*)$/i.test(rest)) { out.push(rule); continue; }
      if (days === 'Mo-Su') days = '';
      const dTxt = days ? days.split(/\s*,\s*/).map((part) => part.split(/\s*-\s*/).map(dayTxt).join('–')).join(', ') : T.everyDay;
      if (/null/.test(dTxt)) { out.push(rule); continue; }
      const tTxt = !rest ? '' : /^(off|closed)$/i.test(rest) ? T.closed : rest.replace(/\s*-\s*/g, '–').replace(/\s*,\s*/g, ', ');
      out.push((dTxt + ' ' + tTxt).trim());
    }
    return out.length ? out : null;
  }
  function hoursBody(oh, phone) {
    const lines = hoursLines(oh);
    if (lines) return lines.map(esc).join('<br>');
    let h = esc(T.hoursNd);
    if (phone) h += `<br><a class="tel" href="tel:${esc(phone.replace(/[^\d+]/g, ''))}">${esc(phone)}</a>`;
    return h;
  }
  function hoursHTML(v) {
    return `<details class="hrs" data-hours="${esc(v.hours || '')}" data-phone="${esc(v.phone || '')}"><summary aria-label="${esc(T.hoursLabel)}" title="${esc(T.hoursLabel)}">i</summary>`
      + `<div class="hrs-body"><b>${esc(T.hoursLabel)}</b><div class="hrs-lines">${hoursBody(v.hours, v.phone)}</div></div></details>`;
  }
  function initHours(root) {
    (root || document).querySelectorAll('details.hrs:not([data-ok])').forEach((d) => {
      d.dataset.ok = '1';
      const box = d.querySelector('.hrs-lines');
      if (box && d.dataset.hours) box.innerHTML = hoursBody(d.dataset.hours, d.dataset.phone);
    });
  }
  // one (i) open at a time; a tap elsewhere closes it
  document.addEventListener('toggle', (e) => {
    const d = e.target;
    if (!(d.matches && d.matches('details.hrs') && d.open)) return;
    document.querySelectorAll('details.hrs[open]').forEach((x) => { if (x !== d) x.open = false; });
    const body = d.querySelector('.hrs-body');               // keep the box inside the screen
    body.style.transform = '';
    const r = body.getBoundingClientRect(), vw = document.documentElement.clientWidth;
    if (r.right > vw - 8) body.style.transform = `translateX(${Math.round(vw - 8 - r.right)}px)`;
    if (r.left < 8) body.style.transform = `translateX(${Math.round(8 - r.left)}px)`;
  }, true);
  document.addEventListener('click', (e) => {
    if (!e.target.closest('details.hrs')) document.querySelectorAll('details.hrs[open]').forEach((x) => { x.open = false; });
  });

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
    initHours();
  }

  /* ---------- cities ---------- */
  /* the city the position is in (smallest matching municipality box), or null */
  function detectCity(p) {
    if (!p) return null;
    let best = null, ba = Infinity;
    for (const c of Object.keys(CITIES)) {
      const b = CITIES[c].bounds; if (!b) continue;
      if (p.lat >= b[0][0] && p.lat <= b[1][0] && p.lon >= b[0][1] && p.lon <= b[1][1]) {
        const a = (b[1][0] - b[0][0]) * (b[1][1] - b[0][1]);
        if (a < ba) { ba = a; best = c; }
      }
    }
    return best;
  }
  /* city the maps open on: the chosen one, else where the user is, else the nearest */
  function userCity() {
    if (state.city) return state.city;
    const names = Object.keys(CITIES);
    if (!names.length) return null;
    if (!state.pos) return names[0];
    const inside = detectCity(state.pos);
    if (inside) return inside;
    let best = names[0], bd = Infinity;
    for (const c of names) {
      const b = CITIES[c].bounds; if (!b) continue;
      const m = boundsCentre(b), d = km(state.pos.lat, state.pos.lon, m[0], m[1]);
      if (d < bd) { bd = d; best = c; }
    }
    return best;
  }

  /* ---------- position: set once, kept for this visit ---------- */
  function loadPos() { try { return JSON.parse(sessionStorage.getItem('dovino.pos')); } catch (e) { return null; } }
  function savePos(p) { try { p ? sessionStorage.setItem('dovino.pos', JSON.stringify(p)) : sessionStorage.removeItem('dovino.pos'); } catch (e) { /* private mode */ } }
  function setPos(p) {
    state.pos = p; savePos(p);
    if (state.cityAuto) { state.city = (p && detectCity(p)) || ''; saveArea(); }
    $('#posLabel').textContent = p ? (p.label === 'me' ? T.nearMe : fmt(T.near, { x: p.label })) : T.posNotSet;
    $('#posBtn').textContent = p ? T.change : T.set;
    const sel = $('#addrCity'), c = p && detectCity(p);
    if (sel && c) sel.value = c;
    onPos();
  }
  const addrLabel = (res) => {
    const a = res.address || {};
    return [a.road || a.pedestrian || a.square || a.footway || res.name, a.house_number].filter(Boolean).join(' ') || res.display_name.split(',')[0];
  };
  const addrPlace = (res) => {
    const a = res.address || {};
    return [a.suburb || a.quarter || a.neighbourhood, a.city || a.town || a.village || a.municipality].filter(Boolean).join(', ');
  };
  function initPos() {
    const sheet = $('#posSheet'), msg = $('#addrMsg'), geo = $('#geo'), inp = $('#addr'), list = $('#addrList');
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
    const sel = $('#addrCity');
    if (sel) { const c = detectCity(loadPos()); if (c) sel.value = c; }

    /* OpenStreetMap Nominatim. Usage policy: no more than 1 request a second, results cached,
       suggestions only after a pause in typing (450 ms) and from 3 characters. */
    const cache = new Map();
    let last = 0, timer = null, ctrl = null, items = [], idx = -1, seq = 0;
    const withCity = (q) => {
      const city = sel ? sel.value : '';
      return q.includes(',') || !city ? q : q + ', ' + city;
    };
    const query = () => withCity(inp.value.trim());
    /* Nominatim matches whole words only: while the last word is still being typed
       ("Corso Buenos Ai"), ask without it and keep the places whose name goes on with it */
    const suggestions = () => {
      const typed = inp.value.trim();
      return nominatim(withCity(typed), 5).then((res) => {
        const words = typed.split(/[\s,]+/).filter(Boolean), lastW = norm(words[words.length - 1] || '');
        if (res.length || words.length < 2 || /\d/.test(lastW) || lastW.length < 2) return res;
        return nominatim(withCity(words.slice(0, -1).join(' ')), 10)
          .then((more) => more.filter((r) => (' ' + norm(r.display_name)).includes(' ' + lastW)).slice(0, 5));
      }).then((res) => {
        const seen = new Set();
        return res.filter((r) => { const k = addrLabel(r) + '|' + addrPlace(r); if (seen.has(k)) return false; seen.add(k); return true; });
      });
    };
    const nominatim = (q, limit) => {
      const key = limit + '|' + q;
      if (cache.has(key)) return Promise.resolve(cache.get(key));
      const wait = Math.max(0, last + 1000 - Date.now());
      return new Promise((ok) => setTimeout(ok, wait)).then(() => {
        if (ctrl) ctrl.abort();
        ctrl = window.AbortController ? new AbortController() : null;
        last = Date.now();
        const u = 'https://nominatim.openstreetmap.org/search?format=jsonv2&addressdetails=1&countrycodes=it,dk&limit=' + limit
          + '&accept-language=' + DV.lang + '&q=' + encodeURIComponent(q);
        return fetch(u, ctrl ? { signal: ctrl.signal } : {}).then((r) => r.json()).then((res) => { cache.set(key, res); return res; });
      });
    };
    const close = () => { list.hidden = true; list.innerHTML = ''; items = []; idx = -1; inp.setAttribute('aria-expanded', 'false'); inp.removeAttribute('aria-activedescendant'); };
    const highlight = (i) => {
      idx = i;
      list.querySelectorAll('li').forEach((li, k) => li.setAttribute('aria-selected', k === i));
      if (i >= 0) inp.setAttribute('aria-activedescendant', 'addrOpt' + i); else inp.removeAttribute('aria-activedescendant');
    };
    const choose = (res) => {
      close();
      msg.textContent = '';
      const p = { label: addrLabel(res), lat: +res.lat, lon: +res.lon };
      p.city = detectCity(p) || (sel ? sel.value : '');
      setPos(p);
      sheet.close();
    };
    const suggest = () => {
      const my = ++seq;
      if (inp.value.trim().length < 3) { close(); return; }
      suggestions().then((res) => {
        if (my !== seq) return;                       // the user kept typing
        items = res || [];
        if (!items.length) { close(); return; }
        list.innerHTML = items.map((r, i) => `<li id="addrOpt${i}" role="option" aria-selected="false" data-i="${i}"><b>${esc(addrLabel(r))}</b><span>${esc(addrPlace(r))}</span></li>`).join('');
        list.hidden = false; inp.setAttribute('aria-expanded', 'true'); idx = -1;
      }).catch(() => { /* aborted or offline: no suggestions */ });
    };
    inp.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(suggest, 450); });
    inp.addEventListener('keydown', (e) => {
      if (list.hidden || !items.length) return;
      if (e.key === 'ArrowDown') { e.preventDefault(); highlight((idx + 1) % items.length); }
      else if (e.key === 'ArrowUp') { e.preventDefault(); highlight(idx <= 0 ? items.length - 1 : idx - 1); }
      else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); }
      else if (e.key === 'Enter' && idx >= 0) { e.preventDefault(); choose(items[idx]); }
    });
    list.addEventListener('pointerdown', (e) => e.preventDefault());   // keep the keyboard open while tapping
    list.addEventListener('click', (e) => { const li = e.target.closest('li'); if (li) choose(items[+li.dataset.i]); });
    inp.addEventListener('blur', () => setTimeout(close, 150));
    if (sel) sel.addEventListener('change', () => { if (!list.hidden) suggest(); });
    $('#addrForm').onsubmit = (ev) => {
      ev.preventDefault();
      clearTimeout(timer);
      if (!list.hidden && idx >= 0) { choose(items[idx]); return; }
      if (!inp.value.trim()) return;
      msg.textContent = T.searching;
      nominatim(query(), 1).then((res) => {
        if (!res.length) { msg.textContent = T.addrNotFound; return; }
        choose(res[0]);
      }).catch(() => { msg.textContent = T.addrNotFound; });
    };
    setPos(loadPos());
  }

  /* ---------- map locked to a city (Paolo 19/11, point 4) ---------- */
  const TILES = 'https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png';
  const TILE_ATTR = '&copy; OpenStreetMap';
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
    const b = CITIES[city] && CITIES[city].bounds;
    m.setMaxBounds(b ? L.latLngBounds(b).pad(0.05) : null);
    m._badge.textContent = fmt(count === 1 ? T.inCity1 : T.inCity, { n: count, c: cityName(city) });
    if (pts.length) m.fitBounds(pts, { padding: [30, 30], maxZoom: 15 });
    else if (b) m.fitBounds(b);
    else m.setView([45.4642, 9.19], 12);
    setTimeout(() => m.invalidateSize(), 50);
  }
  const inBounds = (city, lat, lon) => {
    const b = CITIES[city] && CITIES[city].bounds;
    return !b || (lat >= b[0][0] && lat <= b[1][0] && lon >= b[0][1] && lon <= b[1][1]);
  };

  /* ---------- enoteche.html: venues ordered by distance, city filter, list or map ---------- */
  function initVenues() {
    const box = $('#venues'), items = [...box.children], vsel = $('#vcity');
    let vmap = null, vcity = null;          // null = follow the position
    const curCity = () => (vcity != null ? vcity : (state.pos && detectCity(state.pos)) || '');
    onPos = () => {
      const p = state.pos, c = curCity();
      if (vsel) vsel.value = c;
      items.forEach((a) => {
        const lat = parseFloat(a.dataset.lat), lon = parseFloat(a.dataset.lon);
        const pt = !isNaN(lat) ? [lat, lon] : venuePoint({ city: a.dataset.city });
        a._d = p && pt ? km(p.lat, p.lon, pt[0], pt[1]) : null;
        a.querySelector('.dist').textContent = a._d == null ? '' : kmTxt(a._d);
        a.hidden = !!c && a.dataset.city !== c;
      });
      if (p) items.slice().sort((a, b) => (a._d == null) - (b._d == null) || (a._d - b._d) || 0).forEach((a) => box.appendChild(a));
      if (vmap && !$('#vmap').hidden) drawVenuesMap();
    };
    if (vsel) vsel.onchange = () => { vcity = vsel.value; onPos(); };
    function drawVenuesMap() {
      if (!window.L) return;
      if (!vmap) vmap = cityMap('vmap');
      const city = curCity() || userCity(), pts = [];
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
  const radiusKm = () => (state.pos && state.radius !== 'all' ? +state.radius : null);

  /* Order (Paolo 22/11, 10): the order the user picked is the first key, always.
     Distance: nearest first (venues without a position after the others); price: cheapest first,
     comparing the lowest bottle price (in sala / da asporto) converted to euro; no price last. */
  const cmpNull = (x, y) => (x == null) - (y == null) || (x == null ? 0 : x - y);
  const byDistance = (a, b) => cmpNull(a.r.d, b.r.d) || cmpNull(a.price, b.price);
  const byPrice = (a, b) => cmpNull(a.price, b.price) || cmpNull(a.r.d, b.r.d);

  function search() {
    const { toks, year } = parseQuery(state.q);
    const wantYear = state.annata ? +state.annata : year;
    // the vintage alone is a filter, not a search: wait for the user to type a wine (Paolo 22/11, 14)
    if (!toks.length) return { groups: [], n: 0, venues: new Map(), wantYear, empty: true };
    const maxP = state.maxPrice ? +state.maxPrice : null, rad = radiusKm();
    const seen = new Set(), hits = [];
    const allTypes = state.types.size === ALL_TYPES.length;
    const missed = { city: 0, radius: 0, nearest: null };
    for (const r of ROWS) {
      const v = DATA.venues[r.v];
      if (!allTypes && !state.types.has(v.type || 'enoteca')) continue;
      let ok = true, inWine = true;
      for (const t of toks) {
        if (!tokMatch(t, r.words, r.str)) { ok = false; break; }
        if (inWine && !tokMatch(t, r.wwords, r.wstr)) inWine = false;
      }
      if (!ok) continue;
      if (maxP != null && (v.currency || 'EUR') === 'EUR' && (r.low == null || r.low > maxP)) continue;   // max price: euro lists only
      if (state.priced && r.low == null) continue;
      if (state.city && v.city !== state.city) { missed.city++; continue; }
      if (rad != null && (r.d == null || r.d > rad)) {
        missed.radius++;
        if (r.d != null && (!missed.nearest || r.d < missed.nearest.d)) missed.nearest = { d: r.d, city: v.city };
        continue;
      }
      const key = r.v + '|' + r.wid + '|' + r.y + '|' + r.f + '|' + r.pb + '|' + r.pt;
      if (seen.has(key)) continue;
      seen.add(key);
      hits.push({ r, price: r.eur, tier: inWine ? 0 : 1 });
    }
    hits.sort(state.sort === 'dist' && state.pos ? byDistance : byPrice);
    // groups keep that order inside: the vintage asked for, other vintages, then wines that match only
    // through the producer (e.g. "Barolo" -> another wine of "Marchesi di Barolo")
    const anyWine = hits.some((h) => h.tier === 0);
    const g = { exact: [], other: [], prod: [] }, venues = new Map();
    for (const h of hits) {
      (anyWine && h.tier ? g.prod : wantYear && h.r.y !== wantYear ? g.other : g.exact).push(h);
      const v = venues.get(h.r.v) || { n: 0, min: null };
      const low = h.r.low;
      v.n++; if (low != null && (v.min == null || low < v.min)) v.min = low;
      venues.set(h.r.v, v);
    }
    const groups = [
      { title: wantYear && g.exact.length ? T.vintage + ' ' + wantYear : '', hits: g.exact },
      { title: `${T.other} (${g.other.length})`, hits: g.other },
      { title: `${T.prodOnly} (${g.prod.length})`, hits: g.prod },
    ].filter((x) => x.hits.length);
    return { groups, n: hits.length, venues, wantYear, missed, empty: false };
  }

  function priceHTML(r, cur) {
    if (r.pb != null && r.pt != null) {
      return `<div class="price two"><span>${money(r.pb, cur)}<small>${T.inSala}</small></span><span>${money(r.pt, cur)}<small>${T.takeawayPrice}</small></span></div>`;
    }
    if (r.pb != null) return `<div class="price">${money(r.pb, cur)}<small>${T.bottle}</small></div>`;
    if (r.pt != null) return `<div class="price">${money(r.pt, cur)}<small>${T.takeawayPrice}</small></div>`;
    return `<div class="price nd">${T.priceNd}</div>`;
  }

  function card(h) {
    const r = h.r, v = DATA.venues[r.v];
    const sub = [nice(r.p), r.y || T.vintageNd, fmtName(r.f)].filter(Boolean).join(' · ');
    const link = `carta/${v.id}.html?w=${encodeURIComponent(r.w)}`;
    const tl = typeLine(v);
    const here = state.city || (state.pos && detectCity(state.pos));
    const where = [v.city !== here ? cityName(v.city) : '', r.d != null ? kmTxt(r.d) : ''].filter(Boolean).join(' · ');
    return `<article class="card"><div class="w">${esc(nice(r.w))}</div><div class="p">${esc(sub)}</div>
      <div class="row"><div><div class="venue"><b>${esc(v.name)}</b>${hoursHTML(v)}${where ? ' <span class="dist">· ' + esc(where) + '</span>' : ''}</div>
      ${tl ? `<div class="vt">${esc(tl)}</div>` : ''}
      <div class="meta">${fmt(T.checked, { d: dateFmt(v.checked) })}</div>
      <a class="btn ghost small" style="margin-top:8px" href="${link}">${T.openCarta}</a></div>${priceHTML(r, v.currency)}</div></article>`;
  }

  /* active filters stay visible as labels; one tap removes them */
  function renderActive() {
    const labels = [];
    let changed = 0;
    if (state.city) { labels.push(['city', cityName(state.city)]); if (!state.cityAuto) changed++; }
    if (state.pos && state.radius !== 'all') { labels.push(['radius', fmt(T.radiusChip, { n: state.radius })]); if (state.radius !== DEF_RADIUS) changed++; }
    if (state.annata) labels.push(['annata', T.vintage + ' ' + state.annata]);
    if (state.maxPrice) labels.push(['maxPrice', fmt(T.upTo, { p: state.maxPrice })]);
    if (state.priced) labels.push(['priced', T.onlyPriced]);
    if (state.types.size < ALL_TYPES.length) labels.push(['types', [...state.types].map((x) => T.types[x]).join(' · ')]);
    changed += labels.filter(([k]) => k !== 'city' && k !== 'radius').length;
    $('#active').innerHTML = labels.map(([k, t]) => `<button type="button" class="chip on" data-k="${k}" aria-label="${esc(T.removeFilter + ': ' + t)}">${esc(t)} <span aria-hidden="true">×</span></button>`).join('');
    document.querySelectorAll('#filterBtn,#filterBtn2').forEach((b) => b.classList.toggle('has', changed > 0));
    $('#filterBtn2').textContent = changed ? fmt(T.filtersN, { n: changed }) : T.filters;
  }

  /* "12 locali e 1.248 vini intorno a te" (Paolo 22/11, 1), with a short count-up */
  let aroundTimer = null;
  function renderAround(hasQuery) {
    const el = $('#around');
    if (hasQuery || !ROWS.length) { el.hidden = true; return; }
    let n = 0; const vs = new Set();
    for (const r of ROWS) if (!state.pos || (r.d != null && r.d <= DV.aroundKm)) { n++; vs.add(r.v); }
    const nv = vs.size, tpl = state.pos ? (n === 1 ? T.around1 : T.around) : T.aroundAll;
    el.hidden = false;
    clearInterval(aroundTimer);
    const t0 = performance.now(), dur = 900;
    const draw = (k) => { el.textContent = fmt(tpl, { v: nv.toLocaleString(NUM), n: k.toLocaleString(NUM) }); };
    aroundTimer = setInterval(() => {
      const p = Math.min(1, (performance.now() - t0) / dur), k = Math.round(n * (1 - Math.pow(1 - p, 3)));
      draw(k); if (p >= 1) clearInterval(aroundTimer);
    }, 30);
  }

  /* nothing within the radius / in the city: say where the wine is and offer to widen */
  function missedHTML(m) {
    let h = '';
    if (m.city) {
      h += `<p class="empty">${esc(fmt(T.noneInCity, { c: cityName(state.city) }))} ${esc(fmt(T.elsewhere, { n: m.city.toLocaleString(NUM) }))}</p>`
        + `<p><button type="button" class="ghost small" data-widen="city">${esc(T.allCitiesBtn)}</button></p>`;
    } else if (m.radius) {
      const r = radiusKm();
      h += `<p class="empty">${esc(fmt(T.noneInRadius, { r: radiusTxt(r) }))}`;
      if (m.nearest) h += ' ' + esc(fmt(T.nearestAt, { d: kmTxt(m.nearest.d), c: cityName(m.nearest.city) }));
      h += '</p><p class="widen">';
      const next = m.nearest ? RADII.find((x) => x > r && x >= m.nearest.d) : null;
      if (next) h += `<button type="button" class="ghost small" data-widen="${next}">${esc(fmt(T.widenTo, { r: radiusTxt(next) }))}</button> `;
      h += `<button type="button" class="ghost small" data-widen="all">${esc(fmt(T.widenTo, { r: DV.everywhere }))}</button></p>`;
    }
    return h;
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
      const n = res.n;
      $('#count').textContent = n ? fmt(res.venues.size === 1 ? T.result1 : T.results, { n: n.toLocaleString(NUM), v: res.venues.size }) : T.noResults;
      let html = '', left = state.shown;
      if (!n) html = missedHTML(res.missed) || `<p class="empty">${T.noResultsLong}</p>`;
      res.groups.forEach((g) => {
        if (left <= 0) return;
        if (g.title) html += `<div class="group-title">${esc(g.title)}</div>`;
        for (const h of g.hits) { if (left-- <= 0) break; html += card(h); }
      });
      if (n > state.shown) html += `<p style="text-align:center"><button class="ghost" id="more">${T.more}</button></p>`;
      out.innerHTML = html;
      initHours(out);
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
      const label = hit.min != null ? fmt(T.from, { p: money(hit.min, v.currency) }) : fmt(T.nWines, { n: hit.n });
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
    $('#filterBtn').onclick = $('#filterBtn2').onclick = () => { syncArea(); fsheet.showModal(); };
    for (const id of ['annata', 'maxPrice', 'priced']) $('#' + id).onchange = (e) => { state[id] = e.target.value; state.shown = 40; render(); };
    // city and radius are one "where" choice: the last one touched wins
    const syncArea = () => { $('#city').value = state.city; $('#radius').value = state.radius; saveArea(); };
    $('#city').onchange = (e) => {
      state.city = e.target.value; state.cityAuto = false;
      const b = state.city && CITIES[state.city].bounds, r = radiusKm();
      if (b && r != null) {                       // a city beyond the radius: drop the radius
        const m = boundsCentre(b);
        if (km(state.pos.lat, state.pos.lon, m[0], m[1]) > r) state.radius = 'all';
      }
      syncArea(); state.shown = 40; render();
    };
    $('#radius').onchange = (e) => { state.radius = e.target.value; state.city = ''; state.cityAuto = false; syncArea(); state.shown = 40; render(); };
    $('#sort').onchange = (e) => { state.sort = e.target.value; render(); };
    const resetArea = () => { state.radius = DEF_RADIUS; state.cityAuto = true; state.city = (state.pos && detectCity(state.pos)) || ''; syncArea(); };
    $('#reset').onclick = () => {
      for (const id of ['annata', 'maxPrice', 'priced']) { state[id] = ''; $('#' + id).value = ''; }
      resetArea();
      state.types = new Set(ALL_TYPES); saveTypes(state.types); syncTypeChips(); render();
    };
    const widen = (w) => {
      if (w === 'city') { state.city = ''; state.cityAuto = false; } else { state.radius = w; }
      syncArea(); state.shown = 40; render();
    };
    $('#results').addEventListener('click', (e) => { const b = e.target.closest('[data-widen]'); if (b) widen(b.dataset.widen); });
    $('#active').onclick = (e) => {
      const b = e.target.closest('[data-k]'); if (!b) return;
      const k = b.dataset.k;
      if (k === 'types') { state.types = new Set(ALL_TYPES); saveTypes(state.types); syncTypeChips(); }
      else if (k === 'city') { state.city = ''; state.cityAuto = false; syncArea(); }
      else if (k === 'radius') { state.radius = 'all'; syncArea(); }
      else { state[k] = ''; $('#' + k).value = ''; }
      render();
    };
    // venue type: several at once, at least one always on, remembered for later searches
    function syncTypeChips() { document.querySelectorAll('#typeChips .tchip').forEach((c) => c.setAttribute('aria-pressed', state.types.has(c.dataset.type))); }
    syncTypeChips();
    $('#typeChips').onclick = (e) => {
      const c = e.target.closest('.tchip'); if (!c) return;
      const ty = c.dataset.type;
      if (state.types.has(ty)) { if (state.types.size > 1) state.types.delete(ty); } else state.types.add(ty);
      saveTypes(state.types); syncTypeChips(); state.shown = 40; render();
    };
    document.querySelectorAll('.tabs button').forEach((b) => b.onclick = () => { state.view = b.dataset.view; render(); });
    onPos = () => {
      for (const r of ROWS) {
        const pt = venuePoint(DATA.venues[r.v]);
        r.d = state.pos && pt ? km(state.pos.lat, state.pos.lon, pt[0], pt[1]) : null;
      }
      syncArea();
      render();
    };
    initPos();
    fetch(DV.root + 'data/index.json').then((r) => r.json()).then((d) => {
      DATA = d;
      const years = new Set();
      ROWS = d.rows.map((a) => {
        const r = { v: a[0], w: a[1], p: a[2], y: a[3], f: a[4], pb: a[5], pg: a[6], x: a[7], wid: a[8], pt: a[9] == null ? null : a[9], d: null };
        if (r.pb === 0) r.pb = null;
        const ps = [r.pb, r.pt].filter((x) => x != null && x > 0);
        r.low = ps.length ? Math.min(...ps) : null;                    // in the venue's currency
        r.eur = r.low == null ? null : r.low * (EUR_PER[d.venues[r.v].currency || 'EUR'] || 1);
        r.wstr = norm(r.w + ' ' + (r.x || '')); r.wwords = r.wstr.split(' ');
        r.str = r.wstr + ' ' + norm(r.p); r.words = r.str.split(' ');
        if (r.y) years.add(r.y);
        return r;
      });
      $('#annata').innerHTML = $('#annata').options[0].outerHTML + [...years].sort((a, b) => b - a).map((y) => `<option>${y}</option>`).join('');
      if (state.annata) $('#annata').value = state.annata;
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
