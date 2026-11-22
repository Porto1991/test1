/* Dovino – client-side search over data/index.json (no account, no backend).
   window.DV = {lang, root, home, aroundKm, radiusKm, everywhere, cities, t} is set by each page.

   data/index.json rows: [venue, wine, producer, vintage, ml, price bottle (in sala), price glass, extra text, wine id,
                          price take-away?]  (the 10th column is present only when the list gives a take-away price) */
(function () {
  'use strict';
  const $ = (s) => document.querySelector(s);
  const DV = window.DV || { lang: 'it', root: '', home: '', aroundKm: 10, radiusKm: 50, t: {} };
  const T = DV.t;
  const IT = DV.lang === 'it';
  const fmt = (s, o) => String(s).replace(/\{(\w+)\}/g, (m, k) => (o[k] != null ? o[k] : m));
  const EXAMPLES = ['Barolo', 'Brunello', 'Sassicaia', 'Franciacorta', 'Etna Rosso', 'Chablis', 'Mascarello', 'Champagne', 'Amarone'];
  const STOP = new Set(['di', 'del', 'della', 'dei', 'delle', 'd', 'la', 'il', 'le', 'lo', 'i', 'e', 'a', 'da', 'doc', 'docg', 'igt', 'igp', 'aoc', 'vino', 'vini', 'wine', 'the', 'of']);
  const NUM = IT ? 'it-IT' : 'en-GB';
  const ALL_TYPES = ['enoteca', 'wine bar', 'ristorante'];
  const RADII = [5, 10, 25, 50, 100];
  const DEF_RADIUS = String(DV.radiusKm || 50);
  const EUR_PER = { EUR: 1, DKK: 0.134 };          // rough rates: only to order prices in different currencies
  const CITIES = DV.cities || {};
  const PIN_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"><path d="M12 21s-6.5-6.2-6.5-11a6.5 6.5 0 0 1 13 0c0 4.8-6.5 11-6.5 11z"/><circle cx="12" cy="10" r="2.2"/></svg>';

  /* filters stay on for the next searches (Paolo 22/11, «Restano attivi anche per le ricerche successive») */
  function loadTypes() { try { const t = JSON.parse(localStorage.getItem('dovino.types')); if (Array.isArray(t) && t.length) return new Set(t); } catch (e) { /* ignore */ } return new Set(ALL_TYPES); }
  function saveTypes(t) { try { localStorage.setItem('dovino.types', JSON.stringify([...t])); } catch (e) { /* ignore */ } }
  function loadArea() { try { return JSON.parse(sessionStorage.getItem('dovino.area')) || {}; } catch (e) { return {}; } }
  function saveArea() {
    try { sessionStorage.setItem('dovino.area', JSON.stringify({ radius: state.radius, city: state.city, cityAuto: state.cityAuto, annata: state.annata, maxPrice: state.maxPrice })); } catch (e) { /* ignore */ }
  }
  const area = loadArea();
  const state = {
    q: '', pos: null, sort: 'dist', view: 'list', shown: 30, types: loadTypes(),
    annata: area.annata || '', maxPrice: area.maxPrice || '',
    radius: area.radius || DEF_RADIUS,                       // km, or 'all' (Paolo 22/11, 11)
    city: area.city && CITIES[area.city] ? area.city : '',    // city chosen in the filters (Paolo 22/11, 13)
    cityAuto: area.cityAuto !== false,                       // true: the city shown is the user's, and the radius decides
  };
  let DATA = null, ROWS = [], map = null, onPos = () => {};

  const norm = (s) => (s || '').toLowerCase().normalize('NFD').replace(/[̀-ͯ]/g, '').replace(/[^a-z0-9]+/g, ' ').trim();
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  /* price in the venue's currency, as on the mockup: "45 €", "7,50 €" (it), "€45" (en), "450 kr" */
  const money = (n, cur) => {
    let v = Number.isInteger(n) ? String(n) : n.toFixed(2);
    if (IT) v = v.replace('.', ',');
    cur = cur || 'EUR';
    if (cur === 'EUR') return IT ? v + ' €' : '€' + v;
    return (cur === 'DKK' || cur === 'SEK' || cur === 'NOK') ? v + ' kr' : cur + ' ' + v;
  };
  const fmtName = (ml) => !ml ? '' : ml < 1000 ? String(ml / 10).replace('.', ',') + ' cl' : (ml === 1500 ? 'Magnum ' : '') + String(ml / 1000).replace('.', ',') + ' l';
  const nice = (s) => (s && (s === s.toUpperCase() || s === s.toLowerCase())) ? s.toLowerCase().replace(/(^|[\s\-'’(«"“])([a-zà-ú])/g, (m, a, b) => a + b.toUpperCase()) : s;
  const km = (a, b, c, d) => { const R = 6371, r = Math.PI / 180, x = Math.sin((c - a) * r / 2) ** 2 + Math.cos(a * r) * Math.cos(c * r) * Math.sin((d - b) * r / 2) ** 2; return 2 * R * Math.asin(Math.sqrt(x)); };
  const kmTxt = (k) => k < 1 ? Math.round(k * 100) * 10 + ' m' : (k < 100 ? k.toFixed(1) : String(Math.round(k))).replace('.', IT ? ',' : '.') + ' km';
  const typeLine = (v) => [T.types && T.types[v.type], v.type === 'ristorante' ? T.takeaway : ''].filter(Boolean).join(' · ');
  const cityName = (c) => (CITIES[c] && CITIES[c].name) || c;
  const radiusTxt = (r) => r === 'all' ? DV.everywhere : fmt(T.kmShort, { n: r });
  const boundsCentre = (b) => [(b[0][0] + b[1][0]) / 2, (b[0][1] + b[1][1]) / 2];
  const mapsHref = (v) => 'https://www.google.com/maps/search/?api=1&query=' + encodeURIComponent(v.name + ', ' + v.address);
  const mapLink = (v) => v.address ? `<a class="maplink" href="${esc(mapsHref(v))}" target="_blank" rel="noopener">${PIN_SVG}${esc(v.address)}</a>` : '';
  /* where a venue is: its own point, else the centre of its city (never "0 km away") */
  function venuePoint(v) {
    if (v.lat != null && v.lon != null) return [v.lat, v.lon];
    const b = CITIES[v.city] && CITIES[v.city].bounds;
    return b ? boundsCentre(b) : null;
  }

  /* ---------- opening hours (Paolo 22/11, 12): OSM syntax -> "Lun–sab 10–24, dom 18–24" ---------- */
  const OSM_DAYS = ['Mo', 'Tu', 'We', 'Th', 'Fr', 'Sa', 'Su'];
  function dayTxt(d) {
    const i = OSM_DAYS.indexOf(d);
    if (i >= 0) return T.days[i];
    if (d === 'PH') return T.holidays;
    return null;
  }
  const hhmm = (t, end) => {                         // "10:00" -> "10", "09:30" -> "9:30", "00:00" at the end -> "24"
    const m = t.match(/^(\d{1,2}):(\d\d)(\+?)$/); if (!m) return t;
    let h = +m[1]; if (end && h === 0 && m[2] === '00') h = 24;
    return h + (m[2] === '00' ? '' : ':' + m[2]) + m[3];
  };
  const timeTxt = (rest) => rest.split(/\s*,\s*/).map((span) => {
    const [a, b] = span.split(/\s*-\s*/); return b ? hhmm(a) + '–' + hhmm(b, true) : hhmm(a);
  }).join(' e ');
  function hoursLine(oh) {
    oh = (oh || '').trim();
    if (!oh) return null;
    if (oh === '24/7') return T.always;
    const out = [];
    // "Tu-Sa 09:00-19:30, Mo 15:30-19:30": a comma after a time also starts a new rule
    for (let rule of oh.replace(/(\d)\s*,\s*(?=(?:Mo|Tu|We|Th|Fr|Sa|Su|PH)\b)/g, '$1;').split(';')) {
      rule = rule.trim(); if (!rule) continue;
      const m = rule.match(/^((?:(?:Mo|Tu|We|Th|Fr|Sa|Su|PH)(?:\s*-\s*(?:Mo|Tu|We|Th|Fr|Sa|Su))?\s*,?\s*)+)\s*(.*)$/);
      let days, rest;
      if (m) { days = m[1].trim().replace(/,$/, ''); rest = m[2].trim(); } else { days = ''; rest = rule; }
      if (rest && !/^(off|closed|\d{1,2}:\d\d\s*-\s*\d{1,2}:\d\d(\+)?(\s*,\s*\d{1,2}:\d\d\s*-\s*\d{1,2}:\d\d(\+)?)*)$/i.test(rest)) return oh;
      if (days === 'Mo-Su') days = '';
      const dTxt = days ? days.split(/\s*,\s*/).map((part) => part.split(/\s*-\s*/).map(dayTxt).join('–')).join(', ') : T.everyDay.toLowerCase();
      if (/null/.test(dTxt)) return oh;
      const tTxt = !rest ? '' : /^(off|closed)$/i.test(rest) ? T.closed : timeTxt(rest).replace(/ e /g, IT ? ' e ' : ' and ');
      out.push((dTxt + ' ' + tTxt).trim());
    }
    if (!out.length) return null;
    const s = out.join(', ');
    return s.charAt(0).toUpperCase() + s.slice(1);
  }
  function initHours(root) {
    (root || document).querySelectorAll('.hrs-box:not([data-ok])').forEach((b) => {
      b.dataset.ok = '1';
      const line = hoursLine(b.dataset.hours);
      b.textContent = line || T.hoursNd;
    });
  }
  // the (i) opens the days and hours inline, under the name; one open at a time
  document.addEventListener('click', (e) => {
    const btn = e.target.closest('.ibtn'); if (!btn) return;
    e.preventDefault(); e.stopPropagation();
    const box = btn.closest('.ven, .venue-head, .vres').querySelector('.hrs-box'); if (!box) return;
    const open = box.hidden;
    document.querySelectorAll('.hrs-box:not([hidden])').forEach((x) => { x.hidden = true; });
    document.querySelectorAll('.ibtn[aria-expanded=true]').forEach((x) => x.setAttribute('aria-expanded', 'false'));
    box.hidden = !open; btn.setAttribute('aria-expanded', String(open));
  });

  /* ---------- sheets, language choice, company details, check date ---------- */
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
    // «Carta controllata ieri, 214 vini»
    document.querySelectorAll('.checked[data-date]').forEach((el) => {
      const d = el.dataset.date; if (!d) return;
      const t0 = new Date(); t0.setHours(0, 0, 0, 0);
      const days = Math.round((t0 - new Date(d + 'T00:00:00')) / 864e5);
      const when = days <= 0 ? T.today : days === 1 ? T.yesterday : fmt(T.onDate, { d: d.slice(8, 10) + '/' + d.slice(5, 7) + '/' + d.slice(0, 4) });
      el.textContent = fmt(T.checkedLine, { d: when, n: Number(el.dataset.n).toLocaleString(NUM) });
    });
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
  /* the city filter in force: one the user picked; while it follows the position, the radius decides instead */
  const cityFilter = () => (state.cityAuto ? '' : state.city);
  /* the city shown in the selectors */
  const shownCity = () => (state.cityAuto ? (state.pos && detectCity(state.pos)) || '' : state.city);
  /* city the maps open on: the chosen one, else where the user is, else the nearest */
  function userCity() {
    if (cityFilter()) return cityFilter();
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
  const radiusKm = () => (state.pos && state.radius !== 'all' ? +state.radius : null);
  /* a venue is in the area: the city picked in the filters, else within the radius of the position */
  function inArea(v, d) {
    const cf = cityFilter();
    if (cf) return v.city === cf;
    const rad = radiusKm();
    return rad == null || (d != null && d <= rad);
  }

  /* ---------- position sheet «Dove sei?» (Paolo 22/11, 11 15) ---------- */
  function loadPos() { try { return JSON.parse(sessionStorage.getItem('dovino.pos')); } catch (e) { return null; } }
  function savePos(p) { try { p ? sessionStorage.setItem('dovino.pos', JSON.stringify(p)) : sessionStorage.removeItem('dovino.pos'); } catch (e) { /* private mode */ } }
  const posName = (p) => (p.label === 'me' ? T.yourPos : p.label);
  function setPos(p) {
    state.pos = p; savePos(p);
    $('#posLabel').textContent = p ? (p.label === 'me' ? T.nearMe : fmt(T.near, { x: p.label.split(',')[0] })) : T.posNotSet;
    $('#posBtn').textContent = p ? T.change : T.set;
    saveArea();
    onPos();
  }
  /* suggestions as on Google Maps: Photon (Komoot, OpenStreetMap data), biased towards where the user is,
     Italy and Denmark only; Nominatim if Photon does not answer */
  const photonLabel = (f) => {
    const p = f.properties || {};
    const street = p.street ? [p.street, p.housenumber].filter(Boolean).join(' ') : '';
    const main = p.type === 'house' && street ? (p.name && !p.housenumber ? p.name + ', ' + street : street) : (p.name || street);
    const place = [p.postcode, p.city || p.town || p.village || p.county].filter(Boolean).join(' ');
    return { main, place, city: p.city || p.town || p.village || p.county || '' };
  };
  function initPos() {
    const sheet = $('#posSheet'), msg = $('#addrMsg'), geo = $('#geo'), inp = $('#addr'), list = $('#addrList'), rsel = $('#posRadius');
    let pending = null;
    const open = () => {
      msg.textContent = ''; pending = null;
      inp.value = state.pos && state.pos.label !== 'me' ? state.pos.label : '';
      rsel.value = state.radius;
      sheet.showModal();
    };
    $('#posBtn').onclick = open;
    document.addEventListener('click', (e) => { if (e.target.closest('[data-pos]')) { e.preventDefault(); open(); } });
    const apply = (p) => {
      const r = rsel.value;
      if (r !== state.radius || p) { state.radius = r; state.cityAuto = true; state.city = ''; }
      sheet.close();
      if (p) setPos(p); else { saveArea(); onPos(); }
    };
    geo.onclick = () => {
      if (!navigator.geolocation) { msg.textContent = T.geoNo; return; }
      geo.textContent = T.detecting;
      navigator.geolocation.getCurrentPosition(
        (p) => { geo.textContent = T.useMine; apply({ label: 'me', lat: p.coords.latitude, lon: p.coords.longitude }); },
        () => { geo.textContent = T.useMine; msg.textContent = T.geoFail; },
        { enableHighAccuracy: true, timeout: 8000 });
    };

    const cache = new Map();
    let timer = null, ctrl = null, items = [], idx = -1, seq = 0;
    const bias = () => {
      const p = state.pos || (Object.keys(CITIES)[0] && CITIES[Object.keys(CITIES)[0]].bounds ? (() => { const m = boundsCentre(CITIES[Object.keys(CITIES)[0]].bounds); return { lat: m[0], lon: m[1] }; })() : null);
      return p ? `&lat=${p.lat.toFixed(4)}&lon=${p.lon.toFixed(4)}` : '';
    };
    const photon = (q, limit, extra) => {
      extra = extra || '';
      const key = 'p|' + limit + '|' + extra + '|' + q;
      if (cache.has(key)) return Promise.resolve(cache.get(key));
      if (ctrl) ctrl.abort();
      ctrl = window.AbortController ? new AbortController() : null;
      const u = 'https://photon.komoot.io/api/?limit=' + (limit + 4) + bias() + extra + '&q=' + encodeURIComponent(q);
      return fetch(u, ctrl ? { signal: ctrl.signal } : {}).then((r) => { if (!r.ok) throw new Error(r.status); return r.json(); }).then((j) => {
        const seen = new Set(), res = [];
        for (const f of j.features || []) {
          const cc = (f.properties || {}).countrycode;
          if (cc && cc !== 'IT' && cc !== 'DK') continue;
          const l = photonLabel(f), k = l.main + '|' + l.place;
          if (!l.main || seen.has(k)) continue;
          if (extra && !((f.properties || {}).housenumber && !(f.properties || {}).name)) continue;   // street numbers only
          seen.add(k);
          res.push({ main: l.main, place: l.place, city: l.city, lat: f.geometry.coordinates[1], lon: f.geometry.coordinates[0] });
          if (res.length >= limit) break;
        }
        cache.set(key, res); return res;
      });
    };
    const nominatim = (q) => fetch('https://nominatim.openstreetmap.org/search?format=jsonv2&addressdetails=1&countrycodes=it,dk&limit=1&accept-language='
      + DV.lang + '&q=' + encodeURIComponent(q)).then((r) => r.json()).then((res) => res.map((x) => {
      const a = x.address || {};
      return { main: [a.road || a.pedestrian || a.square || x.name, a.house_number].filter(Boolean).join(' ') || x.display_name.split(',')[0],
        place: [a.postcode, a.city || a.town || a.village].filter(Boolean).join(' '), city: a.city || a.town || a.village || '', lat: +x.lat, lon: +x.lon };
    }));
    /* "Via Moscova 18": street numbers first (Photon's house layer), then streets and places */
    const photonAll = (q, limit) => {
      if (!/\d\w*$/.test(q)) return photon(q, limit);
      return photon(q, limit, '&layer=house').catch(() => []).then((houses) => (houses.length >= limit ? houses : photon(q, limit).then((more) => {
        const seen = new Set(houses.map((h) => h.main + '|' + h.place));
        return houses.concat(more.filter((m) => !seen.has(m.main + '|' + m.place))).slice(0, limit);
      })));
    };
    const lookup = (q, limit) => photonAll(q, limit).catch((e) => { if (e && e.name === 'AbortError') throw e; return nominatim(q); });
    const close = () => { list.hidden = true; list.innerHTML = ''; items = []; idx = -1; inp.setAttribute('aria-expanded', 'false'); inp.removeAttribute('aria-activedescendant'); };
    const highlight = (i) => {
      idx = i;
      list.querySelectorAll('li').forEach((li, k) => li.setAttribute('aria-selected', k === i));
      if (i >= 0) inp.setAttribute('aria-activedescendant', 'addrOpt' + i); else inp.removeAttribute('aria-activedescendant');
    };
    const labelOf = (it) => it.main + (it.city ? ', ' + it.city : '');
    const choose = (it) => {
      close(); msg.textContent = '';
      pending = { label: labelOf(it), lat: it.lat, lon: it.lon };
      inp.value = pending.label;
    };
    /* the part already typed in bold, as on Google Maps */
    const bolded = (s, typed) => {
      const a = norm(s), b = norm(typed);
      if (b && a.startsWith(b)) {
        let i = 0, n = 0;                        // walk the original string until b.length normalised chars are covered
        while (i < s.length && norm(s.slice(0, i + 1)).length <= b.length) i++;
        n = i;
        return `<b>${esc(s.slice(0, n))}</b>${esc(s.slice(n))}`;
      }
      return `<b>${esc(s)}</b>`;
    };
    const suggest = () => {
      const my = ++seq, typed = inp.value.trim();
      if (typed.length < 3) { close(); return; }
      lookup(typed, 5).then((res) => {
        if (my !== seq) return;                       // the user kept typing
        items = res || [];
        if (!items.length) { close(); return; }
        list.innerHTML = items.map((r, i) => `<li id="addrOpt${i}" role="option" aria-selected="false" data-i="${i}">${PIN_SVG}<span>${bolded(r.main, typed)}${r.place ? ', ' + esc(r.place) : ''}</span></li>`).join('');
        list.hidden = false; inp.setAttribute('aria-expanded', 'true'); idx = -1;
      }).catch(() => { /* aborted or offline: no suggestions */ });
    };
    inp.addEventListener('input', () => { pending = null; clearTimeout(timer); timer = setTimeout(suggest, 250); });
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
    $('#addrForm').onsubmit = (ev) => {
      ev.preventDefault();
      clearTimeout(timer);
      if (!list.hidden && idx >= 0) { choose(items[idx]); }
      if (pending) { apply(pending); return; }
      const typed = inp.value.trim();
      if (!typed || (state.pos && typed === state.pos.label)) { apply(null); return; }
      msg.textContent = T.searching;
      lookup(typed, 1).then((res) => {
        if (!res.length) { msg.textContent = T.addrNotFound; return; }
        msg.textContent = '';
        apply({ label: labelOf(res[0]), lat: res[0].lat, lon: res[0].lon });
      }).catch(() => { msg.textContent = T.addrNotFound; });
    };
    setPos(loadPos());
  }

  /* ---------- map locked to a city (Paolo 22/11, 4): maxBounds on the comune, viscosity 1, minZoom 11 ---------- */
  const TILES = 'https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png';
  const TILE_ATTR = '&copy; OpenStreetMap';
  function cityMap(el) {
    const m = L.map(el, { scrollWheelZoom: false, minZoom: 11, maxBoundsViscosity: 1 });
    L.tileLayer(TILES, { maxZoom: 19, attribution: TILE_ATTR }).addTo(m);
    const badge = L.control({ position: 'topright' });
    badge.onAdd = () => { const d = L.DomUtil.create('div', 'mapbadge'); m._badge = d; return d; };
    badge.addTo(m);
    m._layer = L.layerGroup().addTo(m);
    el = m.getContainer(); el._dvMap = m;           // reachable for tests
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
  const meMarker = (lat, lon) => L.marker([lat, lon], { icon: L.divIcon({ className: '', html: '<span class="me-dot"></span>', iconSize: [34, 34] }), title: T.you, interactive: false, keyboard: false, zIndexOffset: -100 });

  /* ---------- enoteche.html «Locali vicino a te»: by distance, city, list or map ---------- */
  function initVenues() {
    const box = $('#venues'), items = [...box.children], vsel = $('#vcity');
    let vmap = null;
    onPos = () => {
      const p = state.pos;
      if (vsel) vsel.value = shownCity();
      items.forEach((a) => {
        const lat = parseFloat(a.dataset.lat), lon = parseFloat(a.dataset.lon);
        const pt = !isNaN(lat) ? [lat, lon] : venuePoint({ city: a.dataset.city });
        a._d = p && pt ? km(p.lat, p.lon, pt[0], pt[1]) : null;
        a.querySelector('.dist').textContent = a._d == null ? '' : kmTxt(a._d);
        a.hidden = !inArea({ city: a.dataset.city }, a._d);
      });
      if (p) items.slice().sort((a, b) => (a._d == null) - (b._d == null) || (a._d - b._d) || 0).forEach((a) => box.appendChild(a));
      if (vmap && !$('#vmap').hidden) drawVenuesMap();
    };
    if (vsel) vsel.onchange = () => {
      const auto = state.pos && vsel.value === ((detectCity(state.pos)) || '');
      state.cityAuto = !!auto; state.city = auto ? '' : vsel.value;
      saveArea(); onPos();
    };
    function drawVenuesMap() {
      if (!window.L) return;
      if (!vmap) vmap = cityMap('vmap');
      const city = cityFilter() || userCity(), pts = [];
      vmap._layer.clearLayers();
      if (state.pos && inBounds(city, state.pos.lat, state.pos.lon)) meMarker(state.pos.lat, state.pos.lon).addTo(vmap._layer);
      items.forEach((a) => {
        const lat = parseFloat(a.dataset.lat), lon = parseFloat(a.dataset.lon);
        if (isNaN(lat) || a.dataset.city !== city) return;
        const name = a.querySelector('.vn b').textContent, link = a.querySelector('.vn a').getAttribute('href');
        const addr = a.querySelector('.maplink');
        const wb = a.dataset.type === 'wine bar';
        L.marker([lat, lon], { icon: L.divIcon({ className: '', html: `<span class="dot${wb ? ' wb' : ''}"></span>`, iconSize: [18, 18] }), title: name })
          .bindPopup(`<b>${esc(name)}</b><br><span class="pop-t">${esc(a.dataset.typeName || '')}</span>${addr ? '<br>' + addr.outerHTML : ''}<br><a href="${link}">${T.openCarta}</a>`)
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
    if (!state.pos) $('#posBtn').click();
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

  /* Order (Paolo 22/11, 10): one row per venue. Distance: the venue nearest the user first;
     price: the venue with the cheapest bottle first (lowest price in sala / da asporto, in euro). No price last. */
  const cmpNull = (x, y) => (x == null) - (y == null) || (x == null ? 0 : x - y);
  const byDistance = (a, b) => cmpNull(a.d, b.d) || cmpNull(a.eur, b.eur);
  const byPrice = (a, b) => cmpNull(a.eur, b.eur) || cmpNull(a.d, b.d);

  function search() {
    const { toks, year } = parseQuery(state.q);
    const wantYear = state.annata ? +state.annata : year;
    // the vintage alone is a filter, not a search: wait for the user to type a wine (Paolo 22/11, 14)
    if (!toks.length) return { list: [], n: 0, empty: true };
    const maxP = state.maxPrice ? +state.maxPrice : null, cf = cityFilter(), rad = cf ? null : radiusKm();
    const seen = new Set();
    let hits = [];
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
      if (cf && v.city !== cf) { missed.city++; continue; }
      if (rad != null && (r.d == null || r.d > rad)) {
        missed.radius++;
        if (r.d != null && (!missed.nearest || r.d < missed.nearest.d)) missed.nearest = { d: r.d, city: v.city };
        continue;
      }
      const key = r.v + '|' + r.wid + '|' + r.y + '|' + r.f + '|' + r.pb + '|' + r.pt;
      if (seen.has(key)) continue;
      seen.add(key);
      hits.push({ r, tier: inWine ? 0 : 1 });
    }
    // "Barolo": Barolo wines, not every wine of "Marchesi di Barolo" (those only when no wine is called so)
    if (hits.some((h) => h.tier === 0)) hits = hits.filter((h) => h.tier === 0);
    let noVintage = false;
    if (wantYear) {
      const exact = hits.filter((h) => h.r.y === wantYear);
      if (exact.length) hits = exact; else noVintage = hits.length > 0;
    }
    const byV = new Map();
    for (const h of hits) {
      let g = byV.get(h.r.v);
      if (!g) { g = { i: h.r.v, v: DATA.venues[h.r.v], d: h.r.d, hits: [], low: null, eur: null }; byV.set(h.r.v, g); }
      g.hits.push(h);
      if (h.r.eur != null && (g.eur == null || h.r.eur < g.eur)) { g.eur = h.r.eur; g.low = h.r.low; }
    }
    const list = [...byV.values()];
    list.sort(state.sort === 'dist' && state.pos ? byDistance : byPrice);
    list.forEach((g) => g.hits.sort((a, b) => cmpNull(a.r.eur, b.r.eur)));
    return { list, n: hits.length, missed, noVintage, wantYear, empty: false };
  }

  function priceHTML(r, cur) {
    if (r.pb != null) return `<div class="price">${money(r.pb, cur)}${r.pt != null ? `<small>${T.asporto} ${money(r.pt, cur)}</small>` : ''}</div>`;
    if (r.pt != null) return `<div class="price"><small class="only">${T.asporto}</small>${money(r.pt, cur)}</div>`;
    return `<div class="price nd">${T.priceNd}</div>`;
  }
  /* what the user typed, as it reads in «14 Barolo in carta» */
  const qLabel = () => { const q = state.q.trim().replace(/\s+/g, ' '); return q === q.toLowerCase() ? nice(q) : q; };
  function inCartaTxt(g) {
    const n = g.hits.length, q = qLabel();
    const prices = new Set(g.hits.map((h) => h.r.low).filter((x) => x != null));
    if (g.low == null) return fmt(T.inCarta, { n, q });
    return fmt(prices.size > 1 ? T.inCartaFrom : T.inCartaAt, { n, q, p: money(g.low, g.v.currency) });
  }
  function venueRow(g, k) {
    const v = g.v;
    return `<details class="vres" data-k="${k}"><summary><div class="vr-main"><b class="vr-name">${esc(v.name)}</b>`
      + `<span class="vt">${esc(typeLine(v))}</span><span class="vr-n">${esc(inCartaTxt(g))}</span>${mapLink(v)}</div>`
      + `<em class="dist">${g.d != null ? kmTxt(g.d) : ''}</em></summary><div class="vr-wines"></div></details>`;
  }
  /* tapping a venue opens the wines it has that match, cheapest first, and a link to its carta */
  function venueWines(g) {
    const v = g.v, max = 25;
    let h = g.hits.slice(0, max).map(({ r }) => {
      const sub = [nice(r.p), r.y || T.nv, fmtName(r.f)].filter(Boolean).join(', ');
      return `<div class="wr"><div class="wn"><b>${esc(nice(r.w))}</b><span>${esc(sub)}</span></div>${priceHTML(r, v.currency)}</div>`;
    }).join('');
    const link = `carta/${v.id}.html?w=${encodeURIComponent(state.q.trim())}`;
    h += `<p class="vr-foot"><span class="meta">${fmt(T.checked, { d: (v.checked || '').slice(8, 10) + '/' + (v.checked || '').slice(5, 7) + '/' + (v.checked || '').slice(0, 4) })}</span>`
      + `<a class="btn ghost small" href="${link}">${g.hits.length > max ? esc(fmt(T.allInCarta, { n: g.hits.length })) : T.openCarta}</a></p>`;
    return h;
  }

  /* active filters stay visible on the home as labels (only those the user changed); one tap removes them */
  function renderActive() {
    const labels = [];
    if (cityFilter()) labels.push(['city', cityName(cityFilter())]);
    if (state.pos && !cityFilter() && state.radius !== DEF_RADIUS) labels.push(['radius', state.radius === 'all' ? DV.everywhere : fmt(T.radiusChip, { n: state.radius })]);
    if (state.annata) labels.push(['annata', T.vintage + ' ' + state.annata]);
    if (state.maxPrice) labels.push(['maxPrice', fmt(T.upTo, { p: state.maxPrice })]);
    if (state.types.size < ALL_TYPES.length) labels.push(['types', [...state.types].map((x) => T.types[x]).join(' · ')]);
    $('#active').innerHTML = labels.map(([k, t]) => `<button type="button" class="chip on" data-k="${k}" aria-label="${esc(T.removeFilter + ': ' + t)}">${esc(t)} <span aria-hidden="true">×</span></button>`).join('');
    document.querySelectorAll('#filterBtn,#filterBtn2').forEach((b) => b.classList.toggle('has', labels.length > 0));
    $('#filterBtn2').textContent = labels.length ? fmt(T.filtersN, { n: labels.length }) : T.filters;
  }

  /* «8 locali e 4.353 vini intorno a te» (Paolo 22/11, 1): the same area the search uses, with a short count-up */
  let aroundTimer = null, aroundKey = '';
  function renderAround(hasQuery) {
    const el = $('#around');
    if (hasQuery || !ROWS.length) { el.hidden = true; return; }
    let n = 0; const vs = new Set(), okV = new Map();
    const allTypes = state.types.size === ALL_TYPES.length;
    for (const r of ROWS) {
      let ok = okV.get(r.v);
      if (ok === undefined) {
        const v = DATA.venues[r.v];
        ok = (allTypes || state.types.has(v.type || 'enoteca')) && inArea(v, r.d);
        okV.set(r.v, ok);
      }
      if (ok) { n++; vs.add(r.v); }
    }
    const nv = vs.size, tpl = state.pos ? (n === 1 ? T.around1 : T.around) : T.aroundAll;
    el.hidden = false;
    const key = nv + '|' + n + '|' + tpl;
    if (key === aroundKey) return;
    aroundKey = key;
    clearInterval(aroundTimer);
    const t0 = performance.now(), dur = 900;
    const draw = (k) => { el.textContent = fmt(tpl, { v: nv.toLocaleString(NUM), n: k.toLocaleString(NUM) }); };
    aroundTimer = setInterval(() => {
      const p = Math.min(1, (performance.now() - t0) / dur), k = Math.round(n * (1 - Math.pow(1 - p, 3)));
      draw(k); if (p >= 1) clearInterval(aroundTimer);
    }, 30);
  }

  /* «Entro 50 km da Via Moscova 18, Milano · Allarga» (Allarga opens the filters) */
  function areaLine() {
    const cf = cityFilter();
    if (cf) return `${esc(fmt(T.inCityLine, { c: cityName(cf) }))} · <button type="button" class="link" data-filters>${T.changeArea}</button>`;
    if (!state.pos) return `${esc(T.noPosLine)} · <button type="button" class="link" data-pos>${T.set}</button>`;
    if (state.radius === 'all') return `${esc(fmt(T.fromX, { x: posName(state.pos) }))} · <button type="button" class="link" data-filters>${T.changeArea}</button>`;
    return `${esc(fmt(T.withinFrom, { r: radiusTxt(state.radius), x: posName(state.pos) }))} · <button type="button" class="link" data-filters>${T.widen}</button>`;
  }

  /* nothing within the radius / in the city: say where the wine is and offer to widen */
  function missedHTML(m) {
    let h = '';
    if (m.city) {
      h += `<p class="empty">${esc(fmt(T.noneInCity, { c: cityName(cityFilter()) }))} ${esc(fmt(T.elsewhere, { n: m.city.toLocaleString(NUM) }))}</p>`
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

  let LAST = null;
  function render() {
    if (!DATA) return;
    const res = search();
    LAST = res;
    const out = $('#results');
    document.body.classList.toggle('has-q', !res.empty);
    $('#bar').hidden = res.empty;
    renderActive();
    renderAround(!res.empty);
    $('#sort').value = state.sort === 'dist' && !state.pos ? 'price' : state.sort;
    $('#sort').querySelector('option[value=dist]').disabled = !state.pos;
    if (res.empty) { out.innerHTML = ''; $('#map').hidden = true; out.hidden = false; }
    else {
      const n = res.n, nv = res.list.length;
      $('#count').textContent = n ? fmt(nv === 1 ? T.result1 : T.results, { n: n.toLocaleString(NUM), v: nv }) : T.noResults;
      $('#areaLine').innerHTML = areaLine();
      let html = '';
      if (!n) html = missedHTML(res.missed) || `<p class="empty">${T.noResultsLong}</p>`;
      if (res.noVintage) html += `<p class="group-title">${esc(fmt(T.noVintage, { y: res.wantYear }))}</p>`;
      html += res.list.slice(0, state.shown).map(venueRow).join('');
      if (nv > state.shown) html += `<p style="text-align:center"><button class="ghost" id="more">${T.moreVenues}</button></p>`;
      out.innerHTML = html;
      const more = $('#more'); if (more) more.onclick = () => { state.shown += 30; render(); };
      out.hidden = state.view !== 'list';
      $('#map').hidden = state.view !== 'map';
      document.querySelectorAll('#tabs button').forEach((b) => b.setAttribute('aria-pressed', b.dataset.view === state.view));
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
    if (c && inBounds(city, c[0], c[1])) meMarker(c[0], c[1]).addTo(map._layer);
    for (const g of res.list) {
      const v = g.v;
      if (v.lat == null || v.city !== city) continue;
      const tl = typeLine(v);
      L.marker([v.lat, v.lon], { icon: L.divIcon({ className: '', html: `<span class="dot${v.type === 'wine bar' ? ' wb' : ''}"></span>`, iconSize: [18, 18] }), title: v.name })
        .bindPopup(`<b>${esc(v.name)}</b>${tl ? '<br><span class="pop-t">' + esc(tl) + '</span>' : ''}${v.address ? '<br>' + mapLink(v) : ''}`
          + `<br>${esc(inCartaTxt(g))}${g.d != null ? ' · ' + kmTxt(g.d) : ''}<br><a href="carta/${v.id}.html?w=${encodeURIComponent(state.q.trim())}">${T.openCarta}</a>`)
        .addTo(map._layer);
      pts.push([v.lat, v.lon]);
    }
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
    const run = () => { state.q = inp.value; state.shown = 30; render(); };
    inp.oninput = () => { clearTimeout(t); t = setTimeout(run, 160); };
    $('#form').onsubmit = (e) => { e.preventDefault(); clearTimeout(t); run(); inp.blur(); };
    const openFilters = () => { syncArea(); fsheet.showModal(); };
    $('#filterBtn').onclick = $('#filterBtn2').onclick = openFilters;
    document.addEventListener('click', (e) => { if (e.target.closest('[data-filters]')) openFilters(); });
    for (const id of ['annata', 'maxPrice']) $('#' + id).onchange = (e) => { state[id] = e.target.value; saveArea(); state.shown = 30; render(); };
    const syncArea = () => { $('#city').value = shownCity(); $('#radius').value = state.radius; $('#annata').value = state.annata; $('#maxPrice').value = state.maxPrice; saveArea(); };
    // city and radius are one "where" choice: the last one touched wins
    $('#city').onchange = (e) => {
      const v = e.target.value, auto = state.pos && v === (detectCity(state.pos) || '');
      state.cityAuto = !!auto; state.city = auto ? '' : v;
      syncArea(); state.shown = 30; render();
    };
    $('#radius').onchange = (e) => { state.radius = e.target.value; state.city = ''; state.cityAuto = true; syncArea(); state.shown = 30; render(); };
    $('#sort').onchange = (e) => { state.sort = e.target.value; state.shown = 30; render(); };
    $('#reset').onclick = () => {
      state.annata = ''; state.maxPrice = '';
      state.radius = DEF_RADIUS; state.cityAuto = true; state.city = '';
      state.types = new Set(ALL_TYPES); saveTypes(state.types); syncTypeChips(); syncArea(); render();
    };
    const widen = (w) => {
      if (w === 'city') { state.city = ''; state.cityAuto = true; state.radius = 'all'; } else { state.radius = w; }
      syncArea(); state.shown = 30; render();
    };
    $('#results').addEventListener('click', (e) => { const b = e.target.closest('[data-widen]'); if (b) widen(b.dataset.widen); });
    // a venue opens on tap: its matching wines are drawn the first time
    $('#results').addEventListener('toggle', (e) => {
      const d = e.target;
      if (!d.matches || !d.matches('details.vres') || !d.open || !LAST) return;
      const box = d.querySelector('.vr-wines');
      if (!box.dataset.ok) { box.dataset.ok = '1'; box.innerHTML = venueWines(LAST.list[+d.dataset.k]); }
    }, true);
    $('#active').onclick = (e) => {
      const b = e.target.closest('[data-k]'); if (!b) return;
      const k = b.dataset.k;
      if (k === 'types') { state.types = new Set(ALL_TYPES); saveTypes(state.types); syncTypeChips(); }
      else if (k === 'city') { state.city = ''; state.cityAuto = true; }
      else if (k === 'radius') { state.radius = DEF_RADIUS; }
      else { state[k] = ''; }
      syncArea(); render();
    };
    // venue type: several at once, at least one always on, remembered for later searches
    function syncTypeChips() { document.querySelectorAll('#typeChips .tchip').forEach((c) => c.setAttribute('aria-pressed', state.types.has(c.dataset.type))); }
    syncTypeChips();
    $('#typeChips').onclick = (e) => {
      const c = e.target.closest('.tchip'); if (!c) return;
      const ty = c.dataset.type;
      if (state.types.has(ty)) { if (state.types.size > 1) state.types.delete(ty); } else state.types.add(ty);
      saveTypes(state.types); syncTypeChips(); state.shown = 30; render();
    };
    document.querySelectorAll('#tabs button').forEach((b) => b.onclick = () => { state.view = b.dataset.view; render(); });
    onPos = () => {
      for (const r of ROWS) r.d = null;
      if (state.pos && DATA) {
        const dv = DATA.venues.map((v) => { const pt = venuePoint(v); return pt ? km(state.pos.lat, state.pos.lon, pt[0], pt[1]) : null; });
        for (const r of ROWS) r.d = dv[r.v];
      }
      if (DATA) syncArea();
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
