"""Barcelona restaurants and wine bars that publish their wine list (carta de vins / carta de vinos).

Sources are in sources_es_bcn_rest.json (ids prefixed ``es_bcn_``); every importer and fetcher here is
registered under an ``es_bcn_rest_`` name so nothing clashes with the other region modules.

Lists are in Catalan, Spanish or both: negre/tinto = red, blanc/blanco = white, rosat/rosado = rosé,
escumós/espumoso/cava/corpinnat = sparkling, dolç/dulce/generós = sweet. Section names keep the list's own
heading and, when it is Catalan, add the Spanish word ("Vins Escumosos / Espumosos") so winecat recognises
the type. Glasses (copes / copas), spirits, beer, cocktails and food are skipped. Prices are EUR with IVA.
"""
from __future__ import annotations

import re

import requests

from .model import WineRow
from .shops import _soup
from .region_extra import _html_lines, _pget, _last_sep, _mk, _pages, _pdf_lines, _split_columns, _tidy, _upper
from .textutil import clean_space

PRICE = r"(?:\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d{1,5}(?:[.,]\d{1,2})?)"
EUR = re.compile(rf"({PRICE})\s*€")
GLASS_SEC = re.compile(r"(?i)\bcopes?\b|\bcopas?\b|by the glass|\bglass\b")
NOT_WINE_SEC = re.compile(r"(?i)cervese|cervez|\bbeer|licor|spirit|destil|còctel|coctel|cocktail|begudes|bebidas|"
                          r"refresc|aigua|agua|\bwater|caf[eè]|infusi|sidra|cider|vermut|vermouth|sake|0[.,]?0?\s*%")

# Catalan section words -> add the Spanish one, so winecat.wine_cat finds the type
CAT_ES = [(re.compile(r"(?i)escum"), "Espumosos"), (re.compile(r"(?i)fortificat"), "Generosos"),
          (re.compile(r"(?i)xampany"), "Champagne")]


def _sec(s: str) -> str:
    s = clean_space(s)
    for rx, es in CAT_ES:
        if rx.search(s) and es.lower() not in s.lower():
            return f"{s} / {es}"
    return s


def _eur(s: str | None) -> float | None:
    """'1.250,00 €' / '45,50' / '30.80' / '658,00' -> float (dot + 3 digits = thousands)."""
    if not s:
        return None
    t = s.replace("€", "").strip()
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?", t):
        whole, _, dec = t.partition(",")
        return float(whole.replace(".", "") + "." + (dec or "0"))
    if re.fullmatch(r"\d+(?:[.,]\d{1,2})?", t):
        return float(t.replace(",", "."))
    return None


def _despace(s: str) -> str:
    """'C ATA L U N YA' / 'R O S AT S' (letter-spaced headings) -> 'CATALUNYA' / 'ROSATS'."""
    s = s.strip()
    if re.fullmatch(r"(?:\S{1,3} )+\S{1,3}", s):
        return s.replace(" ", "")
    return s


# ==========================================================================
# Restaurant Windsor: 'Wine (Producer)' / DO column + 'year  price €' / grapes
# ==========================================================================
WINDSOR_PRICE = re.compile(r"(?:(?P<fmt>\d{2}(?:[.,]\d)?\s*cl)\s+)?(?P<year>(?:19|20)\d{2}|non vintage|-{3,})\s+"
                           r"(?:(?P<glass>--[.,]--|" + PRICE + r")\s*€\s+)?(?P<price>--[.,]--|" + PRICE + r")\s*€\s*$", re.I)
WINDSOR_PRICE_NOYEAR = re.compile(r"(?P<fmt>\d{2}(?:[.,]\d)?\s*cl)\s+(?:(?P<glass>--[.,]--|" + PRICE + r")\s*€\s+)?"
                                  r"(?P<price>--[.,]--|" + PRICE + r")\s*€\s*$", re.I)
WINE_TYPE = re.compile(r"(?i)blanc|negre|rosat|escum|dol[çc]|fortific")


def _windsor_split(line: str) -> tuple[str, str]:
    """-> (DO column text, middle column text) of a list line (price part removed by the caller)."""
    if not line.strip():
        return "", ""
    if re.match(r"\s{6,}", line):
        return "", line.strip()
    m = re.search(r"\s{2,}", line.strip())
    s = line.strip()
    if not m:
        return s, ""
    return s[:m.start()], s[m.end():].strip()


def es_bcn_rest_windsor(venue_id: str, raw: bytes) -> list[WineRow]:
    """Restaurant Windsor (Cartaví prize): 450 wines, Catalan headings ('Vins / Blancs', 'Ampolles /
    Grans'...). Each wine is 'Name (Producer)' in the middle column, the DO in the left column, then
    'year   price €' (dessert wines: 'format  year  glass €  bottle €'), grapes below. '----  --,-- €' = not
    available (skipped). 'Vins a Copes', beers, spirits and 0% drinks are skipped."""
    rows: list[WineRow] = []
    main, sub, pending_main = "?", "", None
    block: list[str] = []            # lines since the last price line / heading
    after_price = False
    last_row = None
    for page in _pages(raw):
        for line in page:
            line = line.replace("\f", "")
            s = line.strip()
            if "INICI" in s and "BLANCS" in s:
                pending_main, block, after_price = [], [], False
                continue
            if pending_main is not None:
                if not s or s.startswith("I FORMATS"):
                    continue
                if re.match(r"\S", line) and not re.search(r"PVP|A N YA D A", s):
                    head = re.split(r"\s{2,}", s)[0]
                    if head.startswith("I FORMATS"):
                        continue
                    pending_main.append(head)
                    continue
                if pending_main:
                    main, sub = " ".join(pending_main), ""
                pending_main = None
            if "PVP" in s:                                   # 'C ATA L U N YA   A N YA D A   PVP'
                sub = _despace(re.split(r"\s{2,}", s)[0])
                block, after_price = [], False
                continue
            m = WINDSOR_PRICE.search(line) or WINDSOR_PRICE_NOYEAR.search(line)
            if not m and after_price and s and rows and rows[-1] is last_row:
                more = _windsor_split(line)[0]                   # 'Massís del' ... 'Garraf' under the price
                if more and last_row.region and re.search(r"(?i)[-\s](?:del?|i)$|-$", last_row.region):
                    last_row.region = clean_space(f"{last_row.region} {more}").replace("- ", "-")
                last_row = None
            if not m:
                if not s:
                    after_price = False
                    block.append("")
                elif not after_price:
                    block.append(line)
                continue
            # the entry: last group of non-empty lines before this price line
            groups, cur = [], []
            for b in block:
                if b.strip():
                    cur.append(b)
                elif cur:
                    groups.append(cur)
                    cur = []
            if cur:
                groups.append(cur)
            entry = groups[-1] if groups else []
            here_do, here_mid = _windsor_split(line[:m.start()])
            mids = [_windsor_split(b) for b in entry]
            name = next((mid for _, mid in mids if mid), "")
            if here_mid and (not name or (name.count("(") > name.count(")")) or here_mid.startswith("(")):
                name = clean_space(f"{name} {here_mid}")
            region = clean_space(" ".join([d for d, _ in mids if d] + ([here_do] if here_do else [])))
            block, after_price = [], True
            sec = f"{main} · {sub.title()}" if not WINE_TYPE.search(main) and WINE_TYPE.search(sub) else main
            if GLASS_SEC.search(main) or NOT_WINE_SEC.search(main) or not name:
                continue
            if m.group("price").startswith("--"):
                continue                                     # not available at the moment
            pm = re.search(r"\(([^()]*)\)\s*(?:(?:19|20)\d{2})?\s*$", name)
            wine, producer = (name[:pm.start()], pm.group(1)) if pm else (name, None)
            wine = re.sub(r"\s+(?:19|20)\d{2}\s*$", "", wine)
            fmt = None
            if m.group("fmt"):
                fmt = int(round(float(m.group("fmt").lower().replace("cl", "").replace(",", ".").strip()) * 10))
                fmt = 375 if fmt in (370, 375, 380) else fmt
            if re.search(r"(?i)\bmagnum\b", wine):
                fmt = 1500
            year = m.groupdict().get("year") or ""
            glass = _eur(m.group("glass")) if m.group("glass") and not m.group("glass").startswith("--") else None
            rows.append(_mk(venue_id, _sec(sec), wine, producer, line, _eur(m.group("price")),
                            year=year if re.fullmatch(r"\d{4}", year) else "", glass=glass,
                            region=region or None, fmt=fmt))
            last_row = rows[-1]
    return rows


# ==========================================================================
# 7 Portes: two columns; 'NAME   28,50 €' / 'Producer. Grapes' under DO headings
# ==========================================================================
DO_HEAD = re.compile(r"^(?:D\.?O\.?(?:Ca|Q|P)?\.?\s|DOCa\b|DOQ\b|AOC\b|Vinos? de la Tierra|Vi de la Terra|Corpinnat$|"
                     r"Cava$|Bordeaux$|Bourgogne$|Piemonte$|Champagne$|Toscana$|Rh[oô]ne$|Alsace$|Loire$)")


def _band_heading(line: str) -> bool:
    """A page-wide heading ('NEGRES · TINTOS · RED', 'MAGNUMS'): one chunk, upper case, left of the middle."""
    s = line.strip()
    if not s or re.search(r"\S\s{3,}\S", s) or re.search(r"\d", s):
        return False
    start = len(line) - len(line.lstrip())
    return _upper(s) and 5 <= start < 70 and ("·" in s or s in ("MAGNUMS", "INTERNACIONALS"))


def _col_items(lines: list[str], venue_id: str, section: str, rows: list[WineRow]) -> str:
    """One column of 7 Portes: returns the section in force at the end."""
    do, pend_price, last = None, None, None
    expect_producer = False
    for raw_line in lines:
        s = raw_line.strip()
        if not s or s.startswith("IVA inclòs"):
            continue
        if s.startswith("§"):
            section = s[1:]
            do, expect_producer, last = None, False, None
            continue
        prices = EUR.findall(s)
        body = clean_space(EUR.sub(" ", s)).strip(" /")
        if prices and not body:                                   # price printed above its name
            pend_price = prices
            continue
        if DO_HEAD.match(body) and not prices:
            do, expect_producer, last = body, False, None
            if section.startswith("Magnums") and re.match(r"(?i)corpinnat|d\.?o\.? cava", body):
                section = "Magnums · Corpinnat / Cava"
            elif section.startswith("Magnums"):
                section = "Magnums"
            continue
        if prices or pend_price and _upper(body):
            pr = prices or pend_price
            pend_price = None
            glass, bottle = None, _eur(pr[-1])          # 'Marqués de Cáceres  16,00 € / 29,00 €': half / bottle
            last = {"wine": body, "price": bottle, "glass": glass, "raw": s, "do": do, "section": section}
            rows.append(last)
            expect_producer = True
            continue
        if last is not None and expect_producer and _upper(body):          # 'CARTE JAUNE' / 'ARS COLLECTA'
            last["wine"] = f"{last['wine']} {body}"
            continue
        if last is not None and expect_producer and "." in body:
            last["producer"] = re.split(r"\.(?:\s|$)", body)[0]
            last["grapes"] = body[len(last["producer"]) + 1:].strip() or None
            expect_producer = False
            continue
    return section


def es_bcn_rest_7portes(venue_id: str, raw: bytes) -> list[WineRow]:
    """7 Portes (since 1836): two-column pages; band headings 'BLANCS · BLANCOS · WHITE', 'MAGNUMS',
    'CAVES · CAVA', 'XAMPANY · CHAMPÁN · CHAMPAGNE'; DO sub-headings; each wine is 'NAME   28,50 €' then
    'Producer. Grapes'. The house wines (7 Portes label, no producer) and the cocktail page are skipped."""
    items: list[dict] = []
    section = "?"
    for page in _pages(raw):
        bands: list[tuple[str | None, list[str]]] = [(None, [])]
        for line in page:
            if re.search(r"(?i)c[òo]ctels|cocktails", line):
                break
            if _band_heading(line) and "INTERNACIONALS" not in line:
                bands.append((line.strip(), []))
            else:
                bands[-1][1].append(line)
        for head, lines in bands:
            if head:
                section = head.title()
                if section == "Magnums":
                    section = "Magnums"
            cols = _split_columns(lines) if lines else []
            section = _col_items(cols, venue_id, section, items)
    rows = []
    for it in items:
        sec = it["section"]
        if NOT_WINE_SEC.search(sec) or not it.get("producer"):
            continue
        fmt = 1500 if sec.startswith("Magnums") else None
        rows.append(_mk(venue_id, _sec(sec), it["wine"], it["producer"], it["raw"], it["price"],
                        glass=it["glass"], region=it["do"], grapes=it.get("grapes"), fmt=fmt))
    return rows


# ==========================================================================
# Amar (Rafa Zafra, El Palace): centred blocks 'Wine Year – Producer' / grapes / D.o. / '€ 95'
# ==========================================================================
AMAR_PRICE = re.compile(rf"^€\s*(?P<price>{PRICE})(?:\s*(?P<fmt>\d{{2,3}}(?:[.,]\d)?\s*cl))?$", re.I)
AMAR_TYPE = re.compile(r"^(?:VINS?\s|VI\s|ESCUM|ESPUMOS|PER ACABAR|PER COMEN|SAKE\b)")
AMAR_GLASS = re.compile(r"A COPES|PER ACABAR|PER COMEN|SAKE")


def es_bcn_rest_amar(venue_id: str, raw: bytes) -> list[WineRow]:
    """Amar (El Palace): 68-page list, one wine per centred block: 'Wine Year – Producer', grapes,
    optional 'D.o. …', then '€ 95'. Type headings 'ESCUMÒS', 'VINS BLANCS'…, DO headings in capitals.
    'VINS A COPES' / '… A COPES', sake and 'PER ACABAR' (sweet wines by the glass; only a line with a
    bottle size such as '€ 850 75cl' is a bottle) are skipped; the table of contents too."""
    rows: list[WineRow] = []
    main, region, glass = "?", None, True
    entry: list[str] = []
    for line in _pdf_lines(raw):
        s = clean_space(line)
        if not s or re.fullmatch(r"\d{1,3}", s) or "……" in s or "...." in s:
            continue
        m = AMAR_PRICE.match(s)
        if m:
            if entry and (not glass or m.group("fmt")):
                head = entry[0]
                wine, producer = _last_sep(head, (" – ", "– ", " –", " - "))
                rest = entry[1:]
                do = next((r for r in rest if re.match(r"(?i)d\.?o|a\.?o\.?c|i\.?g\.?p|v\.?t\.?\s", r)), None)
                grapes = next((r for r in rest if r is not do), None)
                fmt = None
                if m.group("fmt"):
                    fmt = int(round(float(m.group("fmt").lower().replace("cl", "").replace(",", ".")) * 10))
                if re.search(r"(?i)\bmagnum\b", wine):
                    fmt = 1500
                rows.append(_mk(venue_id, main, re.sub(r"(?i)\s*\bmagnum\b", "", wine), producer, s + " | " + head,
                                _eur(m.group("price")), region=do or region, grapes=grapes, fmt=fmt))
            entry = []
            continue
        if _upper(s) and not entry or _upper(s) and len(entry) == 0:
            if AMAR_TYPE.match(s):
                main, glass, region = _sec(s.title()), bool(AMAR_GLASS.search(s)), None
            elif AMAR_GLASS.search(s):
                glass = True
            elif not re.search(r" - |–", s):
                region = s.title()
                if "CHAMPAGNE" in s and "COTEAUX" not in s and re.search(r"(?i)escum|espum", main):
                    main = "Escumosos · Champagne"
            continue
        if not entry and "–" not in s:                 # 'Piemonte' under 'D.O.C.G. BAROLO', stray '1er' superscripts
            if len(s) < 40 and not re.search(r"\d", s):
                region = f"{region} · {s}" if region else s
            continue
        entry.append(s)
    return rows


# ==========================================================================
# Maymanta (Grand Hyatt rooftop): HTML, 'NAME YEAR' / ['14€'] '65€' / 'Producer / DO / grapes'
# ==========================================================================
HTML_PRICE = re.compile(rf"^({PRICE})\s*€$")
MAY_SECTION = re.compile(r"(?i)champ|cava|corpinnat|espumos|blanco|rosado|tinto|dulce|brisad|clarete|grand format|"
                         r"mill[ée]sim|blanc de|^roses$")
DO_START = re.compile(r"(?i)^(?:d\.?o\.?|doca|doq|aoc|a\.o\.c|igp|igt|ig|docg?|vt|valle|pdo|qba|wo|gi|ava)\b")


def _may_heading(l: str) -> bool:
    return len(l) < 30 and "/" not in l and "%" not in l and not DO_START.match(l)


def es_bcn_rest_maymanta(venue_id: str, raw: bytes) -> list[WineRow]:
    """Maymanta: Elementor listing; each wine is a heading 'NAME YEAR', one or two prices ('14€' glass,
    '65€' bottle; two prices = glass + bottle) and a detail line 'Producer / DO / grapes'. Type headings
    ('champanges', 'BLANCO NACIONAL', 'ROSADOS', 'TINTO internacional', 'Vinos Dulces'...) give the section;
    country headings the region. 'GRAND FORMAT' (size not stated) is skipped; detail lines that start with
    the DO have no producer."""
    lines = [l for l in _html_lines(raw) if l]
    try:
        start = next(i for i, l in enumerate(lines) if l.upper() == "CARTA DE VINOS")
    except StopIteration:
        start = 0
    rows: list[WineRow] = []
    section, region = "?", None
    i = start + 1
    while i < len(lines):
        l = lines[i]
        if re.match(r"(?i)nochebuena|suscr[ií]bete|horario", l):
            break
        if i + 1 < len(lines) and HTML_PRICE.match(lines[i + 1]):
            prices = []
            j = i + 1
            while j < len(lines) and HTML_PRICE.match(lines[j]):
                prices.append(_eur(HTML_PRICE.match(lines[j]).group(1)))
                j += 1
            det = []
            while j < len(lines) and not (j + 1 < len(lines) and HTML_PRICE.match(lines[j + 1])) \
                    and not _may_heading(lines[j]) and not HTML_PRICE.match(lines[j]):
                det.append(lines[j])
                j += 1
            detail = " / ".join(det)
            i = j
            parts = [p.strip() for p in detail.split("/")] if detail else []
            producer = parts[0] if parts and " / " in detail and not DO_START.match(parts[0]) else None
            do = next((p for p in parts if DO_START.match(p)), None)
            if re.search(r"(?i)grand format", section):
                continue
            glass, bottle = (prices[0], prices[-1]) if len(prices) >= 2 else (None, prices[0])
            rows.append(_mk(venue_id, section, l, producer, f"{l} | {detail}",
                            bottle, glass=glass, region=do or region))
            continue
        if MAY_SECTION.search(l):
            sub = l if not _upper(l) else l.title()
            sub = re.sub(r"(?i)^champanges$", "Champagnes", re.sub(r"(?i)^cavas$", "Cava", sub))
            if re.search(r"(?i)mill[ée]sim|blanc de|^roses$", l) and re.search(r"(?i)champ", section):
                section = f"{section.split(' · ')[0]} · {sub}"
            else:
                section = sub
            region = None
        elif len(l) < 30:
            region = l.title()
        i += 1
    return rows


def es_bcn_rest_maymanta_fetch(list_url: str) -> bytes:
    """The host sometimes answers with a short page without the wine listing (same URL, HTTP 200):
    try up to three times, politely spaced (robots.txt checked on every request)."""
    s = requests.Session()
    body = b""
    for attempt in range(3):
        try:
            r = _pget(list_url, s)
        except requests.HTTPError:
            if attempt == 2:
                raise
            continue
        body = r.content
        if b"jet-listing-grid__item" in body:
            return body
    return body


# ==========================================================================
# Hisop: WordPress tabs with TablePress tables: <strong>Wine</strong> <small>Producer<br>DO, grapes</small> | price
# ==========================================================================
def es_bcn_rest_hisop(venue_id: str, raw: bytes) -> list[WineRow]:
    """Hisop (Michelin star): '/es/bodega/' page, one tab per type (Cava/Champagne, Blancs, Negres, Rosats,
    Dolços, Petits = half bottles '3/8' / '1/2'); each row: wine (bold), producer and 'DO, grapes' (small),
    price. The Jerez tab (8 € a glass) is skipped."""
    soup = _soup(raw)
    names = {a["href"].lstrip("#"): clean_space(a.get_text()) for a in soup.select("ul.wpb_tabs_nav a[href^='#']")}
    rows: list[WineRow] = []
    for tab in soup.select("div.wpb_tab"):
        tab_name = names.get(tab.get("id", ""), "?")
        if re.match(r"(?i)jerez", tab_name):
            continue
        section = tab_name
        for tr in tab.select("tr"):
            tds = tr.find_all("td")
            if not tds:
                continue
            strong = tds[0].find("strong")
            small = tds[0].find("small")
            price = _eur(EUR.search(tds[-1].get_text()).group(1)) if len(tds) > 1 and EUR.search(tds[-1].get_text()) else None
            if strong is None:
                continue
            name = clean_space(strong.get_text(" "))
            if price is None and small is None:
                if name and tab_name.startswith(("Petits", "Cava")):
                    section = f"{tab_name} · {name.title()}"
                continue
            if price is None:
                continue
            det = [clean_space(t) for t in small.get_text("\n").split("\n") if clean_space(t)] if small else []
            producer = det[0] if det else None
            region, _, grapes = (det[1].partition(",") if len(det) > 1 else ("", "", ""))
            fmt = None
            fm = re.match(r"^(3/8|1/2)\s+", name)
            if fm:
                fmt, name = 375, name[fm.end():]
            rows.append(_mk(venue_id, _sec(section), name, producer, clean_space(tr.get_text(" ")), price,
                            region=clean_space(region) or None, grapes=clean_space(grapes) or None, fmt=fmt))
    return rows


# ==========================================================================
# Berbena: '[Producer] YEAR|NV Wine – grapes – DO   price' (producer only on its first wine)
# ==========================================================================
BERBENA_LINE = re.compile(r"^\s*(?P<prod>.*?)\s*(?P<year>(?:19|20)\d{2}|NV|MV|SA)\s+(?P<body>\S.+?)\s{2,}"
                          r"(?P<price>\d{1,4}(?:[.,]\d{1,2})?)\s*$")
BERBENA_HEAD = re.compile(r"^\s{20,}(?P<sec>[A-ZÀ-Ú][A-ZÀ-Ú ,–'-]+?)\s+/\s+\d{1,3}\s*$")
CAT_TYPES = [(re.compile(r"(?i)bombolles"), "Espumosos"), (re.compile(r"(?i)brisat"), "Vinos naranja"),
             (re.compile(r"(?i)fortificats|dol[çc]os"), "Dulces / Generosos"), (re.compile(r"(?i)vin jaune"), "Blancs")]


def es_bcn_rest_berbena(venue_id: str, raw: bytes) -> list[WineRow]:
    """Berbena (Gràcia, ~600 labels): page header 'BOMBOLLES – MÈTODE TRADICIONAL / 5' gives the section;
    country / region headings; each wine 'Producer 2022 Wine – grapes – D.O. …   price', the producer printed
    only on its first wine (kept for the next ones). Magnums: 'Wine – Negre, 150cl – grapes – DO'. Lines
    without a vintage (a few sherries) are skipped because producer and wine cannot be told apart."""
    rows: list[WineRow] = []
    section, producer, region = "?", None, None
    started = False
    for line in _pdf_lines(raw):
        s = line.strip()
        if not s:
            continue
        h = BERBENA_HEAD.match(line)
        if h:
            started = True
            section = h.group("sec").title()
            for rx, es in CAT_TYPES:
                if rx.search(section):
                    section = f"{section} / {es}"
            continue
        if not started:
            continue
        m = BERBENA_LINE.match(line)
        if not m:
            if len(s) < 40 and not re.search(r"\d", s):
                region = s.title() if s.isupper() else region
                producer = None if not s.isupper() else producer
            continue
        if m.group("prod"):
            producer = _tidy(m.group("prod"))
        parts = [p.strip() for p in re.split(r"\s+–\s+", m.group("body"))]
        wine, rest = parts[0], parts[1:]
        fmt, sec = None, section
        if rest and re.search(r"\d{2,3}\s*cl\b", rest[0]):
            fm = re.search(r"(\d{2,3}(?:,\d)?)\s*cl", rest[0])
            fmt = int(round(float(fm.group(1).replace(",", ".")) * 10))
            kind = re.sub(r",?\s*\d{2,3}(?:,\d)?\s*cl", "", rest[0]).strip(" ,")
            if kind:
                sec = f"{section} · {kind}"
            rest = rest[1:]
        fm = re.search(r"\s(\d{2,3}(?:,\d)?)\s*cl$", wine)
        if fm:
            fmt = int(round(float(fm.group(1).replace(",", ".")) * 10))
            wine = wine[:fm.start()]
        grapes = rest[0] if rest else None
        do = " – ".join(rest[1:]) or region
        year = m.group("year")
        rows.append(_mk(venue_id, sec, wine, producer, s, _eur(m.group("price")),
                        year=year if year[0].isdigit() else "", region=do, grapes=grapes, fmt=fmt))
    return rows


# ==========================================================================
# Dos Pebrots: table PDF read with word positions (pdftotext -bbox)
# ==========================================================================
DP_SKIP = re.compile(r"(?i)cerves|aperitiu|a copes|alcohol|sense alcohol|sin alcohol|refresc|destil|licor|caf[eè]")
DP_YEAR = re.compile(r"^(?:(?:19|20)\d{2}|NV|-)$")
DP_PRICE = re.compile(r"^(\d{1,4}(?:[.,]\d{1,2})?)€$")


def es_bcn_rest_dospebrots(venue_id: str, raw: bytes) -> list[WineRow]:
    """Dos Pebrots (Albert Raurich): 31-page table, columns name/producer (two lines), DO/country,
    grapes, farming codes, vintage, price. Each wine is a block of close lines; a block may hold several
    vintages, each with its price (one row per vintage); two prices with one vintage are glass + bottle
    (sherries). 'Magnum' closes each type (the rest of that page is 1500 ml). Beers, aperitifs,
    alcohol-free drinks and the by-the-glass pages are skipped."""
    from .region_n26_north import _pdf_words, _rows_by_y
    rows: list[WineRow] = []
    title, sub = "?", None
    for words in _pdf_words(raw):
        top = " ".join(t for _, t in _rows_by_y([w for w in words if w[1] < 42]))
        if top.strip():
            title, sub = clean_space(top), None
        magnum, plain_head = False, None
        body = sorted([w for w in words if w[1] > 85], key=lambda w: w[1])
        blocks: list[list] = []
        for w in body:
            if blocks and w[1] - blocks[-1][-1][1] <= 20:
                blocks[-1].append(w)
            else:
                blocks.append([w])
        for b in blocks:
            name_rows = [t for _, t in _rows_by_y([w for w in b if w[0] < 165])]
            prices = [(w[1], w[3]) for w in b if w[0] > 430 and DP_PRICE.match(w[3])]
            if not prices:
                head = " ".join(name_rows)
                if re.fullmatch(r"(?i)magnums?", head.strip()):
                    magnum = True
                elif "/" in head:
                    sub, plain_head = clean_space(head), None
                elif head.strip() and len(name_rows) == 1:
                    plain_head = clean_space(head)        # 'Vin Jaune': the lines below are its producers
                continue
            if DP_SKIP.search(title) or (sub and DP_SKIP.search(sub)) or not name_rows:
                continue
            wine = name_rows[0]
            producer = name_rows[1] if len(name_rows) > 1 else None
            if producer is None and plain_head:
                wine, producer = plain_head, name_rows[0]
            do_rows = [t for _, t in _rows_by_y([w for w in b if 165 <= w[0] < 265])]
            grapes = ", ".join(t for _, t in _rows_by_y([w for w in b if 265 <= w[0] < 365])) or None
            text = " ".join(t for _, t in _rows_by_y(b))
            fm = re.search(r"(\d{2,3})\s?cl\b", text)
            fmt = 1500 if magnum else (int(fm.group(1)) * 10 if fm else None)
            region = next((r for r in do_rows if not re.search(r"\d+\s?cl", r)), None)
            years = sorted([(w[1], w[3]) for w in b if w[0] > 430 and DP_YEAR.match(w[3])])
            prices.sort()
            pairs: list[tuple[str, float | None, float | None]]
            if len(years) == len(prices) and len(prices) > 1:
                pairs = [(y, None, _eur(DP_PRICE.match(p).group(1))) for (_, y), (_, p) in zip(years, prices)]
            else:
                vals = [_eur(DP_PRICE.match(p).group(1)) for _, p in prices]
                y = years[0][1] if years else ""
                pairs = [(y, min(vals) if len(vals) == 2 else None, max(vals))]
            sec = _sec(f"{title} · {sub}" if sub else title)
            for y, glass, price in pairs:
                rows.append(_mk(venue_id, sec, wine, producer, text, price, glass=glass,
                                year=y if DP_YEAR.match(y or "") and y[:1].isdigit() else "",
                                region=region, grapes=grapes, fmt=fmt))
    return rows


REGION_IMPORTERS = {
    "es_bcn_rest_windsor": es_bcn_rest_windsor,
    "es_bcn_rest_7portes": es_bcn_rest_7portes,
    "es_bcn_rest_amar": es_bcn_rest_amar,
    "es_bcn_rest_maymanta": es_bcn_rest_maymanta,
    "es_bcn_rest_hisop": es_bcn_rest_hisop,
    "es_bcn_rest_berbena": es_bcn_rest_berbena,
    "es_bcn_rest_dospebrots": es_bcn_rest_dospebrots,
}
REGION_FETCHERS = {
    "es_bcn_rest_maymanta_fetch": es_bcn_rest_maymanta_fetch,
}
