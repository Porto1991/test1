"""Importers for batch 17 of Paolo's list of 28/12/2026: Friuli-Venezia Giulia
(Trieste, Udine, Gorizia/Cormòns, Grado, Lignano, Pordenone, Sappada).
Sources are in sources_b17.json (ids ``n<census n>_<slug>``).

Every importer has the usual signature ``fn(venue_id, raw) -> list[WineRow]``
and is registered in ``REGION_IMPORTERS`` under a ``b17_`` name. Sources with
more than one page use the existing ``n26n_pages`` fetcher (list_url =
'url | url | ...', JSON blob {"pages": [...]}) or a ``b17_`` fetcher here;
every request goes through region_extra._pget (robots.txt, >= 1.5 s between
requests, 401/403/429 -> Blocked).

Paolo's per-venue notes (no glasses, spirits, beer, food, half bottles or
duplicate magnums where he says so) are applied in each importer;
pipeline.keep_row removes the rest.
"""
from __future__ import annotations

import html as htmllib
import json
import re

import requests

from .importers import enoweb
from .model import WineRow
from .region_extra import (_blob_pages, _mk, _pages_blob, _pget, _price, _tidy, _upper)
from .roma import ProducerSplitter
from .shops import _format, _is_not_wine, _pdf_text, _section_from_words, _soup, woo_store
from .textutil import clean_space, find_vintage

YEAR = r"(?:19[4-9]\d|20[0-3]\d)"
YEAR_RX = re.compile(rf"(?<!\d){YEAR}(?!\d)")
SHORT_YEAR_RX = re.compile(r"[’'‘]\s?(\d{2})\b")
PRICE_RX = r"(?:\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?|\d+(?:[.,]\d{1,2})?)"
MAGNUM_RX = re.compile(r"(?i)\bmagnum\b|\b1[,.]5\s*l(?:t|itri)?\b|\b1500\s*ml\b")
HALF_RX = re.compile(r"(?i)\b0[,.]375\b|\b375\s*ml\b|\b37[,.]5\s*cl\b|\bmezza\b|\b½\s*bt")
NONALC_RX = re.compile(r"(?i)analcol|0\s*%\s*alc|alcohol.?free|dealcol|zero alcol|kombucha")


def _no_year(s: str) -> str:
    return _tidy(YEAR_RX.sub(" ", s))


def _dedupe_big(rows: list[WineRow], also_half: bool = False) -> list[WineRow]:
    """Drop magnums/large formats (and optionally half bottles) of a wine that is
    also listed in 750 ml (Paolo: 'escludere i magnum, se doppioni')."""
    def key(r: WineRow) -> tuple:
        w = MAGNUM_RX.sub(" ", r.wine)
        w = re.sub(r"(?i)\b(?:doppio magnum|jeroboam|mathusalem|imperiale|astucciat[oa])\b", " ", w)
        return (clean_space(w).lower(), (r.producer or "").lower())
    std = {key(r) for r in rows if r.format_ml == 750}
    out = []
    for r in rows:
        if r.format_ml > 750 and key(r) in std:
            continue
        if also_half and r.format_ml < 750:
            continue
        out.append(r)
    return out


def _section(*texts: str) -> str:
    s = _section_from_words(*texts)
    return "" if s == "Vini" else s


# ==========================================================================
# EnoWeb with unquoted JS keys ({_id:"v.1",Descrizione:[{f:"",v:"x"},],...}):
# the stock importer only quotes keys after a comma. Al Bassotto (Codroipo).
# ==========================================================================
def b17_enoweb(venue_id: str, raw: bytes) -> list[WineRow]:
    html = raw.decode("utf-8", errors="replace")
    i = html.find("_articoli.insert(")
    if i >= 0:
        head, tail = html[:i], html[i:]
        tail = re.sub(r'([\{,])\s*([A-Za-z_]\w*):(?=[\d"\[\{])', r'\1"\2":', tail)
        html = head + tail
    rows = [r for r in enoweb(venue_id, html.encode("utf-8")) if not NONALC_RX.search(r.wine + " " + r.section)]
    for r in rows:
        r.wine = clean_space(re.sub(r"\(\s*\d+\s*%\s*\)", " ", r.wine)) or r.wine
    return rows


# ==========================================================================
# Le Cantine di Secondo (Udine): WooCommerce Store API (woo_store fetcher).
# The producer is the product's short description ('Pitticco'). Only wine
# categories, in stock (Paolo: no spirits, beer, food, sold-out items).
# ==========================================================================
WINE_CAT_RX = re.compile(r"(?i)^vin[oi]\b|bollicine|champagne|franciacorta|metodo classico|prosecco|trento|"
                         r"dolci fermi|dolci frizzanti|vini dolci")


def b17_secondo(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    for p in json.loads(raw)["products"]:
        cats = p.get("categories") or []
        if not p.get("in_stock") or not any(WINE_CAT_RX.search(c) for c in cats):
            continue
        if any(re.search(r"(?i)pack|spirit|birr|accessor|alimentari|calici", c) for c in cats):
            continue
        name = clean_space(htmllib.unescape(p["name"]))
        if _is_not_wine(name) or NONALC_RX.search(name):
            continue
        prod = clean_space(p.get("short") or "")
        prod = prod if prod and len(prod) <= 45 else None
        wine = re.sub(r"(?i)\s*\b(?:astucciat[oa]|in astuccio)\b", "", _no_year(name)) or name
        if prod and wine.lower() != prod.lower():
            w2 = clean_space(re.sub(r"(?i)\b" + re.escape(prod) + r"\b", " ", wine))
            wine = w2 if len(w2) > 2 else wine
        year = ((p.get("attributes") or {}).get("Annata") or [None])[0]
        y = find_vintage(name) or (int(year) if year and year.isdigit() else None)
        price = int(p["price"]) / 100 if p.get("price") else None
        rows.append(_mk(venue_id, _section(" ".join(cats)) or _section(name), wine, prod,
                        f"{name} | {prod} | {', '.join(cats)} | {p.get('price')}", price, year=str(y or ""),
                        fmt=3000 if re.search(r"(?i)jeroboam|doppio magnum", name) else None))
    return _dedupe_big(rows)


# ==========================================================================
# ViniDocFriuli (Udine): WooCommerce Store API, titles 'Producer – Wine'.
# Paolo: no spirits, sweet wines, gift boxes, multi-packs; we also drop
# bag-in-box and sold-out items.
# ==========================================================================
def b17_vinidoc(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    for p in json.loads(raw)["products"]:
        cats = " ".join(p.get("categories") or [])
        if not p.get("in_stock") or not re.search(r"(?i)\bvin[oi]\b|spumant|bollicin|champagne", cats):
            continue
        name = clean_space(htmllib.unescape(p["name"]))
        if re.search(r"(?i)dolc|passit|distillat|grappa|cest|confezion|bag in box|\bbox\b|\b\d+\s*bottiglie|"
                     r"astuccio da|\bx\s?\d\b|\d\s?x\s?\d", cats + " " + name):
            continue
        if _is_not_wine(name):
            continue
        attrs = p.get("attributes") or {}
        prod, wine = None, name
        m = re.match(r"^(.+?)\s+[–—-]\s+(.+)$", name)
        if m:
            prod, wine = m.group(1), m.group(2)
        elif p.get("brands"):
            prod = p["brands"][0]
            wine = clean_space(re.sub(re.escape(prod), " ", name, flags=re.I)) or name
        fmt_txt = " ".join(attrs.get("Formato") or [])
        fmt = 1500 if "magnum" in fmt_txt.lower() else (_format(fmt_txt) if fmt_txt else None)
        wine = re.sub(r"(?i)\s*\b(?:astucciat[oa]|in astuccio)\b", "", wine)
        year = (attrs.get("Annata") or [None])[0]
        price = int(p["price"]) / 100 if p.get("price") else None
        sec = _section(cats.replace("Vino ", ""), name)
        rows.append(_mk(venue_id, sec, _no_year(wine), prod, f"{name} | {cats} | {p.get('price')}", price,
                        year=year or None, fmt=fmt if fmt and fmt != 750 else None))
    return _dedupe_big(rows)


# ==========================================================================
# Enoteca Momorosso (Udine): Shopify products.json (shopify fetcher). The
# title ends with the vendor (= producer); product_type is empty and the tags
# are partly garbage, so the colour comes from the 'ViniRossi'/'ViniBianchi'/
# 'bollicine' tags when present, else from the title. Only available items.
# ==========================================================================
def b17_momorosso(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    for p in json.loads(raw)["products"]:
        title = clean_space(p["title"])
        vendor = clean_space(p.get("vendor") or "")
        tags = [t for t in (p.get("tags") or []) if len(t) < 30 and not t.isdigit()]
        if _is_not_wine(title, " ".join(tags)) or re.search(r"\d{2}\s*°|\bvol\.?\s*\d{2}\b|poitin|\bcl\s?70\b|"
                                                             r"confezion|cassett|\bbox\b", title, re.I):
            continue
        var = [v for v in p.get("variants") or [] if v.get("available")]
        if not var:
            continue
        prod = re.sub(r"(?i)^(?:azienda agricola|az\.? agr\.?|societ[aà] agricola)\s+", "", vendor)
        wine = title
        vt = prod.split()
        for k in range(len(vt), 0, -1):                 # 'Marchesi di Barolo' for 'Cantine Marchesi di Barolo'
            m = re.search(r"\s" + r"\s+".join(map(re.escape, vt[-k:])) + r"\s*$", " " + wine, re.I)
            if m and (k >= 2 or k == len(vt)):
                wine = (" " + wine)[:m.start()]
                break
        wine = re.sub(r"(?i)\s+(?:cantina|cantine|tenuta|azienda agricola)\s*$", "", wine)
        wine = re.sub(r"(?i)\bbt\.?\s*0[,.]75\b", " ", wine)
        tagtxt = " ".join(tags).replace("Vini", " ")
        sec = _section(tagtxt) or _section(re.sub(r"(?i)\bisonzo\b", "", wine))
        price = _price(var[0].get("price"))
        fmt = 1500 if re.search(r"(?i)\bmagnum\b", title) and not re.search(r"(?i)doppia magnum", title) else None
        if re.search(r"(?i)doppia magnum", title):
            fmt = 3000
        rows.append(_mk(venue_id, sec, _no_year(wine), prod or None, f"{title} | {vendor} | {var[0].get('price')}",
                        price, year=str(find_vintage(title) or ""), fmt=fmt))
    return rows


# ==========================================================================
# Enoteca La Dogana (Lignano): the React page reads /api.php?action=get_wines
# (public JSON: name, producer, category, vintage, price = in-house price,
# price_asporto = take-away). robots.txt allows it.
# ==========================================================================
DOGANA_SEC = {"Bianco": "Bianchi", "Rosso": "Rossi", "Rosato": "Rosati", "Champagne": "Champagne",
              "Bollicine": "Bollicine", "Dolce": "Dolci"}


def b17_dogana(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    for w in json.loads(raw):
        if not w.get("visible", 1):
            continue
        name = clean_space(htmllib.unescape(w.get("name") or ""))
        if not name or NONALC_RX.search(name):
            continue
        fmt_txt = (w.get("formato") or "").replace("L", " l")
        fmt = _format(fmt_txt) if fmt_txt else None
        rows.append(_mk(venue_id, DOGANA_SEC.get(w.get("category"), w.get("category") or ""), _no_year(name),
                        w.get("producer"), f"{name} | {w.get('producer')} | {w.get('vintage')} | {w.get('price')}",
                        _price(w.get("price")), year=str(w.get("vintage") or ""), region=w.get("region"),
                        grapes=w.get("grapes"), fmt=fmt if fmt and fmt != 750 else None,
                        takeaway=_price(w.get("price_asporto"))))
    return rows


# ==========================================================================
# Edelweiss Stube (Sappada): the wine list is a JS file of the theme
# (EDEL.wines = [{cat, region, list: [[producer, wine, vintage/format]]}]).
# No prices online. Skipped: 'Dolci & 0%' kombucha/0% block, half bottles,
# house wine in carafe, magnums of a wine also listed in 750 ml.
# ==========================================================================
def b17_edelweiss(venue_id: str, raw: bytes) -> list[WineRow]:
    js = raw.decode("utf-8", errors="replace")
    i = js.find("EDEL.wines")
    if i < 0:
        return []
    js = js[i:]
    js = js[:js.find("];") + 1]
    rows = []
    cat = region = ""
    for m in re.finditer(r"\{\s*cat:\s*(['\"])(.*?)\1,\s*region:\s*(['\"])(.*?)\3|\[\s*(['\"])(.*?)\5\s*,\s*(['\"])(.*?)\7"
                         r"\s*,\s*(['\"])(.*?)\9\s*\]", js):
        if m.group(2) is not None:
            cat, region = m.group(2), m.group(4)
            continue
        prod, wine, extra = (clean_space(re.sub(r"€\s*" + PRICE_RX, " ", g)) for g in (m.group(6), m.group(8), m.group(10)))
        if NONALC_RX.search(region + " " + wine + " " + extra) or re.search(r"(?i)casa", cat):
            continue
        fmt = None
        if re.search(r"(?i)magnum|1,5", extra):
            fmt = 1500
        elif re.search(r"(?i)0,375|ml\s*375|ml\s*500|0,5\b|½", extra):
            continue                                       # half bottles / 50 cl
        sec = {"Bianchi": "Bianchi", "Rossi": "Rossi", "Bollicine": "Bollicine"}.get(cat, "Dolci" if "Dolci" in cat else cat)
        if cat == "Bollicine" and region == "Champagne":
            sec = "Champagne"
        rows.append(_mk(venue_id, sec, wine, prod, f"{cat} | {region} | {prod} | {wine} | {extra}", None,
                        year=(YEAR_RX.search(extra.split("·")[0]) or YEAR_RX.search(wine) or [""])[0], region=region,
                        fmt=fmt))
    return _dedupe_big(rows)


# ==========================================================================
# QOR The Wine Atelier (Cormòns): cards (producer, name + vintage, origin,
# 'Tavolo' and 'Asporto' prices), 24 per page, one listing per type.
# list_url = the carta-vini URL; the fetcher walks type[]=... and follows
# data-list-next. Price = 'Tavolo' (Paolo), take-away kept as takeaway.
# ==========================================================================
QOR_TYPES = {"bianco": "Bianchi", "bollicine": "Bollicine", "dolce": "Dolci", "rosso": "Rossi", "rose": "Rosati",
             "altro": "Altro"}


def b17_qor_fetch(list_url: str) -> bytes:
    base = list_url.split("?")[0].rstrip("/") + "/"
    s = requests.Session()
    pages = []
    for t in QOR_TYPES:
        url = f"{base}?type%5B0%5D={t}"
        for _ in range(30):
            html = _pget(url, s).text
            pages.append({"url": url, "type": t, "html": html})
            m = re.search(r'data-list-next="([^"]+)"', html)
            if not m:
                break
            url = htmllib.unescape(m.group(1))
    return _pages_blob(pages)


def b17_qor(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, seen = [], set()
    for pg in _blob_pages(raw):
        sec = QOR_TYPES.get(pg.get("type", ""), "")
        for card in _soup(pg["html"]).select(".block-wine-list__card"):
            prod = card.select_one(".block-wine-list__producer")
            name = card.select_one(".block-wine-list__name")
            if not name:
                continue
            a = card.select_one("a")
            href = a.get("href") if a else None
            if href in seen:
                continue
            seen.add(href)
            table = card.select_one(".block-wine-list__price--table span:last-child")
            away = card.select_one(".block-wine-list__price--away span:last-child")
            origin = card.select_one(".block-wine-list__origin")
            n = clean_space(name.get_text(" "))
            rows.append(_mk(venue_id, sec, _no_year(n), prod.get_text(" ") if prod else None,
                            f"{n} | {prod.get_text(' ') if prod else ''} | {table.get_text() if table else ''}",
                            _price(table.get_text()) if table else None, year=str(find_vintage(n) or ""),
                            region=clean_space(origin.get_text(" ")) if origin else None,
                            takeaway=_price(away.get_text()) if away else None))
    return rows


# ==========================================================================
# VinArium (Grado): Next.js shop, one page per section (bianchi, rossi,
# naturali, bollicine; the 'box' section is skipped, Paolo). Cards: <h2>
# name (+vintage), <p> 'Producer · Denomination', price, availability.
# ==========================================================================
def b17_vinarium(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, seen = [], set()
    for pg in _blob_pages(raw):
        url = pg.get("url", "")
        sec = _section(url.rsplit("/", 1)[-1])
        for li in _soup(pg["html"]).select("li"):
            a = li.select_one('a[href*="/shop/vino/"]')
            h2 = li.select_one("h2")
            ps = li.select("p")
            if not a or not h2 or len(ps) < 2:
                continue
            if a["href"] in seen:
                continue
            seen.add(a["href"])
            txt = clean_space(li.get_text(" "))
            if re.search(r"(?i)esaurit|non disponibile", txt):
                continue
            name = clean_space(h2.get_text(" "))
            if NONALC_RX.search(name) or re.search(r"(?i)\bbox\b|cocktail", name):
                continue
            pp = [clean_space(x) for x in ps[0].get_text(" ").split("·")]
            prod = pp[0] if pp else None
            if prod and " – " in name:                         # 'Barolo DOCG Cannubi – Cantine Damilano'
                head, tail = name.rsplit(" – ", 1)
                if prod.lower().split()[-1] in tail.lower():
                    name = head
            m = re.search(r"(" + PRICE_RX + r")\s*€", ps[1].get_text(" "))
            s2 = sec or _section(name, " ".join(pp[1:]))
            rows.append(_mk(venue_id, s2, _no_year(name), prod, f"{name} | {' · '.join(pp)} | {m.group(1) if m else ''}",
                            _price(m.group(1)) if m else None, year=str(find_vintage(name) or ""),
                            region=" · ".join(pp[1:]) or None))
    return _dedupe_big(rows)


# ==========================================================================
# Antica Trattoria Suban (Trieste): eight WordPress pages (list_url joins them
# with ' | ', n26n_pages fetcher). Lines 'Wine - Producer - 2022 - 16,00€'
# split by <br>; upper-case lines are region headings. Paolo: drop wines
# repeated across pages, small formats and magnums.
# ==========================================================================
SUBAN_SEC = [("spumant", "Bollicine"), ("bianch", "Bianchi"), ("ross", "Rossi")]


def _br_lines(html: str, select: str | None = None) -> list[str]:
    s = _soup(html)
    for x in s(["script", "style", "noscript"]):
        x.decompose()
    for br in s.find_all("br"):
        br.replace_with("\n")
    for b in s.find_all(["p", "div", "li", "h1", "h2", "h3", "h4", "h5", "tr", "td"]):
        b.insert_before("\n")
        b.insert_after("\n")
    root = s.select_one(select) if select else s
    return [clean_space(x) for x in (root or s).get_text("").split("\n") if clean_space(x)]


def b17_suban(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, seen = [], set()
    line_rx = re.compile(r"^(?P<w>.+?)\s+-\s+(?:(?P<p>.+?)\s*-\s*)?(?P<y>" + YEAR + r")?\s*-\s*(?P<pr>" + PRICE_RX + r")\s*€")
    for pg in _blob_pages(raw):
        slug = pg.get("url", "").rstrip("/").rsplit("/", 1)[-1]
        if slug == "i-nostri-vini":
            continue
        base = next((n for k, n in SUBAN_SEC if k in slug), "")
        region = ""
        for ln in _br_lines(pg["html"], "body"):
            if re.search(r"(?i)cookie", ln):
                break
            m = line_rx.match(ln)
            if not m:
                if _upper(ln) and len(ln) < 50:
                    region = ln
                continue
            wine, prod = m.group("w"), m.group("p")
            if not prod:
                m2 = re.match(r"^(.*?[”\"])\s+(.+)$", wine)       # 'Chardonnay “Grafin” de La Tour'
                if m2:
                    wine, prod = m2.group(1), m2.group(2)
            full = f"{wine} {prod or ''}"
            if MAGNUM_RX.search(full) or HALF_RX.search(full) or re.search(r"(?i)\b0[,.]5\b|\b50\s*cl\b", full):
                continue
            key = (wine.lower(), (prod or "").lower(), m.group("y"))
            if key in seen:
                continue
            seen.add(key)
            sec = base or _section(wine, region) or ("Rossi" if slug in ("toscana", "umbria") else "")
            if re.search(r"(?i)tokaj|passit|picolit|recioto|moscato|verduzzo|sauternes|porto\b", wine):
                sec = "Dolci"
            rows.append(_mk(venue_id, sec, wine, prod, f"{slug} | {ln}", _price(m.group("pr")),
                            year=m.group("y") or "", region=region.title() or None))
    return rows


# ==========================================================================
# Bottiglieria Sigillo (Monfalcone): one page per category (n26n_pages
# fetcher); table cells, producer in <strong><i>, the wines below it. No
# prices or vintages online. Skipped: spirits/beer pages, duplicate magnums.
# ==========================================================================
def _tc(s: str) -> str:
    """Title-case an upper-case line, keep '(friulano, malvasia)' lower."""
    if not _upper(re.sub(r"\(.*?\)", "", s)):
        return s
    out = re.sub(r"[^\s()]+", lambda m: m.group(0).capitalize() if len(m.group(0)) > 1 else m.group(0),
                 re.sub(r"\(.*?\)", lambda m: "\0" * len(m.group(0)), s))
    parens = re.findall(r"\(.*?\)", s)
    for p in parens:
        out = out.replace("\0" * len(p), p, 1)
    return out


def b17_sigillo(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    for pg in _blob_pages(raw):
        slug = pg.get("url", "").rstrip("/").rsplit("/", 1)[-1]
        if re.search(r"distillat|grapp|birr|esteri|dolci", slug):
            continue                    # spirits/beer; 'esteri' and 'dolci' have no producer markup
        base = {"vini-bianchi-fvg": "Bianchi", "vini-rossi-fvg": "Rossi", "spumanti-e-champagne": "Bollicine"}.get(slug, "")
        sparkling = slug.startswith("spumanti")
        sec, prod = base, None
        for td in _soup(pg["html"]).select("td"):
            if td.find("table"):
                continue
            txt = clean_space(td.get_text(" "))
            strong = td.find("strong")
            if not txt or re.match(r"(?i)catalogo|vini altre regioni", txt):
                continue
            if strong:
                is_prod = (strong.find("i") is None) if sparkling else (strong.find("i") is not None)
                if is_prod and re.search(r"CHAMPAGNE|SPUMANTI|CATALOGO", txt):
                    is_prod = False
                if is_prod:
                    prod = _tc(clean_space(re.sub(r"\s+[a-zà-ù]+(?:\s+[a-zà-ù]+)*$", "", txt)))
                else:
                    prod = None
                    if sparkling:
                        sec = "Champagne" if "CHAMPAGNE" in txt.upper() else "Bollicine"
                continue
            if not prod:
                continue
            if re.search(r"(?i)jeroboam|mathusalem|\b[36]\s?litri", txt):
                continue
            fmt = 1500 if re.search(r"(?i)\bmagnum\b", txt) else None
            wine = re.sub(r"(?i)\bmagnum\b|\bastucciat[oa]\b|con (?:elegante )?astuccio|cassetta legno", " ", txt)
            if _is_not_wine(wine) or HALF_RX.search(wine):
                continue
            s2 = sec or _section(wine) or ("Rossi" if re.search(r"(?i)barol|barbaresc|nebbiol|sfursat|inferno|amarone|"
                                                                 r"brunell|chianti|primitiv|nero d|cannonau|montepulciano|"
                                                                 r"aglianico|dolcetto|barbera|marzemino|lagrein|teroldego|"
                                                                 r"pinot noir|bonarda|ripasso|valpolicella", wine) else "")
            rows.append(_mk(venue_id, s2, _tc(_no_year(wine)), prod, f"{slug} | {prod} | {txt}", None, fmt=fmt))
    return _dedupe_big(rows)


# ==========================================================================
# Ai Tre Soldi Goriziani (Gorizia): home page, menu-item rows c1 (name
# 'Wine "Az. Producer" 2020'), c2 glass price, c3 bottle price. Rows with a
# glass price are the house wines (Paolo: skip them). Ends at 'Bevande'.
# ==========================================================================
def b17_tresoldi(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, sec, on = [], "", False
    for it in _soup(raw).select(".menu-item"):
        c1, c2, c3 = (it.select_one(f".c{i}") for i in (1, 2, 3))
        name = clean_space(c1.get_text(" ")) if c1 else ""
        if "thead" in (it.get("class") or []):
            on = bool(re.search(r"(?i)vini|bollicine|spumant|champagne", name))
            sec = _section(name) if on else ""
            continue
        if not on or not name:
            continue
        if c2 and re.search(r"\d", c2.get_text()):
            continue                                        # house wine (glass + bottle)
        price = _price(re.sub(r"[^\d,.]", "", c3.get_text())) if c3 else None
        m = re.search(r"[\"“”]\s*(?:az\.?\s*)?([^\"“”]+?)\s*[\"“”]", name, re.I)
        prod = None
        wine = name
        if m:
            prod = m.group(1).strip()
            wine = name[:m.start()] + " " + name[m.end():]
        fmt = 1000 if re.search(r"(?i)1\s*litro", wine) else None
        wine = re.sub(r"(?i)1\s*litro", " ", wine)
        rows.append(_mk(venue_id, sec, _no_year(wine), prod, name, price, year=str(find_vintage(wine) or ""), fmt=fmt))
    return rows


# ==========================================================================
# Duca d'Aosta (Grado): .menu-item cards, title 'PRODUCER Wine 2016 - Denom',
# price, description. Section headings are h2/h3 text before the cards.
# Paolo: no glasses, spirits, beer, double formats.
# ==========================================================================
def b17_duca(venue_id: str, raw: bytes) -> list[WineRow]:
    s = _soup(raw)
    rows, sec, stop = [], "", False
    for el in s.find_all(["h1", "h2", "h3", "h4", "div"]):
        cls = el.get("class") or []
        if el.name in ("h1", "h2", "h3", "h4"):
            t = clean_space(el.get_text(" "))
            if re.search(r"(?i)calic|bicchier|distillat|grapp|birr|cocktail|amari|whisk|rum\b|gin\b", t):
                stop = True
                continue
            new = _section(t)
            if new:
                sec, stop = new, False
            continue
        if "menu-item" not in cls or stop:
            continue
        title = el.select_one(".menu-item_title")
        pr = el.select_one(".menu-item_price")
        if not title:
            continue
        tt = clean_space(title.get_text(" "))
        if MAGNUM_RX.search(tt) or HALF_RX.search(tt) or NONALC_RX.search(tt) or _is_not_wine(tt):
            continue
        tt = re.sub(r"\s*[–-]\s*\d{1,2}(?:[,.]\d)?\s*%\s*vol\.?", "", tt)
        tt = re.sub(r"\s*-\s*\d{1,2}(?:[,.]\d)?\s*%?\s*(?:vol\.?)?\s*$", "", re.sub(r"\s*-\s*\d{1,2}(?:[,.]\d)?\s*%\s*vol\.?", "", tt))
        head, _, denom = tt.partition(" - ")
        toks = head.split()
        n = 0
        while n < len(toks) and (_upper(toks[n]) and len(re.sub(r"\W", "", toks[n])) > 1 or toks[n] in ("&", "-", "E", "DI", "DEL")):
            n += 1
        prod = " ".join(toks[:n]) or None
        wine = " ".join(toks[n:]) or head
        if denom:
            wine = f"{wine} {denom}"
        desc = el.select_one(".menu-item_desc")
        rows.append(_mk(venue_id, sec or _section(tt), _no_year(wine), prod.title() if prod else None,
                        tt, _price(pr.get_text()) if pr else None, year=str(find_vintage(head) or ""),
                        region=clean_space(desc.get_text(" ")).split(" - ")[0][:60] if desc else None))
    return rows


# ==========================================================================
# Agli Artisti (Grado): <p><strong>Az. Agricola Producer ['YY]</strong>
# Wine ['YY] <em>€ 26,00</em></p>, grape/type headings in <strong> alone.
# ==========================================================================
def _short_year(s: str) -> str:
    m = SHORT_YEAR_RX.search(s)
    return str(find_vintage("'" + m.group(1))) if m else ""


def b17_artisti(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, sec = [], ""
    for p in _soup(raw).find_all("p"):
        txt = clean_space(p.get_text(" "))
        if not p.find("em"):
            if p.find("strong") and txt:
                new = ""
                if re.search(r"(?i)champagne|franciacorta|spumant|prosecco|bollicin", txt):
                    new = "Bollicine"
                elif re.search(r"(?i)rossi|merlot|cabernet|refosco|pinot nero|schioppettino|terrano|barolo|amarone|"
                               r"chianti|brunello|nebbiolo|sangiovese|rosso", txt):
                    new = "Rossi"
                elif re.search(r"(?i)dolc|passit|picolit|verduzzo", txt):
                    new = "Dolci"
                elif re.search(r"(?i)friulano|sauvignon|malvasia|vitovska|chardonnay|ribolla|pinot grigio|"
                               r"pinot bianco|bianch|traminer|riesling", txt):
                    new = "Bianchi"
                sec = new or sec
            continue
        prod, wine = None, ""
        for node in p.children:
            name = getattr(node, "name", None)
            if name == "strong":
                prod, wine = clean_space(node.get_text(" ")), ""
            elif name == "em":
                if prod:
                    year = _short_year(prod) or _short_year(wine) or str(find_vintage(wine) or "")
                    pr = re.sub(r"^(?:Az\.?\s*Agricola|Az\.?\s*Agr\.?|Azienda Agricola)\s+", "", SHORT_YEAR_RX.sub(" ", prod))
                    w = _no_year(SHORT_YEAR_RX.sub(" ", wine))
                    rows.append(_mk(venue_id, sec, w, _tidy(pr), f"{prod} | {wine} | {node.get_text(' ')}",
                                    _price(re.sub(r"[^\d,.]", "", node.get_text())), year=year))
                prod, wine = None, ""
            elif name == "br":
                continue
            else:
                wine += " " + (node.get_text(" ") if name else str(node))
    return rows


# ==========================================================================
# Da Boschet (Latisana): sections <section id=...> with h2 and h3; items
# .wine-item <strong>Producer "Label"</strong><span>grapes, 2021, zone</span>
# <em>€80</em>. Skipped: the 'calice'/'Coravin' sections (Paolo) and big
# formats of wines also listed in 750 ml.
# ==========================================================================
def b17_boschet(venue_id: str, raw: bytes) -> list[WineRow]:
    s = _soup(raw)
    names = []
    items = []
    for sect in s.select("section.wine-category"):
        sid = sect.get("id", "")
        if re.search(r"calice|coravin", sid):
            continue
        h2 = sect.find("h2")
        sec_name = clean_space(h2.get_text(" ")) if h2 else sid
        big = "formati" in sid
        sub = ""
        for el in sect.find_all(["h3", "div"]):
            if el.name == "h3":
                sub = clean_space(el.get_text(" "))
                continue
            if "wine-item" not in (el.get("class") or []):
                continue
            st, sp, em = el.find("strong"), el.find("span"), el.find("em")
            if not st:
                continue
            title = clean_space(st.get_text(" "))
            items.append((sec_name, sub, big, title, clean_space(sp.get_text(" ")) if sp else "",
                          em.get_text(" ") if em else ""))
            names.append(title)
    split = ProducerSplitter([n.split('"')[0] for n in names])
    rows = []
    for sec_name, sub, big, title, info, pr in items:
        if re.search(r"(?i)\bda\s*€", pr):
            continue
        m = re.match(r'^(.*?)\s*"([^"]+)"\s*(.*)$', title)
        if m and m.group(1):
            prod, wine = m.group(1).rstrip(" -–"), clean_space(m.group(2) + " " + m.group(3))
            guessed = False
        else:
            t2 = re.sub(r"\s+-\s+", " ", title)
            wine, prod, guessed = split.split(t2)
        if prod and sub and not guessed and prod.lower().endswith(" " + sub.lower()):
            prod, wine = prod[:-len(sub)].strip(), f"{sub} {wine}"
        sec = _section(sec_name) or _section(sub)
        if big and sub:
            sec = _section(sub) or sec
        fmt = None
        if big or MAGNUM_RX.search(title + " " + info):
            fmt = 3000 if re.search(r"(?i)jeroboam|3\s*l", title + " " + info) else 1500
        wine = re.sub(r"(?i)\bmagnum\b", " ", wine)
        yr = YEAR_RX.search(info) or YEAR_RX.search(title)
        r = _mk(venue_id, sec, _no_year(wine.replace('"', "")) or wine, prod, f"{title} | {info} | {pr}",
                _price(re.sub(r"[^\d,.]", "", pr)), year=yr.group(0) if yr else "", grapes=info.split(",")[0][:80],
                fmt=fmt, guessed=guessed)
        rows.append(r)
    return _dedupe_big(rows)


# ==========================================================================
# Hotel Italia Palace, Ristorante Terrazza (Lignano): h2 colour, h3 grape,
# .wine-item 'Producer [Label] [0,75 l] — Denomination Place' + price.
# Paolo: skip the few items without a producer.
# ==========================================================================
def b17_palace(venue_id: str, raw: bytes) -> list[WineRow]:
    s = _soup(raw)
    items = []
    for sect in s.select("section.wine-list") or [s]:
        h2 = sect.find("h2")
        colour = _section(h2.get_text(" ")) if h2 else ""
        for cat in sect.select(".wine-category"):
            h3 = cat.find("h3")
            grape = clean_space(h3.get_text(" ")) if h3 else ""
            for it in cat.select(".wine-item"):
                nm, pr = it.select_one(".wine-name"), it.select_one(".wine-price")
                if nm:
                    items.append((colour, grape, clean_space(nm.get_text(" ")), pr.get_text(" ") if pr else ""))
    lefts = [re.sub(r"\s*\d[,.]\d+\s*l\b", "", i[2].split(" — ")[0]) for i in items]
    known = sorted({l.strip() for l in lefts}, key=len)
    rows = []
    for (colour, grape, name, pr), left in zip(items, lefts):
        if " — " not in name:
            continue                                        # no producer
        right = name.split(" — ", 1)[1]
        fmt = None
        m = re.search(r"(\d[,.]\d+)\s*l\b", name)
        if m:
            fmt = int(float(m.group(1).replace(",", ".")) * 1000)
        left = left.strip()
        prod, wine = left, ""
        for k in known:                                     # 'Jermann Vinnae' -> 'Jermann' + 'Vinnae'
            m = re.search(r"(?:^|\s)" + re.escape(k) + r"(?:\s|$)", left)
            if k != left and m and len(k) > 3:
                prod, wine = k, clean_space(left[:m.start()] + " " + left[m.end():])
        mixed = bool(re.search(r"(?i)uvagg|pinot nero|ros[eé]", grape)) and prod == left
        if mixed:                                           # 'Chianti Peppoli Antinori': no reliable split
            prod, wine = None, left
        guessed = False
        gname = grape.title() if _upper(grape) else grape
        if prod and not re.search(r"(?i)uvagg", grape):
            label = clean_space(f"{gname} {wine}") if gname.lower() not in wine.lower() else wine
        else:
            label = wine or gname
        sec = colour or _section(grape)
        rows.append(_mk(venue_id, sec, clean_space(f"{label} {right}"), prod, name, _price(pr), fmt=fmt,
                        guessed=guessed))
    return rows


# ==========================================================================
# Alla Campana (Cordenons): one HTML block, 'Wine<br><b>Producer</b> Place<br>',
# h4 colour headings, h2 region headings. No prices or vintages online.
# ==========================================================================
def b17_campana(venue_id: str, raw: bytes) -> list[WineRow]:
    s = _soup(raw)
    for x in s(["script", "style", "noscript"]):
        x.decompose()
    html = str(s)
    i = html.find("BOLLICINE")
    if i < 0:
        return []
    html = html[html.rfind("<", 0, i - 5):]
    rows, sec = [], ""
    prev = ""
    for chunk in re.split(r"(?i)<br\s*/?>", html):
        mh = re.search(r"(?is)<h([24])[^>]*>(.*?)</h\1>", chunk)
        if mh:
            head = clean_space(_soup(mh.group(2)).get_text(" "))
            if mh.group(1) == "4":
                if re.search(r"(?i)birr|distillat|grapp", head):
                    break
                sec = _section(head) or sec
            chunk = chunk[mh.end():]
            prev = ""
        c = _soup(chunk)
        txt = clean_space(c.get_text(" "))
        if not txt:
            continue
        b = c.find("b")
        if b and prev:
            prod = clean_space(b.get_text(" "))
            place = clean_space(txt.replace(b.get_text(" "), "", 1))
            rows.append(_mk(venue_id, sec, prev, prod, f"{prev} | {prod} | {place}", None, region=place or None))
            prev = ""
        elif not b:
            prev = txt
    return rows


# ==========================================================================
# Bistrò 51 (Trieste): the wine list is at the end of the home page, after
# the dessert menu: headings Spumanti / Bianchi / Rossi, then pairs
# 'Wine D.O.C.' / 'PRODUCER 38' (or 'PRODUCER' / 'Bottiglia 30').
# ==========================================================================
def b17_bistro51(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _br_lines(raw.decode("utf-8", errors="replace"))
    try:
        start = max(i for i, l in enumerate(lines) if l == "Spumanti")
    except ValueError:
        return []
    rows, sec, wine, prod = [], "Bollicine", None, None
    for ln in lines[start + 1:]:
        if re.search(r"(?i)prenota|the fork", ln):
            break
        if ln in ("Bianchi", "Rossi", "Rosati", "Dolci"):
            sec, wine, prod = ln, None, None
            continue
        m = re.match(r"^(.*?)\s*(\d{2,3})$", ln)
        if wine and m and (_upper(m.group(1)) or not m.group(1) or m.group(1).lower() == "bottiglia"):
            p = m.group(1) if m.group(1) and m.group(1).lower() != "bottiglia" else prod
            if p:
                rows.append(_mk(venue_id, sec, wine, _tc(p), f"{wine} | {p} | {m.group(2)}", _price(m.group(2))))
            wine, prod = None, None
        elif wine and _upper(ln):
            prod = ln
        else:
            wine, prod = ln, None
    return rows


# ==========================================================================
# PDF helpers
# ==========================================================================
def _segments(line: str, gap: int = 6) -> list[tuple[int, str]]:
    return [(m.start(), m.group(0).strip()) for m in re.finditer(r"\S(?:.*?\S)?(?=\s{%d,}|\s*$)" % gap, line)]


def _columns(page: str) -> list[str]:
    """Two-column pages -> left column lines then right column lines."""
    lines = page.split("\n")
    starts = [s for ln in lines for s, t in _segments(ln)[1:]
              if "€" in t and s > 25 and "€" in _segments(ln)[0][1]]
    if not starts:
        return lines
    split = min(starts) - 2
    left, right = [], []
    for ln in lines:
        segs = _segments(ln)
        lt = [t for s, t in segs if s < split]
        rt = [t for s, t in segs if s >= split]
        if len(segs) == 1 and segs[0][0] > 8 and not re.search(r" - |€", segs[0][1]):
            left.append(ln)                                 # centred heading
            continue
        left.append(" ".join(lt))
        right.append(" ".join(rt))
    return left + right


SEC_WORDS = re.compile(r"(?i)spumant|bollicin|champagne|bianch|ross[io]\b|rosat|ros[eé]\b|dolc|passit|macerat|orange|"
                       r"cr[eé]mant|metodo classico|franciacorta|trento")


def _heading_section(t: str, cur: str) -> str:
    s = _section(t)
    if re.search(r"(?i)macerat|orange", t):
        s = "Orange"
    elif re.search(r"(?i)\bdolci\b|dessert|passit", t):
        s = "Dolci"
    return s or cur


# ==========================================================================
# Al Petes (Trieste): producer lines 'PRODUCER - Zone' (upper case), then
# 'Label · Type · 2022 · Grapes · 38 €' lines; some pages in two columns.
# Paolo: drop magnums that duplicate a 750 ml wine.
# ==========================================================================
def b17_petes(venue_id: str, raw: bytes) -> list[WineRow]:
    text = _pdf_text(raw)
    rows, sec, prod, major = [], "", None, ""
    for page in text.split("\f"):
        for ln in _columns(page):
            s = clean_space(re.sub(r"\s{6,}Sbocc.*$|\s{6,}\d{1,2}\s*$", "", ln))
            s = re.sub(r"\s+Sbocc\.?.*$", "", s)
            if not s:
                continue
            if "€" not in s:
                head = s.split(" - ")[0]
                if _upper(head) and not re.match(r"^\d+$", s):
                    if ln.startswith("   ") and " - " not in s:
                        if SEC_WORDS.search(s):
                            sec = major = _heading_section(s, "")
                        elif major not in ("Bollicine", "Champagne"):
                            sec = ""                        # region heading: colour from the name
                        prod = None
                    else:
                        prod = _tc(head)
                continue
            m = re.match(r"^(.*?)\s*[·-]?\s*(" + PRICE_RX + r")\s*€\s*$", s)
            if not m or not prod:
                continue
            parts = [clean_space(x) for x in m.group(1).split("·") if clean_space(x)]
            year = next((p for p in parts if re.fullmatch(YEAR, p)), "")
            body = [p for p in parts if p != year and not re.fullmatch(r"(?i)s\.?\s?a\.?|nv", p)]
            body = [re.sub(r"(?i)\s*\bS\.A\.?$|\s*\bNV$", "", p) for p in body]
            wine = clean_space(" ".join(body))
            fmt = 1500 if re.search(r"(?i)\bmagnum\b", wine) else None
            year = year or str(find_vintage(wine) or "")
            wine = _no_year(re.sub(r"(?i)\bmagnum\b", " ", wine))
            rows.append(_mk(venue_id, sec, wine, prod, s, _price(m.group(2)), year=year,
                            fmt=fmt))
    return _dedupe_big(rows)


# ==========================================================================
# Ai Fiori (Trieste): blocks 'Producer' / 'Wine 2019 Vol. 12%' / notes /
# '€ 46,00'; a block without a producer line continues the last producer.
# Headings 'BOLLICINE', 'VINI BIANCHI', 'VINI ROSSI', 'VINI DOLCI' and
# region lines in capitals. Paolo: no magnums, no half bottles.
# ==========================================================================
def b17_aifiori(venue_id: str, raw: bytes) -> list[WineRow]:
    text = _pdf_text(raw)
    rows, sec, prod, block = [], "", None, []
    for ln in text.split("\n"):
        s = clean_space(ln)
        if not s or re.fullmatch(r"-\s*I\s+V\s*I\s*N\s*I\s*-", s) or re.fullmatch(r"\d{1,3}", s):
            continue
        if _upper(s) and not re.search(r"\d|€", s) and len(s) < 45:
            if SEC_WORDS.search(s) or re.search(r"(?i)triple", s):
                sec = _heading_section(s, "") if not re.search(r"(?i)triple", s) else ""
            block, prod = [], None
            continue
        m = re.search(r"€\s*(" + PRICE_RX + r")\s*$", s)
        if not m:
            block.append(s)
            continue
        before = s[:m.start()].strip()
        if before:
            block.append(before)
        lines, block = block, []
        if not lines:
            continue
        def winey(x: str) -> bool:
            return bool(re.search(r"(?i)\bvol\b|vol\.|%|" + YEAR, x))
        if len(lines) >= 2 and not winey(lines[0]) and winey(lines[1]) and len(lines[0]) < 45:
            prod, wl = lines[0], lines[1]
        elif len(lines) >= 2 and not winey(lines[0]) and len(lines[0]) < 40 and not re.match(r"(?i)ottenuto", lines[1]) \
                and _upper(lines[0][:1]) and len(lines) >= 3:
            prod, wl = lines[0], lines[1]
        else:
            wl = lines[0]
        if not prod:
            continue
        full = " ".join(lines)
        if MAGNUM_RX.search(full) or HALF_RX.search(full) or re.search(r"(?i)\b0[,.]5\s*l|\b0[,.]375", full):
            continue
        year = (YEAR_RX.search(wl) or [""])[0]
        wine = re.split(r"(?i)\s+vol\.?\s*\d|\s+\d{1,2}(?:[,.]\d)?\s*%", wl)[0]
        wine = re.sub(r"(?i)\b(?:doc|docg|igt|igp|dop)\b\.?", " ", _no_year(wine))
        wine = _tidy(re.sub(r"\s*[–-]\s*$", "", wine))
        grapes = next((re.sub(r"(?i)^ottenuto da (?:uve )?", "", x) for x in lines if re.match(r"(?i)ottenuto", x)), None)
        rows.append(_mk(venue_id, sec, wine, prod, " | ".join(lines + [m.group(1)]), _price(m.group(1)), year=year,
                        grapes=grapes))
    return rows


# ==========================================================================
# Duchi Maris (Portopiccolo): table 'Producer Wine [MAGNUM] | Country, Region |
# 2021/NV', producer and wine in one cell (split with roma.ProducerSplitter,
# flagged producer_guess when guessed). No prices online. Paolo: skip the
# alcohol-free section; magnums of a wine also in 750 ml are dropped.
# ==========================================================================
def b17_duchi(venue_id: str, raw: bytes) -> list[WineRow]:
    text = _pdf_text(raw)
    items, sec = [], ""
    for ln in text.split("\n"):
        s = ln.strip()
        if not s:
            continue
        m = re.match(r"^(?P<n>.+?)\s{2,}(?P<o>(?:Ita|Fra|Ger|Aut|Spa|Esp|Por|Slo|Usa|Aus|Nz|Arg|Chi|Sud|Gre|Ted|Svi|Cro|Ung)"
                     r"[a-z]*\s*,\s*[^\d]+?)\s{2,}(?P<y>" + YEAR + r"|NV|SA|S\.A\.)\s*$", s)
        if not m:
            if len(s) < 40 and not re.search(r"\s{3,}", s):
                if re.search(r"(?i)alcohol free|analcol", s):
                    sec = "STOP"
                elif SEC_WORDS.search(s) or re.search(r"(?i)riesling|ross|bianch", s):
                    sec = _heading_section(s, "")
                    if re.search(r"(?i)^ros[eé]", s):
                        sec = "Rosati"
                    elif re.search(r"(?i)riesling", s):
                        sec = "Bianchi"
            continue
        if sec == "STOP":
            continue
        items.append((sec, m.group("n"), clean_space(m.group("o")), m.group("y")))
    split = ProducerSplitter([re.sub(r"(?i)\bmagnum\b", "", n) for _, n, _, _ in items])
    rows = []
    for sec, n, origin, y in items:
        fmt = 1500 if re.search(r"(?i)\bmagnum\b", n) else (1000 if re.search(r"(?i)\b1\s?l\b", n) else None)
        clean = clean_space(re.sub(r"(?i)\bmagnum\b|\b1\s?l\b", " ", n))
        wine, prod, guessed = split.split(clean)
        rows.append(_mk(venue_id, sec, _no_year(wine), prod, f"{n} | {origin} | {y}", None, year=y, region=origin,
                        fmt=fmt, guessed=guessed))
    return _dedupe_big(rows)


# ==========================================================================
# Locanda Orologio (Cormòns): producer headings 'Az. Agr. X', rows
# 'Wine  DENOM  2016  € 30,00', a label line may follow a row ('Petris',
# 'Ronco Marie'). Last block 'VINI DA DESSERT:' rows 'Producer 375 cl Wine €'.
# Paolo: possibly an old list (vintages up to 2018), no date on it.
# ==========================================================================
GRAPE_WORD = re.compile(r"(?i)^(?:cabernet(?: sauvignon| franc)?|merlot|pignolo|refosco|schioppettino|friulano|"
                        r"sauvignon|chardonnay|ribolla(?: gialla)?|malvasia|pinot (?:bianco|grigio|nero)|vitovska|"
                        r"terrano|verduzzo|picolit)$")


def b17_orologio(venue_id: str, raw: bytes) -> list[WineRow]:
    text = _pdf_text(raw)
    rows, prod, dessert = [], None, False
    row_rx = re.compile(r"^(?P<w>.+?)\s{2,}(?P<d>[A-Z][A-Z ]{1,15}?)\s{2,}(?P<y>" + YEAR + r")?\s*€\s*(?P<p>" + PRICE_RX + r")\s*$")
    des_rx = re.compile(r"^(?P<pr>.+?)\s{2,}(?P<f>\d{3})\s*cl\s{2,}(?P<w>.+?)\s{2,}€\s*(?P<p>" + PRICE_RX + r")\s*$")
    for ln in text.split("\n"):
        s = ln.strip()
        if not s or re.fullmatch(r"\d{1,2}", s):
            continue
        if re.match(r"(?i)vini da dessert", s):
            dessert, prod = True, None
            continue
        if dessert:
            m = des_rx.match(s)
            if m:
                ml = int(m.group("f"))
                fmt = {375: 375, 500: 500}.get(ml, 750)
                rows.append(_mk(venue_id, "Dolci", m.group("w"), m.group("pr"), s, _price(m.group("p")), fmt=fmt))
            continue
        m = re.match(r"^(?:Az\.?\s*Agr\.?|Azienda Agricola)\s+(.+)$", s)
        if m:
            prod = _tidy(m.group(1))
            continue
        m = row_rx.match(s)
        if m and prod:
            w = clean_space(m.group("w"))
            fmt = 500 if re.search(r"(?i)\b50\s*cl", w) else (1500 if re.search(r"(?i)magnum", w) else None)
            w = clean_space(re.sub(r"(?i)\b50\s*cl\b|\bmagnum\b|\bL\.?\s*1,5\b", " ", w))
            d = m.group("d").strip().upper()
            d = {"COF": "Colli Orientali", "IGT": "", "DOC": "", "DOCG": "", "IGP": ""}.get(d, d.title())
            rows.append(_mk(venue_id, "", f"{w} {d}", prod, s, _price(m.group("p")),
                            year=m.group("y") or "", fmt=fmt))
            continue
        if rows and not dessert and len(s) < 30 and "€" not in s and not GRAPE_WORD.match(s) \
                and not re.search(r"(?i)orange|filtrato|special|edition|ramato", s):
            last = rows[-1]
            if last.producer == prod and s.lower() not in last.wine.lower():
                parts = last.wine.rsplit(" ", 1)
                last.wine = f"{parts[0]} {s} {parts[1]}" if len(parts) == 2 else f"{last.wine} {s}"
    return _dedupe_big(rows)


# ==========================================================================
# Riva Zanelli (Lignano): 'Malvasia 2024 PRODUCER Label      35' then a line
# with denomination/grapes. The producer is the run of upper-case words; on
# all-capitals lines (Champagne) it is split with roma.ProducerSplitter.
# Paolo: skip the small formats of the sweet wines and the magnum.
# ==========================================================================
def _upper_run(name: str) -> tuple[str | None, str]:
    toks = name.split()
    def up(t: str) -> bool:
        core = re.sub(r"[^\wÀ-ÿ]", "", t)
        return t in ("&", "-", "–") or (len(core) >= 2 and core.isupper() and not re.fullmatch(r"\d+|[IVX]+|DOCG?|IGT|AOC|"
                                                                                        r"DOP|IGP|N°|BDB", core))
    best = (0, 0)
    i = 0
    while i < len(toks):
        if up(toks[i]):
            j = i
            while j < len(toks) and up(toks[j]):
                j += 1
            if j - i > best[1] - best[0]:
                best = (i, j)
            i = j
        else:
            i += 1
    if best[1] == best[0]:
        return None, name
    run = [t for t in toks[best[0]:best[1]] if t not in ("-", "–")]
    rest = toks[:best[0]] + toks[best[1]:]
    return " ".join(run), " ".join(rest)


def b17_zanelli(venue_id: str, raw: bytes) -> list[WineRow]:
    text = _pdf_text(raw)
    items, sec = [], ""
    lines = [ln.strip() for ln in text.split("\n")]
    for i, s in enumerate(lines):
        if not s:
            continue
        if _upper(s) and not re.search(r"\d", s) and len(s) < 30 and not re.search(r"\s{2,}", s):
            sec = _heading_section(s, "") or ("Bianchi" if "BIANCH" in s else "")
            continue
        m = re.match(r"^(?P<n>.+?)\s{2,}(?P<p>\d{2,4})\s*$", s) or re.match(r"^(?P<n>.+?\S)\s+(?P<p>\d{2,4})$", s)
        if not m or not re.search(r"[A-Za-z]", m.group("n")):
            continue
        nxt = next((x for x in lines[i + 1:i + 3] if x), "")
        items.append((sec, m.group("n"), m.group("p"), nxt))
    all_up = [re.sub(r"(?i)\bmagnum\b", "", n) for _, n, _, _ in items if _upper(n)]
    split = ProducerSplitter(all_up)
    rows = []
    for sec, n, p, nxt in items:
        full = n + " " + nxt
        if MAGNUM_RX.search(n) or re.search(r"\(0[,.]\d+l?\)", n):
            continue                                        # Paolo: magnum, small formats
        year = (YEAR_RX.search(n) or [""])[0]
        base = _no_year(re.sub(r"\s+[–-]\s+", " ", n))
        if _upper(base):
            wine, prod, guessed = split.split(base)
            wine = _tc(wine)
            prod = _tc(prod) if prod else None
        else:
            prod, wine = _upper_run(base)
            guessed = False
            if prod and len(prod.split()) > 1 and base.startswith(prod.split()[0]):
                w2, p2, g2 = split.split(prod)
                if p2 and p2 != prod and (not g2 or sec in ("Bollicine", "Champagne")):
                    prod, wine, guessed = p2, f"{_tc(w2)} {wine}", g2
            prod = _tc(prod) if prod else None
        region = re.split(r"\s+\d{1,3}%|\s+-\s+", nxt)[0] if nxt and not re.match(r"\d{1,3}%", nxt) else None
        if not re.search(r"[a-z]", wine or ""):
            wine = _tc(wine or "")
        rows.append(_mk(venue_id, sec, wine or (region or ""), prod, f"{n} | {p} | {nxt}", _price(p), year=year,
                        region=region, guessed=guessed))
    return rows


# ==========================================================================
# La Granseola (Lignano): the wines close the food menu PDF. From 'Vini in
# bottiglia' on: headings 'BOLLICINE • SPARKLING …', rows
# 'Wine [• Label] • Producer      37,00'. House/carafe wines are before that
# heading and are skipped (Paolo: no bulk wine, no beer).
# ==========================================================================
def b17_granseola(venue_id: str, raw: bytes) -> list[WineRow]:
    text = _pdf_text(raw)
    i = text.find("Vini in bottiglia")
    if i < 0:
        return []
    rows, sec = [], ""
    for ln in text[i:].split("\n"):
        s = ln.strip()
        if not s:
            continue
        if re.match(r"(?i)digital men|wi-?fi|birr|beer", s):
            break
        if "•" in s and _upper(s.split("•")[0]):
            sec = _heading_section(s.split("•")[0], sec)
            continue
        m = re.match(r"^(.+?)\s{2,}(" + PRICE_RX + r")\s*$", s)
        if not m or "•" not in m.group(1):
            continue
        parts = [clean_space(x) for x in m.group(1).split("•")]
        prod = parts[-1]
        wine = " ".join(parts[:-1])
        year = (YEAR_RX.search(wine) or [""])[0]
        rows.append(_mk(venue_id, sec, _no_year(wine), prod, s, _price(m.group(2)), year=year))
    return rows


# ==========================================================================
# Mondschein (Sappada): table 'NAME  Producer  2022  Denomination  30,00 €'
# in layout text. Long names wrap: the producer row has no name and the name
# is the line above plus (often) the line below. Grape lines '[...]' and
# wrapped denominations (far right) are ignored. When name and producer
# touch ('ALMA ASSEMBLAGE Extra Brut Bellavista'), the producer is found
# among the producers of the clean rows. Magnum sections -> 1500 ml, dropped
# when the same wine is listed in 750 ml (Paolo).
# ==========================================================================
DENOM_RX = re.compile(r"(?i)\b(?:docg?|igt|igp|dop|aoc|aop|doc\b|vdp|qba|ava|wo|do|doca|dac|pdo|vino de|"
                      r"vigneti delle|valpolicella|sudtirol|südtirol|trento|franciacorta)\b")
VINT_RX = re.compile(r"^(?:" + YEAR + r"|\d\d/\d\d|NV|S\.?A\.?)$")


def _fields(line: str) -> list[tuple[int, str]]:
    return [(m.start(), m.group(0)) for m in re.finditer(r"\S+(?: \S+)*", line)]


def b17_mondschein(venue_id: str, raw: bytes) -> list[WineRow]:
    text = _pdf_text(raw)
    price_rx = re.compile(r"(" + PRICE_RX + r")\s*€\s*$")
    ev = []                                        # ('head', txt) | ('text', txt) | ('data', dict)
    for ln in text.split("\n"):
        if not ln.strip() or re.search(r"CARTA DEI VINI\s+\d+\s*$", ln):
            ev.append(("blank", ""))
            continue
        m = price_rx.search(ln)
        if not m:
            s = ln.strip()
            ind = len(ln) - len(ln.lstrip())
            if s.startswith("[") or ind > 20 or "]" in s or re.match(r"(?i)\(?disponibil", s):
                continue                           # grapes / wrapped denomination
            ev.append(("text", s))
            continue
        body = ln[:m.start()].rstrip()
        fs = []
        for p, t in _fields(body):
            if t.startswith("[") or t.endswith("]"):
                continue
            my = re.match(r"^(" + YEAR + r"|\d\d/\d\d)\s+(\S.*)$", t)
            if my:                                 # '2020 Südtirol Doc'
                fs += [(p, my.group(1)), (p + len(my.group(1)) + 1, my.group(2))]
            else:
                fs.append((p, t))
        year = next((t for p, t in fs if VINT_RX.match(t)), "")
        rest = [(p, t) for p, t in fs if not VINT_RX.match(t)]
        denom = rest[-1][1] if rest and DENOM_RX.search(rest[-1][1]) and len(rest) > 1 else ""
        if denom:
            rest = rest[:-1]
        named = bool(rest) and rest[0][0] < 3
        if named and len(rest) >= 2:
            name, prod = rest[0][1], rest[1][1]
        elif named:
            name, prod = rest[0][1], None          # merged, resolved below
        else:
            name, prod = None, rest[0][1] if rest else None
        ev.append(("data", {"name": name, "prod": prod, "year": year, "denom": denom, "price": m.group(1),
                            "raw": clean_space(ln)}))
    # headings: an upper-case text line not followed by a nameless data row
    items, sec, big, champ_lay = [], "", False, False
    for i, (k, v) in enumerate(ev):
        if k != "text":
            continue
        nxt = next((e for e in ev[i + 1:] if e[0] != "blank"), ("blank", ""))
        prv = ev[i - 1] if i else ("blank", "")
        if prv[0] == "data" and prv[1]["name"] is None:
            continue                               # the tail of a wrapped name ('ROSÈE')
        if _upper(v) and not re.search(r"\d", v) and not (nxt[0] == "data" and nxt[1]["name"] is None):
            ev[i] = ("head", v)
    known = {d["prod"] for k, d in ev if k == "data" and d["prod"] and d["name"]}
    known_sorted = sorted(known, key=len, reverse=True)
    pending: list[str] = []
    last = None
    for i, (k, v) in enumerate(ev):
        if k == "head":
            if re.search(r"(?i)indice|carta dei vini", v):
                continue
            big = bool(re.search(r"(?i)magnum", v)) or (big and not re.search(r"(?i)bianch|ross", v))
            new = _heading_section(v, "")
            if re.search(r"(?i)prosecco|franciacorta|trento|cremant|spumant", v):
                new = "Bollicine"
            sec = new or ("" if big and "MAGNUM" not in v.upper() else sec)
            if "CHAMPAGNE" in v.upper() and not re.search(r"(?i)cremant", v):
                champ_lay = True
            elif re.search(r"(?i)bianch|ross|prosecco|franciacorta|trento|friuli|veneto|piemonte|toscana|alto adige|"
                           r"trentino|sicilia|austria|germania|francia|borgogna", v):
                champ_lay = False
            pending, last = [], None
            continue
        if k == "blank":
            continue
        if k == "text":
            if last is not None and last["name_from_pre"] and not last.get("post"):
                nxt = next((e for e in ev[i + 1:] if e[0] != "blank"), ("blank", ""))
                if not (nxt[0] == "data" and nxt[1]["name"] is None and not pending):
                    last["post"] = v
                    last["wine"] = clean_space(last["wine"] + " " + v)
                    continue
            pending.append(v)
            continue
        d = dict(v)
        if d["name"] is None:
            d["wine"] = " ".join(pending[-1:]) if pending else ""
            d["name_from_pre"] = True
        else:
            d["wine"] = d["name"]
            d["name_from_pre"] = False
            if d["prod"] is None:                  # 'ALMA ASSEMBLAGE Extra Brut Bellavista'
                for kp in known_sorted:
                    if d["wine"].endswith(" " + kp):
                        d["wine"], d["prod"] = d["wine"][:-len(kp)].strip(), kp
                        break
        pending = []
        d["sec"], d["big"], d["champ"] = sec, big, champ_lay
        items.append(d)
        last = d
    champ = [re.sub(r"(?i)\bmagnum\b", "", d["wine"]) for d in items if d["champ"] and d["wine"]]
    csplit = ProducerSplitter(champ)
    rows = []
    for d in items:
        wine = d["wine"]
        if not wine or not d["prod"] or NONALC_RX.search(wine):
            continue
        if not d["champ"] and (DENOM_RX.search(d["prod"]) or YEAR_RX.search(d["prod"])):
            continue                               # producer wrapped over three lines: no reliable split
        guessed = False
        if d["champ"]:                              # 'PRODUCER Cuvée | Dosage | Village'
            w2, p2, guessed = csplit.split(re.sub(r"(?i)\bmagnum\b", " ", wine))
            if not p2:
                continue
            wine = clean_space(f"{_tc(w2) if _upper(w2) else w2} {d['prod']}")
            d = dict(d, prod=_tc(p2), denom="")
        elif _upper(d["prod"]):
            d = dict(d, prod=_tc(d["prod"]))
        if HALF_RX.search(wine + " " + d["raw"]):
            continue
        fmt = 1500 if d["big"] or MAGNUM_RX.search(wine) else None
        wine = re.sub(r"(?i)\bmagnum\b", " ", wine)
        w = _tc(_no_year(wine)) if _upper(wine) else _no_year(wine)
        w = re.sub(r"^([A-ZÀ-Ý'’ .&]{3,}?)(?=\s+[A-Z][a-zà-ÿ])", lambda m: _tc(m.group(1)), w)
        if d["denom"] and d["denom"].split()[0].lower() not in w.lower():
            w = f"{w} {d['denom']}"
        if d["big"] and d["sec"] in ("Bollicine", "Champagne") and not re.search(
                r"(?i)brut|dosag|nature|spumant|trento|franciacorta|prosecco|cr[eé]mant|champagne|cuv[ée]e|pas dos|metodo", w):
            d = dict(d, sec="")
        rows.append(_mk(venue_id, d["sec"], _no_year(w), d["prod"], d["raw"], _price(d["price"]),
                        year=d["year"] if re.fullmatch(YEAR, d["year"] or "") else "", fmt=fmt, guessed=guessed))
    return _dedupe_big(rows)


REGION_IMPORTERS = {
    "b17_enoweb": b17_enoweb,
    "b17_secondo": b17_secondo,
    "b17_vinidoc": b17_vinidoc,
    "b17_momorosso": b17_momorosso,
    "b17_dogana": b17_dogana,
    "b17_edelweiss": b17_edelweiss,
    "b17_qor": b17_qor,
    "b17_vinarium": b17_vinarium,
    "b17_suban": b17_suban,
    "b17_sigillo": b17_sigillo,
    "b17_tresoldi": b17_tresoldi,
    "b17_duca": b17_duca,
    "b17_artisti": b17_artisti,
    "b17_boschet": b17_boschet,
    "b17_palace": b17_palace,
    "b17_campana": b17_campana,
    "b17_bistro51": b17_bistro51,
    "b17_petes": b17_petes,
    "b17_aifiori": b17_aifiori,
    "b17_duchi": b17_duchi,
    "b17_orologio": b17_orologio,
    "b17_zanelli": b17_zanelli,
    "b17_granseola": b17_granseola,
    "b17_mondschein": b17_mondschein,
}

REGION_FETCHERS = {
    "b17_qor": b17_qor_fetch,
}
