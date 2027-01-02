/* Dovino – client-side search over data/index.json (no account, no backend).
   window.DV = {lang, root, home, aroundKm, radiusKm, everywhere, cities, t} is set by each page.

   data/index.json rows: [venue, wine, producer, vintage, ml, price bottle (in sala), price glass, extra text, wine id,
                          price take-away?, [wine, producer] as printed?]  (the last two only when present: the take-away
                          price when the list gives it, the printed text when the names were made uniform, point 11) */
(function () {
  'use strict';
  const $ = (s) => document.querySelector(s);
  const DV = window.DV || { lang: 'it', root: '', home: '', aroundKm: 10, radiusKm: 50, t: {} };
  const T = DV.t;
  const IT = DV.lang !== 'en';        // Italian and Spanish: «7,50 €», «1.234»
  const fmt = (s, o) => String(s).replace(/\{(\w+)\}/g, (m, k) => (o[k] != null ? o[k] : m));
  const STOP = new Set(['di', 'del', 'della', 'dei', 'delle', 'd', 'la', 'il', 'le', 'lo', 'i', 'e', 'a', 'da', 'doc', 'docg', 'igt', 'igp', 'aoc', 'vino', 'vini', 'wine', 'the', 'of']);
  const NUM = DV.lang === 'es' ? 'es-ES' : IT ? 'it-IT' : 'en-GB';
  const ALL_TYPES = ['enoteca', 'wine bar', 'ristorante'];
  const RADII = [5, 10, 25, 50, 100];
  const DEF_RADIUS = String(DV.radiusKm || 50);
  const EUR_PER = { EUR: 1, DKK: 0.134, GBP: 1.17, USD: 0.92 };          // rough rates: only to order prices in different currencies
  const CITIES = DV.cities || {};
  const PIN_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"><path d="M12 21s-6.5-6.2-6.5-11a6.5 6.5 0 0 1 13 0c0 4.8-6.5 11-6.5 11z"/><circle cx="12" cy="10" r="2.2"/></svg>';

  /* filters stay on for the next searches (Paolo 22/11, «Restano attivi anche per le ricerche successive») */
  function loadTypes() { try { const t = JSON.parse(localStorage.getItem('dovino.types')); if (Array.isArray(t) && t.length) return new Set(t); } catch (e) { /* ignore */ } return new Set(ALL_TYPES); }
  function saveTypes(t) { try { localStorage.setItem('dovino.types', JSON.stringify([...t])); } catch (e) { /* ignore */ } }
  function loadArea() { try { return JSON.parse(sessionStorage.getItem('dovino.area')) || {}; } catch (e) { return {}; } }
  function saveArea() {
    try { sessionStorage.setItem('dovino.area', JSON.stringify({ radius: state.radius, city: state.city, cityAuto: state.cityAuto, country: state.country, annata: state.annata, maxPrice: state.maxPrice })); } catch (e) { /* ignore */ }
  }
  const area = loadArea();
  const state = {
    q: '', pos: null, sort: 'dist', view: 'list', shown: 50, types: loadTypes(), wine: null,
    annata: area.annata || '', maxPrice: area.maxPrice || '',
    radius: area.radius || DEF_RADIUS,                       // km, or 'all' (Paolo 22/11, 11)
    city: area.city && CITIES[area.city] ? area.city : '',    // city chosen in the filters (Paolo 22/11, 13)
    cityAuto: area.cityAuto !== false,                       // true: the city shown is the user's, and the radius decides
    country: area.country == null || (area.country !== '' && !(DV.countries || {})[area.country]) ? null : area.country,   // null: the user's
  };
  let DATA = null, ROWS = [], BY_WINE = new Map(), map = null, onPos = () => {};
  /* the rows come one city at a time (data/c/<city>.json): ROWS[i] by global row number, LIVE = the rows loaded */
  let LIVE = [], VD = [], WN = new Set(), LOADING = null;
  const SHARD = new Map(), YEARS = new Set();
  const allLoaded = () => { for (const s of SHARD.values()) if (!s.done) return false; return true; };
  function addRows(d) {
    const ven = DATA.venues;
    d.rows.forEach((a, k) => {
      const i = d.o + k;
      const r = { i, v: a[0], w: a[1], p: a[2], y: a[3], f: a[4], pb: a[5], pg: a[6], x: a[7], wid: a[8], pt: a[9] == null ? null : a[9], o: a[10] || null, c: d.cat[k], d: null };
      if (!(r.pb > 0)) r.pb = null;                                  // a price of 0 € counts as missing (Paolo, second round, 10)
      if (!(r.pt > 0)) r.pt = null;
      const ps = [r.pb, r.pt].filter((x) => x != null);
      r.low = ps.length ? Math.min(...ps) : null;                    // in the venue's currency
      r.eur = r.low == null ? null : r.low * (EUR_PER[ven[r.v].currency || 'EUR'] || 1);
      if (!BY_WINE.has(r.wid)) BY_WINE.set(r.wid, []);
      BY_WINE.get(r.wid).push(r);
      // searched as printed: a producer moved out of the wine name still counts as part of the name
      r.wstr = norm((r.o ? r.o[0] + ' ' : '') + r.w + ' ' + (r.x || '')); r.wwords = r.wstr.split(' ');
      r.str = r.wstr + ' ' + norm(r.p + (r.o && r.o[1] ? ' ' + r.o[1] : '')); r.words = r.str.split(' ');
      if (r.y) YEARS.add(r.y);
      r.d = VD[r.v] != null ? VD[r.v] : null;
      ROWS[i] = r; LIVE.push(r);
    });
    PH.q = null;                                                     // «… di Montalcino» is read again with the new wines
  }
  /* the cities the search needs: the one named or picked, else those within the radius, else all */
  function needCities() {
    const c = (state.q && phrase(state.q).city) || cityFilter();
    if (c) return [c];
    const rad = radiusKm(), co = countryFilter();
    const s = new Set();
    DATA.venues.forEach((v, k) => { if ((!co || ccOf(v.city) === co) && (rad == null || (VD[k] != null && VD[k] <= rad + 2))) s.add(v.city); });
    return [...s];
  }
  /* true when the rows needed are there; else loads them (a few files at a time, each small) and renders again */
  function ensure() {
    const need = needCities().map((c) => SHARD.get(c)).filter((s) => s && !s.done);
    if (state.wine != null && !ROWS[state.wine]) {
      for (const s of SHARD.values()) if (!s.done && state.wine >= s.o && state.wine < s.o + s.n) need.push(s);
    }
    if (!need.length) return true;
    if (!LOADING) {
      const queue = need.slice();
      const one = () => {
        const s = queue.shift(); if (!s) return Promise.resolve();
        if (!s.p) s.p = fetch(DV.root + 'data/c/' + s.f + '.json').then((r) => { if (!r.ok) throw new Error(r.status); return r.json(); })
          .then((d) => { addRows(d); s.done = true; }).catch((e) => { s.p = null; throw e; });
        return s.p.then(one);
      };
      LOADING = Promise.all([one(), one(), one(), one()]).then(() => {
        LOADING = null;
        const sel = $('#annata'); if (sel) { const cur = sel.value; sel.innerHTML = sel.options[0].outerHTML + [...YEARS].sort((a, b) => b - a).map((y) => `<option>${y}</option>`).join(''); sel.value = cur; }
        render();
      }, () => { LOADING = null; $('#results').innerHTML = `<p class="empty">${T.loadErr}</p>`; });
    }
    return false;
  }

  const norm = (s) => (s || '').toLowerCase().normalize('NFD').replace(/[̀-ͯ]/g, '').replace(/[^a-z0-9]+/g, ' ').trim();
  /* the wine name shown next to its vintage and producer: without the year when it is the vintage, and without the
     producer when the name starts or ends with it (same as clean_name() in dovino/normalize.py) */
  const nkey = (s) => (s || '').toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/[^a-z0-9]/g, '');
  const LETTER = /[A-Za-zÀ-ÖØ-öø-ÿĀ-ž]/;
  function tidy(s) {
    return s.replace(/\s+/g, ' ').trim().replace(/^(?:[-–—,;:/|·]\s*)+|(?:\s*[-–—,;:/|·])+$/g, '').trim();
  }
  function cleanName(w, p, y) {
    let toks = (w || '').split(/\s+/).filter(Boolean);
    if (y) {
      const i = toks.findIndex((t) => { const m = t.match(/^[(\[]?((?:19|20)\d\d)[)\],;.]?$/); return m && +m[1] === y; });
      if (i >= 0) toks.splice(i, 1);
    }
    const pk = nkey(p);
    if (pk) {
      for (let k = Math.min(6, toks.length - 1); k > 0; k--) {
        if (toks.slice(0, k).map(nkey).join('') === pk && LETTER.test(toks.slice(k).join(' '))) { toks = toks.slice(k); break; }
        if (toks.slice(-k).map(nkey).join('') === pk && LETTER.test(toks.slice(0, -k).join(' '))) { toks = toks.slice(0, -k); break; }
      }
    }
    const s = tidy(toks.join(' ')).replace(/\s+([-–—])\s+(?:[-–—]\s+)+/g, ' $1 ');
    return s || w || '';
  }
  const wineTitle = (r) => { const n = nice(cleanName(r.w, r.p, r.y)); return r.y ? n + ' ' + r.y : n; };
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  /* price in the venue's currency, as on the mockup: "45 €", "7,50 €" (it), "€45" (en), "450 kr" */
  const money = (n, cur) => {
    let v = Number.isInteger(n) ? String(n) : n.toFixed(2);
    if (IT) v = v.replace('.', ',');
    cur = cur || 'EUR';
    if (cur === 'EUR') return IT ? v + ' €' : '€' + v;
    if (cur === 'GBP') return '£' + v;
    if (cur === 'USD') return '$' + v;
    return (cur === 'DKK' || cur === 'SEK' || cur === 'NOK') ? v + ' kr' : cur + ' ' + v;
  };
  const fmtName = (ml) => !ml ? '' : ml < 1000 ? String(ml / 10).replace('.', ',') + ' cl' : (ml === 1500 ? 'Magnum ' : '') + String(ml / 1000).replace('.', ',') + ' l';
  const nice = (s) => (s && (s === s.toUpperCase() || s === s.toLowerCase())) ? s.toLowerCase().replace(/(^|[\s\-'’(«"“])([a-zà-ú])/g, (m, a, b) => a + b.toUpperCase()) : s;
  const km = (a, b, c, d) => { const R = 6371, r = Math.PI / 180, x = Math.sin((c - a) * r / 2) ** 2 + Math.cos(a * r) * Math.cos(c * r) * Math.sin((d - b) * r / 2) ** 2; return 2 * R * Math.asin(Math.sqrt(x)); };
  const kmTxt = (k) => k < 1 ? Math.round(k * 100) * 10 + ' m' : (k < 100 ? k.toFixed(1) : String(Math.round(k))).replace('.', IT ? ',' : '.') + ' km';
  const typeLine = (v) => (T.types && T.types[v.type || 'enoteca']) || '';
  /* each venue type has its colour (Paolo, second round, 4): bordeaux restaurants, gold wine shops, green wine bars */
  const tcls = (ty) => 't-' + (ty || 'enoteca').replace(/\s+/g, '');
  const tdot = (ty) => `<i class="tdot ${tcls(ty)}" aria-hidden="true"></i>`;
  const LEGEND_HTML = () => '<div class="legend">' + ['ristorante', 'enoteca', 'wine bar'].map((k) => `<span>${tdot(k)}${esc(T.typesPl[k])}</span>`).join('')
    + `<span><i class="tdot t-me" aria-hidden="true"></i>${esc(T.you)}</span></div>`;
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
      const tTxt = !rest ? '' : /^(off|closed)$/i.test(rest) ? T.closed : timeTxt(rest).replace(/ e /g, DV.lang === 'es' ? ' y ' : IT ? ' e ' : ' and ');
      out.push((dTxt + ' ' + tTxt).trim());
    }
    if (!out.length) return null;
    const s = out.join(', ');
    return s.charAt(0).toUpperCase() + s.slice(1);
  }
  /* the week as a table, as on Google Maps: "Mo-Fr 10:00-20:00; Sa 10:00-13:00" -> Lunedì 10–20 ... Domenica Chiuso
     (OSM: a day no rule names is closed; a later rule wins for its days). null when the syntax is not understood. */
  function hoursWeek(oh) {
    oh = (oh || '').trim();
    if (!oh) return null;
    const week = new Array(7).fill(null);
    if (oh === '24/7') return week.map(() => T.always);
    let any = false;
    for (let rule of oh.replace(/(\d)\s*,\s*(?=(?:Mo|Tu|We|Th|Fr|Sa|Su|PH)\b)/g, '$1;').split(';')) {
      rule = rule.trim(); if (!rule) continue;
      const m = rule.match(/^((?:(?:Mo|Tu|We|Th|Fr|Sa|Su|PH)(?:\s*-\s*(?:Mo|Tu|We|Th|Fr|Sa|Su))?\s*,?\s*)+)\s*(.*)$/);
      let days, rest;
      if (m) { days = m[1].trim().replace(/,$/, ''); rest = m[2].trim(); } else { days = 'Mo-Su'; rest = rule; }
      if (!/^(off|closed|\d{1,2}:\d\d\s*-\s*\d{1,2}:\d\d(\+)?(\s*,\s*\d{1,2}:\d\d\s*-\s*\d{1,2}:\d\d(\+)?)*)$/i.test(rest)) return null;
      const idx = [];
      for (const part of days.split(/\s*,\s*/)) {
        if (part === 'PH') continue;
        const [a, b] = part.split(/\s*-\s*/).map((d) => OSM_DAYS.indexOf(d));
        if (a < 0 || (b != null && b < 0)) return null;
        if (b == null) idx.push(a); else for (let i = a; ; i = (i + 1) % 7) { idx.push(i); if (i === b) break; }
      }
      const txt = /^(off|closed)$/i.test(rest) ? null : rest.split(/\s*,\s*/).map((x) => x.replace(/\s*-\s*/, '–').replace(/^0(\d)/, '$1')).join(', ');
      idx.forEach((i) => { week[i] = txt; }); any = any || idx.length > 0;
    }
    return any ? week : null;
  }
  function initHours(root) {
    (root || document).querySelectorAll('.hrs:not([data-ok])').forEach((b) => {
      b.dataset.ok = '1';
      const oh = b.dataset.hours, week = hoursWeek(oh);
      if (week) {
        b.innerHTML = `<b>${esc(T.hoursTitle)}</b><table>${week.map((t, i) => `<tr><td>${esc(T.dayNames[i])}</td><td>${esc(t || T.closedCap)}</td></tr>`).join('')}</table>`;
      } else {
        const line = hoursLine(oh);
        b.innerHTML = line ? `<b>${esc(T.hoursTitle)}</b><p>${esc(line)}</p>` : '';
      }
      b.hidden = !b.innerHTML;
    });
  }
  // the (i) opens the hours (when known) and «Orari su Google Maps» inline, under the name; one open at a time
  document.addEventListener('click', (e) => {
    const btn = e.target.closest('.ibtn'); if (!btn) return;
    e.preventDefault(); e.stopPropagation();
    const box = btn.closest('.ven, .venue-head').querySelector('.hrs-box'); if (!box) return;
    const open = box.hidden;
    document.querySelectorAll('.hrs-box:not([hidden])').forEach((x) => { x.hidden = true; });
    document.querySelectorAll('.ibtn[aria-expanded=true]').forEach((x) => x.setAttribute('aria-expanded', 'false'));
    box.hidden = !open; btn.setAttribute('aria-expanded', String(open));
  });
  /* "oggi", "ieri", "il 08/12/2026" */
  function whenTxt(d) {
    d = (d || '').slice(0, 10); if (!d) return '';
    const t0 = new Date(); t0.setHours(0, 0, 0, 0);
    const days = Math.round((t0 - new Date(d + 'T00:00:00')) / 864e5);
    return days <= 0 ? T.today : days === 1 ? T.yesterday : fmt(T.onDate, { d: d.slice(8, 10) + '/' + d.slice(5, 7) + '/' + d.slice(0, 4) });
  }

  /* ---------- sheets, language choice, company details, check date ---------- */
  function initChrome() {
    document.querySelectorAll('dialog.sheet').forEach((d) => {
      d.addEventListener('click', (e) => { if (e.target === d || e.target.closest('[data-close]')) d.close(); });
    });
    const co = $('#coBtn'); if (co) co.onclick = () => $('#coSheet').showModal();
    document.querySelectorAll('[data-lang]').forEach((a) => a.addEventListener('click', () => {
      const l = a.dataset.lang;
      for (const o of ['it', 'en', 'es']) if (o !== l) document.cookie = `dv_${o}=; max-age=0; path=/`;
      document.cookie = `dv_${l}=1; max-age=31536000; path=/; SameSite=Lax`;
    }));
    // «Carta controllata ieri, 214 vini»
    document.querySelectorAll('.checked[data-date]').forEach((el) => {
      const d = el.dataset.date; if (!d) return;
      el.textContent = fmt(T.checkedLine, { d: whenTxt(d), n: Number(el.dataset.n).toLocaleString(NUM) });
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
  /* «Stato» before «Città» (Paolo 29/12): null follows the user's position, '' is every country */
  const ccOf = (c) => (CITIES[c] && CITIES[c].cc) || 'IT';
  const autoCountry = () => { const c = shownCity() || (state.pos ? userCity() : ''); return c ? ccOf(c) : ''; };
  const shownCountry = () => (state.country == null ? autoCountry() : state.country);
  const countryFilter = shownCountry;       // the country shown is the one in force
  /* the city menu shows only the cities of the country chosen (rebuilt: iPhones ignore hidden options) */
  function fillCities(sel, cc) {
    if (!sel) return;
    if (!sel._all) sel._all = [...sel.options].slice(1).map((o) => [o.value, o.textContent, o.dataset.cc]);
    const key = cc || '*'; if (sel._cc === key) return; sel._cc = key;
    const cur = sel.value;
    sel.innerHTML = sel.options[0].outerHTML + sel._all.filter((x) => !cc || x[2] === cc)
      .map((x) => `<option value="${esc(x[0])}" data-cc="${x[2]}">${esc(x[1])}</option>`).join('');
    sel.value = cur;
  }
  /* a new country: the city goes back to «Tutte le città» unless it is in that country */
  function pickCountry(v) {
    state.country = v === autoCountry() && state.cityAuto ? null : v;
    if (v && shownCity() && ccOf(shownCity()) !== v) { state.city = ''; state.cityAuto = false; }
    if (v === '') { state.city = ''; state.cityAuto = false; }
  }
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
    const co = countryFilter();
    if (co && ccOf(v.city) !== co) return false;
    const cf = cityFilter();
    if (cf) return v.city === cf;
    const rad = radiusKm();
    return rad == null || (d != null && d <= rad);
  }

  /* ---------- position sheet «Dove sei?» (Paolo, second round, 9) ----------
     The position is kept in localStorage, so the sheet does not come back while it is set. */
  function loadPos() {
    for (const st of ['localStorage', 'sessionStorage']) {
      try { const p = JSON.parse(window[st].getItem('dovino.pos')); if (p && typeof p.lat === 'number') return p; } catch (e) { /* blocked */ }
    }
    return null;
  }
  function savePos(p) {
    try { p ? localStorage.setItem('dovino.pos', JSON.stringify(p)) : localStorage.removeItem('dovino.pos'); } catch (e) { /* private mode */ }
    try { p ? sessionStorage.setItem('dovino.pos', JSON.stringify(p)) : sessionStorage.removeItem('dovino.pos'); } catch (e) { /* private mode */ }
  }
  const posName = (p) => (p.label === 'me' ? T.yourPos : p.label);
  function setPos(p) {
    state.pos = p; savePos(p);
    $('#posLabel').textContent = p ? (p.label === 'me' ? T.nearMe : fmt(T.near, { x: p.label.split(',')[0] })) : T.posNotSet;
    $('#posBtn').textContent = p ? T.change : T.set;
    saveArea();
    onPos();
  }
  /* suggestions as on Google Maps: Photon (Komoot, OpenStreetMap data), biased towards where the user is,
     Italy, Denmark and Spain only; Nominatim if Photon does not answer */
  const photonLabel = (f) => {
    const p = f.properties || {};
    const street = p.street ? [p.street, p.housenumber].filter(Boolean).join(' ') : '';
    const main = p.type === 'house' && street ? (p.name && !p.housenumber ? p.name + ', ' + street : street) : (p.name || street);
    const place = [p.postcode, p.city || p.town || p.village || p.county].filter(Boolean).join(' ');
    return { main, place, city: p.city || p.town || p.village || p.county || '' };
  };
  let openPos = () => {};
  function initPos(first) {
    const sheet = $('#posSheet'), msg = $('#addrMsg'), geo = $('#geo'), geoTxt = $('#geo span'), inp = $('#addr'), list = $('#addrList');
    let pending = null;
    openPos = (asked) => {
      msg.textContent = ''; pending = null;
      inp.value = state.pos && state.pos.label !== 'me' ? state.pos.label : '';
      $('#posX').hidden = !!asked;                     // on opening the site: no ×, the sheet asks first
      if (!sheet.open) sheet.showModal();
      if (!asked) setTimeout(() => inp.focus(), 50);
    };
    $('#posBtn').onclick = () => openPos(false);
    document.addEventListener('click', (e) => { if (e.target.closest('[data-pos]')) { e.preventDefault(); openPos(false); } });
    // closed without a position: do not ask again in this visit (it asks again on the next one)
    sheet.addEventListener('close', () => { if (!state.pos) { try { sessionStorage.setItem('dovino.asked', '1'); } catch (e) { /* ignore */ } } });
    const apply = (p) => {
      state.cityAuto = true; state.city = '';
      sheet.close();
      setPos(p);
    };
    geo.onclick = () => {
      if (!navigator.geolocation) { msg.textContent = T.geoNo; return; }
      geoTxt.textContent = T.detecting; msg.textContent = '';
      navigator.geolocation.getCurrentPosition(
        (p) => { geoTxt.textContent = T.useMine; apply({ label: 'me', lat: p.coords.latitude, lon: p.coords.longitude }); },
        () => { geoTxt.textContent = T.useMine; msg.textContent = T.geoFail; inp.focus(); },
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
          if (cc && !['IT', 'DK', 'ES', 'GB', 'FR', 'US', 'NL', 'AT'].includes(cc)) continue;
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
    const nominatim = (q) => fetch('https://nominatim.openstreetmap.org/search?format=jsonv2&addressdetails=1&countrycodes=it,dk,es,gb,fr,us,nl,at&limit=1&accept-language='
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
    const choose = (it) => {                          // a suggestion sets the position at once
      close(); msg.textContent = '';
      pending = { label: labelOf(it), lat: it.lat, lon: it.lon };
      inp.value = pending.label;
      apply(pending);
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
      if (!list.hidden && idx >= 0) { choose(items[idx]); return; }
      if (pending) { apply(pending); return; }
      const typed = inp.value.trim();
      if (!typed) return;
      if (state.pos && typed === state.pos.label) { sheet.close(); return; }
      msg.textContent = T.searching;
      lookup(typed, 1).then((res) => {
        if (!res.length) { msg.textContent = T.addrNotFound; return; }
        msg.textContent = '';
        apply({ label: labelOf(res[0]), lat: res[0].lat, lon: res[0].lon });
      }).catch(() => { msg.textContent = T.addrNotFound; });
    };
    setPos(loadPos());
    let asked = false;
    try { asked = !!sessionStorage.getItem('dovino.asked'); } catch (e) { /* ignore */ }
    if (first && !state.pos && !asked) openPos(true);       // first of all, where are you?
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
  const meMarker = (lat, lon) => L.marker([lat, lon], { icon: L.divIcon({ className: '', html: '<span class="me-dot"></span>', iconSize: [30, 30] }), title: T.you, interactive: false, keyboard: false, zIndexOffset: -100 });

  /* ---------- enoteche.html «Locali vicino a te»: by distance, city, type of venue, list or map ---------- */
  function initVenues() {
    const box = $('#venues'), items = [...box.children], vsel = $('#vcity'), chips = $('#vtypes'), hint = $('#vhint');
    const vrad = $('#vradius'), vco = $('#vcountry');
    /* Paolo 29/12: «Stato», «Città» and «Distanza» (50 km from the city chosen, «Ovunque» with «Tutte le città») */
    const allMode = () => !vsel || vsel.value === '';
    const types = new Set(ALL_TYPES);                  // all on at the start, at least one stays on (Paolo, second round, 1)
    let vmap = null, radTouched = false, lastCity = null;
    const isMap = () => !$('#vmapBox').hidden;
    /* distances are measured from the city chosen (from the user when inside it), else from the user */
    const origin = () => {
      const p = state.pos;
      if (allMode()) return p ? [p.lat, p.lon] : null;
      if (p && inBounds(vsel.value, p.lat, p.lon)) return [p.lat, p.lon];
      return venuePoint({ city: vsel.value });
    };
    onPos = () => {
      const count = {};
      if (vco) { vco.value = shownCountry(); fillCities(vsel, shownCountry()); }
      if (vsel) vsel.value = shownCity();
      const all = allMode();
      if (vrad && !radTouched && lastCity !== vsel.value) vrad.value = all ? 'all' : DEF_RADIUS;   // a new city: back to 50 km
      lastCity = vsel.value;
      const o = origin(), co = countryFilter() || (all ? '' : ccOf(vsel.value));
      if (vrad) vrad.disabled = !o;
      const lim = o && vrad && vrad.value !== 'all' ? +vrad.value : null;
      items.forEach((a) => {
        const lat = parseFloat(a.dataset.lat), lon = parseFloat(a.dataset.lon);
        const pt = !isNaN(lat) ? [lat, lon] : venuePoint({ city: a.dataset.city });
        a._d = o && pt ? km(o[0], o[1], pt[0], pt[1]) : null;
        a.querySelector('.dist').textContent = a._d == null ? '' : kmTxt(a._d);
        let here = !co || ccOf(a.dataset.city) === co;
        if (here && lim != null) here = a._d != null && a._d <= lim;
        else if (here && !all && !o) here = a.dataset.city === vsel.value;
        if (here) count[a.dataset.type] = (count[a.dataset.type] || 0) + 1;
        a.hidden = !here || !types.has(a.dataset.type);
      });
      chips.querySelectorAll('.tchip').forEach((c) => {
        c.setAttribute('aria-pressed', types.has(c.dataset.type));
        const n = c.querySelector('[data-n]'); if (n) n.textContent = count[c.dataset.type] || 0;
      });
      if (o) items.slice().sort((a, b) => (a._d == null) - (b._d == null) || (a._d - b._d) || 0).forEach((a) => box.appendChild(a));
      if (vmap && isMap()) drawVenuesMap();
    };
    chips.onclick = (e) => {
      const c = e.target.closest('.tchip'); if (!c) return;
      const ty = c.dataset.type;
      if (types.has(ty) && types.size === 1) { hint.textContent = T.typeHint; return; }
      types.has(ty) ? types.delete(ty) : types.add(ty);
      hint.textContent = '';
      onPos();
    };
    if (vco) vco.onchange = () => { pickCountry(vco.value); radTouched = false; saveArea(); onPos(); };
    if (vsel) vsel.onchange = () => {
      const auto = state.pos && vsel.value === ((detectCity(state.pos)) || '');
      state.cityAuto = !!auto; state.city = auto ? '' : vsel.value;
      radTouched = false; saveArea(); onPos();
    };
    if (vrad) vrad.onchange = () => { radTouched = true; onPos(); };
    function drawVenuesMap() {
      if (!window.L) return;
      if (!vmap) vmap = cityMap('vmap');
      const all = allMode(), pts = [];
      vmap._layer.clearLayers();
      if (state.pos) meMarker(state.pos.lat, state.pos.lon).addTo(vmap._layer);
      items.forEach((a) => {
        const lat = parseFloat(a.dataset.lat), lon = parseFloat(a.dataset.lon);
        if (isNaN(lat) || a.hidden) return;
        const name = a.querySelector('.vn b').textContent, link = a.querySelector('.vn a').getAttribute('href');
        const addr = a.querySelector('.maplink');
        L.marker([lat, lon], { icon: L.divIcon({ className: '', html: `<span class="vpin ${tcls(a.dataset.type)}"></span>`, iconSize: [18, 18] }), title: name })
          .bindPopup(`<b>${esc(name)}</b><br><span class="pop-t">${esc(a.dataset.typeName || '')}</span>${addr ? '<br>' + addr.outerHTML : ''}<br><a href="${link}">${T.openCarta}</a>`)
          .addTo(vmap._layer);
        pts.push([lat, lon]);
      });
      vmap.setMaxBounds(null); vmap.setMinZoom(3);
      vmap._badge.textContent = fmt(pts.length === 1 ? T.inAll1 : T.inAll, { n: pts.length });
      const o = origin();
      if (pts.length && (!all || (vrad && vrad.value !== 'all') || countryFilter())) vmap.fitBounds(o ? pts.concat([o]) : pts, { padding: [30, 30], maxZoom: 14 });
      else vmap.fitBounds([[36, -10], [60, 25]]);                // Europe, from Lisbon to Copenhagen
      setTimeout(() => vmap.invalidateSize(), 50);
    }
    document.querySelectorAll('#vtabs button').forEach((b) => b.onclick = () => {
      const m = b.dataset.view === 'map';
      document.querySelectorAll('#vtabs button').forEach((x) => x.setAttribute('aria-pressed', x === b));
      box.hidden = m; $('#vmapBox').hidden = !m;
      if (m) drawVenuesMap();
    });
    initPos(true);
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
  /* 1: the token starts a word; 2: one typo away from a word; 0: no match */
  function tokMatch(t, words, str) {
    if ((' ' + str).includes(' ' + t)) return 1;             // prefix of some word
    if (t.length < 5) return 0;
    for (const w of words) if (Math.abs(w.length - t.length) <= 1 && lev1(t, w)) return 2;
    return 0;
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

  /* Results are wines, not venues (Paolo, second round, 5 and 10): one row per bottle in one venue.
     Distance: the nearest venue first and, in the same venue, the cheapest bottle first, bottles without a price after
     the priced ones. «Prezzo più basso»: the cheapest bottle first, bottles without a price last (after the most
     expensive), then by distance. A price of 0 counts as no price (see ROWS). */
  const cmpNull = (x, y) => (x == null) - (y == null) || (x == null ? 0 : x - y);
  const byDistance = (a, b) => cmpNull(a.d, b.d) || a.r.v - b.r.v || cmpNull(a.r.eur, b.r.eur) || a.r.i - b.r.i;
  const byPrice = (a, b) => cmpNull(a.r.eur, b.r.eur) || cmpNull(a.d, b.d) || a.r.v - b.r.v || a.r.i - b.r.i;

  /* ---------- phrase search (Paolo, 17/12): «bollicine a Roma sotto 50 €» sets wine type, city, venue type and max
     price by itself; the words left are searched as usual. A phrase that is a wine name («Rosso di Montalcino») stays a
     plain search. What was understood shows under the bar, and each part can be removed. ---------- */
  const W = (src) => new RegExp('(?:^|[\\s,;(])(' + src + ')(?=$|[\\s,;.!?)])', 'i');
  const CAT_RX = [   // «vino», «vinos» (Spanish) too
    ['s', W('(?:vin[oi] )?(?:bollicin[ae]|spumant[ei]|sparkling(?: wines?)?|bubbl(?:es|y)|metodo classico|espumos[oa]s?|burbujas)')],
    ['d', W('(?:vin[oi] )?(?:dolc[ei]|passit[oi]|da dessert|da meditazione|dessert wines?|sweet(?: wines?)?|dulces?|generosos?)')],
    ['o', W('(?:vin[oi] )?(?:orange(?: wines?)?|macerat[oi]|naranjas?|vinos? naranja)')],
    ['p', W('(?:vin[oi] )?(?:rosat[oi]|ros[éè]|rosé wines?|rose wines?|rosados?)')],
    ['r', W('(?:vin[oi] )?(?:ross[oi]|reds?(?: wines?)?|tintos?)')],
    ['w', W('(?:vin[oi] )?(?:bianc(?:o|hi)|whites?(?: wines?)?|blancos?)')],
  ];
  const VT_RX = [['enoteca', W('enotec(?:a|he)|wine ?shops?|vinotecas?|tiendas? de vinos?|bodegas? de vinos?')], ['wine bar', W('wine ?bars?|bar(?:es)? de vinos?')], ['ristorante', W('ristorant[ei]|restaurants?|restaurantes?')]];
  const PRICE_RX = [
    W('(?:sotto|meno di|massimo|max\\.?|fino a|entro|non oltre|under|below|less than|up to|at most|max of|por menos de|menos de|hasta|como mucho|máximo)\\s*(?:i|the)?\\s*(?:€|eur|euro|\\$)?\\s*(\\d{1,4})\\s*(?:€|euro|eur|dollars?|dollari|dólares)?'),
    W('[€$]\\s*(\\d{1,4})|(\\d{1,4})\\s*(?:€|euro|eur|dollars?|dollari|dólares)'),
  ];
  const FILLER = new Set(['dove', 'where', 'bere', 'drink', 'trovo', 'trovare', 'find', 'cerco', 'voglio', 'want', 'un', 'una', 'uno',
    'an', 'bottiglia', 'bottiglie', 'bottle', 'bottles', 'per', 'for', 'con', 'with', 'and', 'or', 'o', 'vicino', 'near', 'me',
    'intorno', 'around', 'at', 'in', 'ad', 'to', 'some', 'qualche', 'un\'', 'buon', 'buono', 'buoni', 'good', 'prezzo', 'price',
    'donde', 'dónde', 'beber', 'encontrar', 'busco', 'quiero', 'botella', 'botellas', 'con', 'y', 'cerca', 'de', 'mí', 'en', 'unos', 'unas', 'buen', 'bueno', 'precio']);
  const CITY_ALIAS = { Roma: ['rome'], Copenhagen: ['copenaghen', 'københavn', 'kobenhavn', 'copenhague'], Barcelona: ['barcellona', 'barna'],
    Napoli: ['naples', 'nápoles', 'napoles'], Milano: ['milan', 'milán'], Firenze: ['florence', 'florencia'], Torino: ['turin', 'turín'],
    Venezia: ['venice', 'venecia'], Genova: ['genoa', 'génova'], Bologna: ['bolonia'], London: ['londra', 'londres'], Paris: ['parigi', 'parís'], 'New York': ['nueva york', 'nyc', 'manhattan'],
    Vienna: ['wien', 'viena'], 'San Francisco': ['sf', 'san francisco bay'], 'Den Haag': ['the hague', "l'aia", 'la haya'] };
  const reEsc = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  let cityRx = null;
  const inWineNames = new Map();
  function cityInWines(a) {            // «Barolo», «Montalcino»: towns that are also wine names need «a» / «in» before them
    // «Napoli» in a few producer names is still a city; «Barolo» in thousands of wines is not (counted at build time)
    if (!inWineNames.has(a)) inWineNames.set(a, WN.has(norm(a)));
    return inWineNames.get(a);
  }
  let BIG = null;                      // cities with at least 8 venues: «Madrid» next to a type is the city, «Barolo» stays the wine
  function bigCity(c) {
    if (!BIG) { const n = {}; for (const v of DATA.venues) n[v.city] = (n[v.city] || 0) + 1; BIG = new Set(Object.keys(n).filter((k) => n[k] >= 8)); }
    return BIG.has(c);
  }
  function cityRules() {
    if (cityRx) return cityRx;
    const list = [];
    for (const c of Object.keys(CITIES)) {
      const names = new Set([c, cityName(c), ...(CITY_ALIAS[c] || [])].map((x) => x.toLowerCase()));
      for (const a of names) list.push({ c, a, prep: W('(?:a|ad|in|at|near|vicino a|intorno a|around|di|del|da|en|cerca de)\\s+' + reEsc(a)), bare: W(reEsc(a)) });
    }
    list.sort((x, y) => y.a.length - x.a.length);
    return (cityRx = list);
  }
  const blank = (s, m) => { const i = m.index + m[0].length - m[1].length; return s.slice(0, i) + ' '.repeat(m[1].length) + s.slice(i + m[1].length); };
  const rawOf = (q, m) => { const i = m.index + m[0].length - m[1].length; return q.slice(i, i + m[1].length); };
  const PH = { q: null, p: null };
  function phrase(q) {
    if (PH.q === q) return PH.p;
    let s = q.toLowerCase();
    const parts = [], P = { cat: '', city: '', maxP: null, vtype: '', parts, rest: '' };
    for (const rx of PRICE_RX) {
      const m = rx.exec(s);
      if (m) { const n = +(m[2] || m[3] || m[1].replace(/\D/g, '')); if (n > 0) { P.maxP = n; parts.push({ k: 'maxP', label: fmt(T.upTo, { p: n }), raw: rawOf(q, m) }); s = blank(s, m); break; } }
    }
    for (const [k, rx] of VT_RX) {
      const m = rx.exec(s);
      if (m) { P.vtype = k; parts.push({ k: 'vtype', label: T.types[k], raw: rawOf(q, m) }); s = blank(s, m); break; }
    }
    for (const [k, rx] of CAT_RX) {
      const m = rx.exec(s);
      if (m) { P.cat = k; parts.push({ k: 'cat', label: T.cats[k], raw: rawOf(q, m) }); s = blank(s, m); break; }
    }
    for (const x of cityRules()) {
      let m = x.prep.exec(s);
      // a bare town that is also in many wine names («Madrid», «Barolo») counts only next to a type or a price
      if (!m && (!cityInWines(x.a) || (parts.length && bigCity(x.c)))) m = x.bare.exec(s);
      if (m) { P.city = x.c; parts.push({ k: 'city', label: cityName(x.c), raw: rawOf(q, m) }); s = blank(s, m); break; }
    }
    P.rest = parts.length ? s.split(/\s+/).filter((w) => w && !FILLER.has(w) && !STOP.has(norm(w))).join(' ') : q;
    // the whole phrase is a wine name: plain search («Rosso di Montalcino», «Bianco di Custoza»), unless it is only a type
    if (parts.length && !(parts.length === 1 && P.cat && !norm(P.rest)) && isWineName(q)) { P.parts.length = 0; P.cat = ''; P.city = ''; P.maxP = null; P.vtype = ''; P.rest = q; }
    PH.q = q; PH.p = P;
    return P;
  }
  function isWineName(q) {
    const { toks } = parseQuery(q);
    if (!toks.length) return false;
    let k = 0;                            // a few stray matches («… Giacomo Milano») do not make a wine name
    for (const r of LIVE) if (toks.every((t) => (' ' + r.wstr).includes(' ' + t)) && ++k >= 3) return true;
    return false;
  }

  function search() {
    const P = phrase(state.q), ph = P.parts.length > 0;
    const { toks, year } = parseQuery(P.rest);
    const wantYear = state.annata ? +state.annata : year;
    // the vintage alone is a filter, not a search: wait for the user to type a wine (Paolo 22/11, 14)
    if (!toks.length && !ph) return { list: [], n: 0, nv: 0, empty: true };
    const maxPs = [state.maxPrice ? +state.maxPrice : null, P.maxP].filter((x) => x != null);
    const maxP = maxPs.length ? Math.min(...maxPs) : null, cf = P.city || cityFilter(), co = countryFilter(), rad = cf ? null : radiusKm();
    const cat = P.cat;
    const seen = new Set();
    let hits = [];
    const allTypes = state.types.size === ALL_TYPES.length;
    const missed = { city: 0, radius: 0, nearest: null };
    // typos are forgiven only when nothing matches as typed: "Barolo" does not bring "Brolo di Campofiorin"
    let anyExact = false;
    for (const r of LIVE) {
      const v = DATA.venues[r.v];
      if (!allTypes && !state.types.has(v.type || 'enoteca')) continue;
      if (P.vtype && (v.type || 'enoteca') !== P.vtype) continue;
      if (cat && r.c !== cat) continue;
      let ok = true, inWine = true, typo = false;
      for (const t of toks) {
        const m = tokMatch(t, r.words, r.str);
        if (!m) { ok = false; break; }
        if (m === 2) typo = true;
        if (inWine && !tokMatch(t, r.wwords, r.wstr)) inWine = false;
      }
      if (!ok) continue;
      if (maxP != null && (v.currency || 'EUR') === 'EUR' && (r.low == null || r.low > maxP)) continue;   // max price: euro lists only
      if (typo && anyExact) continue;
      if (!typo && !anyExact) { anyExact = true; hits = hits.filter((h) => !h.typo); }
      if (cf && v.city !== cf) { missed.city++; continue; }
      if (!cf && co && ccOf(v.city) !== co) { missed.city++; continue; }
      if (rad != null && (r.d == null || r.d > rad)) {
        missed.radius++;
        if (r.d != null && (!missed.nearest || r.d < missed.nearest.d)) missed.nearest = { d: r.d, city: v.city };
        continue;
      }
      const key = r.v + '|' + r.wid + '|' + r.y + '|' + r.f + '|' + r.pb + '|' + r.pt;
      if (seen.has(key)) continue;
      seen.add(key);
      hits.push({ r, v, d: r.d, tier: inWine ? 0 : 1, typo });
    }
    // "Barolo": Barolo wines, not every wine of "Marchesi di Barolo" (those only when no wine is called so)
    // ... but a producer ("Mascarello") is kept even when a few wine names carry the word too (Paolo, 10/12): the
    // producer-only bottles are dropped only when the wines named so are at least as many
    const t0 = hits.filter((h) => h.tier === 0).length;
    if (t0 && t0 >= hits.length - t0) hits = hits.filter((h) => h.tier === 0);
    let noVintage = false;
    if (wantYear) {
      const exact = hits.filter((h) => h.r.y === wantYear);
      if (exact.length) hits = exact; else noVintage = hits.length > 0;
    }
    hits.sort(state.sort === 'dist' && state.pos ? byDistance : byPrice);
    // the other cities are not loaded: no count of the wines there, but still the offer to look elsewhere (-1)
    if (!hits.length && !allLoaded()) { if (cf || co) missed.city = missed.city || -1; else if (rad != null) missed.radius = missed.radius || -1; }
    const nv = new Set(hits.map((h) => h.r.v)).size;
    return { list: hits, n: hits.length, nv, missed, noVintage, wantYear, empty: false, P };
  }

  /* bottle price (and the take-away price under it); «prezzo non indicato» when the list gives none */
  function priceHTML(r, cur) {
    if (r.pb != null) return `<span class="wr-price">${money(r.pb, cur)}${r.pt != null ? `<small>${T.asporto} ${money(r.pt, cur)}</small>` : ''}</span>`;
    if (r.pt != null) return `<span class="wr-price"><small class="only">${T.asporto}</small>${money(r.pt, cur)}</span>`;
    return `<span class="wr-price na">${T.priceNd}</span>`;
  }
  /* what the user typed, as it reads in «36 Barolo in 12 locali» */
  const qLabel = () => {
    const P = phrase(state.q);
    const q = (P.parts.length ? P.rest || (P.cat ? T.cats[P.cat] : '') || '' : state.q).trim().replace(/\s+/g, ' ');
    return q === q.toLowerCase() ? nice(q) : q;
  };
  /* one bottle in one venue: wine and vintage, producer, then the venue with its type; price and distance on the right */
  function hitRow(h) {
    const r = h.r, v = h.v;
    return `<li class="wres" data-i="${r.i}"><a href="${esc(wineHref(r.i))}" class="wr-a"><span class="wr-main"><span class="wr-name">${esc(wineTitle(r))}</span>`
      + (r.p ? `<span class="wr-prod">${esc(nice(r.p))}</span>` : '')
      + `<span class="wr-loc">${tdot(v.type)}<b>${esc(v.name)}</b><span class="wr-t">· ${esc(typeLine(v))}</span></span></span>`
      + `<span class="wr-side">${priceHTML(r, v.currency)}<span class="wr-dist">${h.d != null ? kmTxt(h.d) : ''}</span></span></a></li>`;
  }
  const wineHref = (i) => { const u = new URL(location.href); u.searchParams.set('w', i); return u.pathname.split('/').pop() + u.search; };

  /* ---------- the wine card («scheda»): venue, price, distance, the carta, directions; «Lo trovi anche in» ---------- */
  const dirHref = (v) => 'https://www.google.com/maps/dir/?api=1&destination=' + encodeURIComponent(v.name + ', ' + (v.address || cityName(v.city)));
  function printed(r) {
    const w = r.o ? r.o[0] : r.w, p = r.o ? r.o[1] : r.p;
    return p && !nkey(w).includes(nkey(p)) ? w + ' · ' + p : w;
  }
  function wineCard(i) {
    const r = ROWS[i]; if (!r) return '';
    const v = DATA.venues[r.v], cur = v.currency;
    const others = [], seen = new Set();
    for (const x of (BY_WINE.get(r.wid) || [])) {
      if (x.v === r.v) continue;
      const xv = DATA.venues[x.v];
      if (!inArea(xv, x.d)) continue;
      const k = x.v + '|' + x.y + '|' + x.f + '|' + x.pb + '|' + x.pt; if (seen.has(k)) continue; seen.add(k);
      others.push(x);
    }
    others.sort((a, b) => cmpNull(a.d, b.d) || cmpNull(a.eur, b.eur));
    const price = r.pb != null || r.pt != null
      ? `<span class="w-price">${money(r.pb != null ? r.pb : r.pt, cur)} <small>${r.pb != null ? T.perBottle : T.asporto}</small>${r.pb != null && r.pt != null ? `<small class="w-take">${T.asporto} ${money(r.pt, cur)}</small>` : ''}</span>`
      : `<span class="w-price"><small>${T.priceNdCarta}</small></span>`;
    const carta = `carta/${v.id}.html?w=${encodeURIComponent((r.o ? r.o[0] : r.w).replace(/\s*\b(19|20)\d\d\b\s*/g, ' ').trim())}`;
    let h = `<button type="button" class="back" id="wineBack"><svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="m14.5 5-7 7 7 7"/></svg>${esc(fmt(T.back, { q: qLabel() }))}</button>`
      + `<h2 class="w-name">${esc(wineTitle(r))}</h2>${r.p || (r.f && r.f !== 750) ? `<p class="w-prod">${esc([nice(r.p), r.f && r.f !== 750 ? fmtName(r.f) : ''].filter(Boolean).join(' · '))}</p>` : ''}`
      + `<div class="w-box"><div class="w-top">${price}<span class="w-dist">${r.d != null ? kmTxt(r.d) : ''}</span></div>`
      + `<div class="w-loc">${tdot(v.type)}${esc(v.name)}</div>`
      + `<p class="w-meta">${esc(typeLine(v))}${v.address ? ` · <a href="${esc(mapsHref(v))}" target="_blank" rel="noopener">${esc(v.address)}</a>` : ''}</p>`
      + `<p class="raw">${esc(T.printed)} <q>${esc(printed(r))}</q></p>`
      + `<p class="w-note">${esc(fmt(T.wNote, { d: whenTxt(v.checked) }))}</p>`
      + `<div class="w-btns"><a class="p" href="${esc(carta)}">${T.openCarta}</a><a class="s" href="${esc(dirHref(v))}" target="_blank" rel="noopener">${T.directions}</a></div></div>`;
    if (others.length) {
      h += `<h3 class="w-sec">${T.alsoIn}</h3><ol class="hits also">` + others.slice(0, 20).map((x) => {
        const xv = DATA.venues[x.v];
        return `<li class="wres" data-i="${x.i}"><a href="${esc(wineHref(x.i))}" class="wr-a"><span class="wr-main"><span class="wr-name">${esc(xv.name)}</span>`
          + `<span class="wr-loc">${tdot(xv.type)}<span class="wr-t">${esc([typeLine(xv), x.y ? fmt(T.vintageY, { y: x.y }) : '', x.f && x.f !== 750 ? fmtName(x.f) : ''].filter(Boolean).join(' · '))}</span></span></span>`
          + `<span class="wr-side">${priceHTML(x, xv.currency)}<span class="wr-dist">${x.d != null ? kmTxt(x.d) : ''}</span></span></a></li>`;
      }).join('') + '</ol>';
    } else h += `<p class="w-note">${T.noOthers}</p>`;
    return h;
  }

  /* active filters stay visible on the home as labels (only those the user changed); one tap removes them */
  function renderActive() {
    const labels = [];
    if (state.country && !cityFilter()) labels.push(['country', DV.countries[countryFilter()] || countryFilter()]);
    if (cityFilter()) labels.push(['city', cityName(cityFilter())]);
    if (state.pos && !cityFilter() && state.radius !== DEF_RADIUS) labels.push(['radius', state.radius === 'all' ? DV.everywhere : fmt(T.radiusChip, { n: state.radius })]);
    if (state.annata) labels.push(['annata', T.vintage + ' ' + state.annata]);
    if (state.maxPrice) labels.push(['maxPrice', fmt(T.upTo, { p: state.maxPrice })]);
    if (state.types.size < ALL_TYPES.length) labels.push(['types', [...state.types].map((x) => T.types[x]).join(' · ')]);
    $('#active').innerHTML = labels.map(([k, t]) => `<button type="button" class="chip on" data-k="${k}" aria-label="${esc(T.removeFilter + ': ' + t)}">${esc(t)} <span aria-hidden="true">×</span></button>`).join('');
    document.querySelectorAll('#filterBtn,#filterBtn2').forEach((b) => b.classList.toggle('has', labels.length > 0));
    $('#filterBtn2').textContent = labels.length ? fmt(T.filtersN, { n: labels.length }) : T.filters;
  }

  /* «Ho capito: Bollicine × Roma × fino a 50 € ×» under the bar; one tap takes that part out of the phrase */
  function renderUnderstood(res) {
    const el = $('#understood'); if (!el) return;
    const parts = (res.P && res.P.parts) || [];
    el.hidden = !parts.length;
    el.innerHTML = parts.length ? `<span>${esc(T.understood)}:</span>` + parts.map((p, i) => `<button type="button" class="chip on" data-part="${i}" aria-label="${esc(T.removeFilter + ': ' + p.label)}">${esc(p.label)} <span aria-hidden="true">×</span></button>`).join('') : '';
  }

  /* «8 locali e 4.353 vini intorno a te» (Paolo 22/11, 1): the same area the search uses, with a short count-up */
  let aroundTimer = null, aroundKey = '';
  function renderAround(hasQuery) {
    const el = $('#around');
    if (hasQuery || !DATA) { el.hidden = true; return; }
    let n = 0, nv = 0;                    // from the venues alone (v.n = its wines): no rows needed
    const allTypes = state.types.size === ALL_TYPES.length;
    DATA.venues.forEach((v, k) => {
      if ((allTypes || state.types.has(v.type || 'enoteca')) && inArea(v, VD[k])) { n += v.n; nv++; }
    });
    const tpl = state.pos ? (n === 1 ? T.around1 : T.around) : T.aroundAll;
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
    const me = state.pos.label === 'me';               // «Entro 50 km dalla tua posizione» (Paolo, second round, 8)
    if (state.radius === 'all') return `${esc(me ? T.fromMe : fmt(T.fromX, { x: posName(state.pos) }))} · <button type="button" class="link" data-filters>${T.changeArea}</button>`;
    return `${esc(me ? fmt(T.withinMe, { r: radiusTxt(state.radius) }) : fmt(T.withinFrom, { r: radiusTxt(state.radius), x: posName(state.pos) }))} · <button type="button" class="link" data-filters>${T.widen}</button>`;
  }

  /* nothing within the radius / in the city: say where the wine is and offer to widen */
  function missedHTML(m) {
    let h = '';
    if (m.city) {
      h += `<p class="empty">${esc(fmt(T.noneInCity, { c: phrase(state.q).city || cityFilter() ? cityName(phrase(state.q).city || cityFilter()) : (DV.countries || {})[countryFilter()] || '' }))}${m.city > 0 ? ' ' + esc(fmt(T.elsewhere, { n: m.city.toLocaleString(NUM) })) : ''}</p>`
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
    if (!ensure() && (state.q || state.wine != null)) {
      renderAround(true); $('#bar').hidden = true; $('#wine').hidden = true; $('#mapBox').hidden = true;
      const out = $('#results'); out.hidden = false; out.innerHTML = `<p class="empty">${T.loading}</p>`;
      return;
    }
    const res = search();
    LAST = res;
    const out = $('#results');
    document.body.classList.toggle('has-q', !res.empty);
    $('#bar').hidden = res.empty;
    renderActive();
    renderUnderstood(res);
    renderAround(!res.empty);
    $('#sort').value = state.sort === 'dist' && !state.pos ? 'price' : state.sort;
    $('#sort').querySelector('option[value=dist]').disabled = !state.pos;
    const wi = state.wine;
    $('#wine').hidden = wi == null || res.empty;
    if (res.empty) { out.innerHTML = ''; $('#mapBox').hidden = true; out.hidden = false; }
    else if (wi != null) {
      // the wine card replaces the results until «Risultati per …»
      $('#bar').hidden = true; out.hidden = true; $('#mapBox').hidden = true;
      $('#wine').innerHTML = wineCard(wi);
      $('#wineBack').onclick = () => { if (history.state && history.state.dvWine != null && history.length > 1) history.back(); else showWine(null); };
    } else {
      const n = res.n, nv = res.nv;
      $('#count').textContent = n ? fmt(nv === 1 ? T.result1 : T.results, { n: n.toLocaleString(NUM), v: nv.toLocaleString(NUM), q: qLabel() }) : T.noResults;
      $('#areaLine').innerHTML = areaLine();
      let html = '';
      if (!n) html = missedHTML(res.missed) || `<p class="empty">${T.noResultsLong}</p>`;
      if (res.noVintage) html += `<p class="group-title">${esc(fmt(T.noVintage, { y: res.wantYear }))}</p>`;
      if (n) html += '<ol class="hits">' + res.list.slice(0, state.shown).map(hitRow).join('') + '</ol>';
      if (n > state.shown) html += `<p class="more-p"><button class="ghost" id="more">${T.moreWines}</button></p>`;
      out.innerHTML = html;
      const more = $('#more'); if (more) more.onclick = () => { state.shown += 50; render(); };
      out.hidden = state.view !== 'list';
      $('#mapBox').hidden = state.view !== 'map';
      document.querySelectorAll('#tabs button').forEach((b) => b.setAttribute('aria-pressed', b.dataset.view === state.view));
      if (state.view === 'map') drawMap(res);
    }
    const u = new URL(location.href);
    state.q ? u.searchParams.set('q', state.q) : u.searchParams.delete('q');
    wi != null ? u.searchParams.set('w', wi) : u.searchParams.delete('w');
    history.replaceState(history.state, '', u);
  }
  /* open (i) or close (null) a wine card; a new history entry, so the phone's back button returns to the results */
  function showWine(i) {
    state.wine = i;
    if (i != null) {
      const u = new URL(location.href); u.searchParams.set('w', i);
      history.pushState({ dvWine: i }, '', u);
      window.scrollTo(0, 0);
    }
    render();
  }

  /* map of the results: each point is a venue, with the number of wines found there, in the colour of its type */
  function drawMap(res) {
    if (!window.L) return;
    if (!map) map = cityMap('map');
    const city = userCity(), pts = [];
    map._layer.clearLayers();
    const c = state.pos ? [state.pos.lat, state.pos.lon] : null;
    if (c && inBounds(city, c[0], c[1])) meMarker(c[0], c[1]).addTo(map._layer);
    const byV = new Map();
    for (const h of res.list) {
      if (h.v.lat == null || h.v.city !== city) continue;
      if (!byV.has(h.r.v)) byV.set(h.r.v, []);
      byV.get(h.r.v).push(h);
    }
    for (const hs of byV.values()) {
      const v = hs[0].v, d = hs[0].d;
      const top = hs.slice().sort((a, b) => cmpNull(a.r.eur, b.r.eur)).slice(0, 3);
      const all = hs.length > 3
        ? `<a class="go" href="carta/${v.id}.html?w=${encodeURIComponent(state.q.trim())}">${esc(fmt(T.popAll, { n: hs.length, q: qLabel() }))}</a>`
        : `<a class="go" href="carta/${v.id}.html?w=${encodeURIComponent(state.q.trim())}">${T.openCarta}</a>`;
      L.marker([v.lat, v.lon], { icon: L.divIcon({ className: '', html: `<span class="cpin ${tcls(v.type)}">${hs.length}</span>`, iconSize: [0, 0], iconAnchor: [0, 0] }), title: v.name, riseOnHover: true })
        .bindPopup(`<div class="pop"><b>${esc(v.name)}</b><span class="k">${esc(typeLine(v))}${d != null ? ' · ' + kmTxt(d) : ''}</span>`
          + '<ul>' + top.map((h) => `<li><a href="#" data-open="${h.r.i}">${esc(wineTitle(h.r))}</a><span>${h.r.low != null ? money(h.r.low, v.currency) : '–'}</span></li>`).join('') + '</ul>'
          + all + '</div>')
        .addTo(map._layer);
      pts.push([v.lat, v.lon]);
    }
    lockToCity(map, city, pts, pts.length);
  }

  function rotatePlaceholder(inp) {
    // wines and, now and then, a phrase: you can also search with a sentence (Paolo, 17/12)
    const ph = T.exPhrase || [], list = ['Barolo', 'Sassicaia', ph[0], 'Brunello', 'Champagne', ph[1], 'Mascarello', 'Franciacorta'].filter(Boolean);
    let ex = 0;
    inp.placeholder = T.tryWith + ' ' + list[0];
    setInterval(() => { ex = (ex + 1) % list.length; inp.placeholder = T.tryWith + ' ' + list[ex]; }, 2600);
  }

  function initSearch() {
    const inp = $('#q'), fsheet = $('#filterSheet');
    let t;
    rotatePlaceholder(inp);
    const run = () => { state.q = inp.value; state.shown = 50; state.wine = null; render(); };
    inp.oninput = () => { clearTimeout(t); t = setTimeout(run, 160); };
    $('#form').onsubmit = (e) => { e.preventDefault(); clearTimeout(t); run(); inp.blur(); };
    const openFilters = () => { syncArea(); fsheet.showModal(); };
    $('#filterBtn').onclick = $('#filterBtn2').onclick = openFilters;
    document.addEventListener('click', (e) => { if (e.target.closest('[data-filters]')) openFilters(); });
    for (const id of ['annata', 'maxPrice']) $('#' + id).onchange = (e) => { state[id] = e.target.value; saveArea(); state.shown = 50; render(); };
    const syncArea = () => { $('#country').value = shownCountry(); fillCities($('#city'), shownCountry()); $('#city').value = shownCity(); $('#radius').value = state.radius; $('#annata').value = state.annata; $('#maxPrice').value = state.maxPrice; saveArea(); };
    // city and radius are one "where" choice: the last one touched wins
    $('#city').onchange = (e) => {
      const v = e.target.value, auto = state.pos && v === (detectCity(state.pos) || '');
      state.cityAuto = !!auto; state.city = auto ? '' : v;
      syncArea(); state.shown = 50; render();
    };
    $('#radius').onchange = (e) => { state.radius = e.target.value; state.city = ''; state.cityAuto = true; syncArea(); state.shown = 50; render(); };
    $('#country').onchange = (e) => {
      const v = e.target.value;
      pickCountry(v);
      if (v !== autoCountry()) state.radius = 'all';            // another country: the distance from here would leave nothing
      syncArea(); state.shown = 50; render();
    };
    $('#sort').onchange = (e) => { state.sort = e.target.value; state.shown = 50; render(); };
    $('#reset').onclick = () => {
      state.annata = ''; state.maxPrice = '';
      state.radius = DEF_RADIUS; state.cityAuto = true; state.city = ''; state.country = null;
      state.types = new Set(ALL_TYPES); saveTypes(state.types); syncTypeChips(); syncArea(); render();
    };
    const widen = (w) => {
      if (w === 'city') { state.city = ''; state.cityAuto = true; state.country = null; state.radius = 'all'; } else { state.radius = w; }
      syncArea(); state.shown = 50; render();
    };
    $('#results').addEventListener('click', (e) => { const b = e.target.closest('[data-widen]'); if (b) widen(b.dataset.widen); });
    // a wine opens its card (from the list, from «Lo trovi anche in», from a map popup)
    document.addEventListener('click', (e) => {
      const a = e.target.closest('#results .wres a, #wine .wres a, .leaflet-popup [data-open]');
      if (!a || e.ctrlKey || e.metaKey || e.shiftKey) return;
      e.preventDefault();
      if (map) map.closePopup();
      showWine(+(a.dataset.open || a.closest('.wres').dataset.i));
    });
    window.addEventListener('popstate', () => {
      const w = new URL(location.href).searchParams.get('w');
      state.wine = w != null && +w >= 0 && +w < DATA.nrows ? +w : null;
      render();
    });
    $('#understood').onclick = (e) => {
      const b = e.target.closest('[data-part]'); if (!b) return;
      const p = phrase(state.q).parts[+b.dataset.part]; if (!p) return;
      const i = inp.value.toLowerCase().indexOf(p.raw.toLowerCase());
      if (i >= 0) inp.value = (inp.value.slice(0, i) + inp.value.slice(i + p.raw.length)).replace(/\s+/g, ' ').trim();
      run();
    };
    $('#active').onclick = (e) => {
      const b = e.target.closest('[data-k]'); if (!b) return;
      const k = b.dataset.k;
      if (k === 'types') { state.types = new Set(ALL_TYPES); saveTypes(state.types); syncTypeChips(); }
      else if (k === 'city') { state.city = ''; state.cityAuto = true; }
      else if (k === 'country') { state.country = null; state.city = ''; state.cityAuto = true; }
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
      saveTypes(state.types); syncTypeChips(); state.shown = 50; render();
    };
    document.querySelectorAll('#tabs button').forEach((b) => b.onclick = () => { state.view = b.dataset.view; render(); });
    onPos = () => {
      VD = DATA && state.pos ? DATA.venues.map((v) => { const pt = venuePoint(v); return pt ? km(state.pos.lat, state.pos.lon, pt[0], pt[1]) : null; }) : [];
      for (const r of LIVE) r.d = VD[r.v] != null ? VD[r.v] : null;
      if (DATA) syncArea();
      render();
    };
    initPos(true);
    fetch(DV.root + 'data/venues.json').then((r) => r.json()).then((d) => {
      DATA = d;
      WN = new Set(d.wn || []);
      for (const [c, f, o, n] of d.shards) SHARD.set(c, { c, f, o, n, p: null, done: false });
      const u = new URL(location.href);
      state.q = u.searchParams.get('q') || '';
      const w = u.searchParams.get('w');
      state.wine = w != null && +w >= 0 && +w < d.nrows ? +w : null;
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
