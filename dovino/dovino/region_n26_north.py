"""Importers for Paolo's list of 26/11/2026, northern batch (Milan, Lombardy,
Turin, Piedmont, Verona). Sources are in sources_n26_north.json (ids and
importer names prefixed ``n26n_``).

Every importer has the usual signature ``fn(venue_id, raw) -> list[WineRow]``
and is registered in ``REGION_IMPORTERS``; sources that need more than one
HTTP request have a fetcher in ``REGION_FETCHERS`` (``fn(list_url) -> bytes``).
Every request goes through ``shops._get`` (same UA, robots.txt checked for
each URL, 401/403/429 -> Blocked) and ``roma._sleep_for`` (>= 1.5 s between
requests, or the site's Crawl-delay when it asks for more).

Paolo's per-venue instructions (skip glasses, beer, cocktails, spirits,
non-alcoholic drinks, named sections; keep the bottle price) are applied in
each importer; pipeline.keep_row removes the rest. Venues on EnoWeb use the
existing ``enoweb`` importer and need no code here.
"""
from __future__ import annotations

import json
import re

import requests

from .model import WineRow
from .roma import ProducerSplitter, ZW_RX, _sleep_for
from .shops import Blocked, _get, _pdf_text, _split_urls
from .shops import _pdf_pages as _npages
from .region_extra import (_first_sep, _html_lines, _is_glass, _last_sep, _mk, _price, _skip, _split_columns,
                           _tidy, _upper)
from .textutil import clean_space, find_vintage

YEAR = r"(?:19[4-9]\d|20[0-3]\d)"
YEAR_RX = re.compile(rf"(?<!\d){YEAR}(?!\d)")
NV_RX = re.compile(r"(?i)^(?:s\.?\s?a\.?|n\.?\s?v\.?|nv|mv|sa|s/a|sans ann[ée]e|-)$")
PRICE = r"\d{1,4}(?:[.,]\d{1,2})?"
SECTION_SKIP = re.compile(r"(?i)calic|bicchier|glass|mescita|coravin|birr|beer|cocktail|distillat|spirit|liquor|"
                          r"amar[io]\b|grapp|whisk|\brum\b|\bgin\b|vodka|cognac|armagnac|analcol|soft drink|"
                          r"\bsake\b|sidr|cider|kombucha|caff[eè]|\bacqu[ae]\b|tisan|vermouth|degustazion|percors|"
                          r"wine pairing|aperitiv|digestiv|oli\b|sigar|caraff|sfus")


# ==========================================================================
# Shared helpers
# ==========================================================================
def _pget(url: str, s: requests.Session) -> requests.Response:
    """Polite GET: robots.txt (shops._get), then >= 1.5 s / Crawl-delay."""
    _sleep_for(url)
    r = _get(url, s)
    r.raise_for_status()
    return r


def _clean(l: str) -> str:
    return ZW_RX.sub("", l).replace(" ", " ").replace(" ", " ").rstrip()


def _pdf_pages(raw: bytes, layout: bool | str = True) -> list[list[str]]:
    return [[_clean(l) for l in p.splitlines()] for p in _pdf_text(raw, layout).split("\f")]


def _page_sizes(raw: bytes) -> list[tuple[float, float]]:
    import subprocess
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(raw)
        f.flush()
        out = subprocess.run(["pdfinfo", "-f", "1", "-l", "9999", f.name], capture_output=True).stdout.decode(errors="replace")
    return [(float(a), float(b)) for a, b in re.findall(r"Page\s+\d+ size:\s+([\d.]+) x ([\d.]+)", out)]


def _pdf_halves(raw: bytes, cut: float = 0.5, layout: bool | str = True, min_w: float = 0) -> list[list[str]]:
    """Each page cropped into a left and a right half (2-up or two-column pages): [left, right, left, ...].
    Pages narrower than min_w are kept whole."""
    out = []
    for n, (w, h) in enumerate(_page_sizes(raw), 1):
        if w < min_w:
            out.append([_clean(l) for l in _pdf_text(raw, layout, n, n).splitlines()])
            continue
        for x0, x1 in ((0, w * cut), (w * cut, w)):
            t = _pdf_text(raw, layout, n, n, crop=(x0, 0, x1 - x0, h))
            out.append([_clean(l) for l in t.splitlines()])
    return out


def _pdf_flat(raw: bytes, layout: bool | str = True, cols: bool = False, at: int | None = None) -> list[str]:
    out: list[str] = []
    for p in _pdf_pages(raw, layout):
        out += (_split_columns(p, at) if cols else p) + [""]
    return out


def _years(s: str) -> list[str]:
    return YEAR_RX.findall(s)


def _dedupe(rows: list[WineRow]) -> list[WineRow]:
    seen, out = set(), []
    for r in rows:
        k = (r.wine.lower(), (r.producer or "").lower(), r.vintage, r.format_ml, r.price_bottle)
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def _sec_skip(sec: str | None) -> bool:
    return bool(sec and SECTION_SKIP.search(sec))


def _fmt(*texts: str | None) -> int | None:
    t = " ".join(x for x in texts if x)
    if re.search(r"(?i)\bjeroboam\b|\b3\s*(?:l|lt|litri)\b", t):
        return 3000
    if re.search(r"(?i)\bmagnum\b|\b1[.,]5\s*(?:l|lt|litri)\b|\b150\s*cl\b|\bmg\b", t):
        return 1500
    if re.search(r"(?i)\b0[.,]375\b|\b37[.,]5\s*cl\b|\b375\s*ml\b|\bmezz[ae]\b|\bhalf\b|\b½\b", t):
        return 375
    return None


def _caps_head(s: str) -> tuple[str | None, str]:
    """'CA' DEL BOSCO Franciacorta Brut' -> ('Ca' Del Bosco', 'Franciacorta Brut'): leading upper-case run."""
    toks = s.split()
    i = 0
    while i < len(toks) and _upper(toks[i]) and re.search(r"[A-ZÀ-Ý]{2}|^[A-Z]\.?$|^&$", toks[i]):
        i += 1
    if 0 < i < len(toks):
        return _titled(" ".join(toks[:i])), " ".join(toks[i:])
    return None, s


def _titled(s: str) -> str:
    """Upper-case producer names -> Title Case (keeps short particles lower)."""
    if not _upper(s):
        return s
    out = []
    for w in s.split():
        lw = w.lower()
        out.append(lw if lw in ("di", "de", "del", "della", "dei", "e", "et", "du", "des", "la", "le", "d'", "da")
                   and out else (lw[:1].upper() + lw[1:]))
    t = " ".join(out)
    return re.sub(r"(?<=['’])([a-zà-ý])", lambda m: m.group(1).upper(), t)


# ==========================================================================
# Generic line engine: one wine per line ending with a price (text PDFs and
# HTML pages read as lines). Upper-case lines without a price are sections.
# The body is split into wine / producer by `split`:
#   last_comma  'Wine 2021, Producer'          first_comma 'Producer, Wine 2021'
#   last_dash   'Wine 2021 – Producer'         first_dash  'Producer – Wine'
#   caps_head   'PRODUCER Wine 2021'           caps_tail   'Wine 2021 PRODUCER'
#   splitter    'Producer Wine' (roma.ProducerSplitter, guessed)
#   after_year  'Wine 2021 Producer'           none        no producer
# ==========================================================================
TAIL_PRICE = re.compile(r"^(?P<body>\S.*?)\s*(?:€\s*)?(?<![\d.,])(?P<price>\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d{1,4}(?:[.,]\d{1,2})?)"
                        r"(?:\s*(?:€|euro|eur)\.?)?\s*$", re.I)


def _split_body(body: str, split: str, splitter: ProducerSplitter | None = None) -> tuple[str, str | None, bool]:
    body = _tidy(body)
    if split == "last_comma":
        if "," in body:
            w, p = body.rsplit(",", 1)
            return _tidy(w), _tidy(p) or None, False
        return body, None, False
    if split == "first_comma":
        if "," in body:
            p, w = body.split(",", 1)
            return _tidy(w), _tidy(p) or None, False
        return body, None, False
    if split == "last_dash":
        w, p = _last_sep(body)
        return w, p, False
    if split == "first_dash":
        p, w = _first_sep(body, (" – ", " — ", " - ", "– ", " -"))
        return w, p, False
    if split == "caps_head":
        p, w = _caps_head(body)
        return w, p, False
    if split == "caps_tail":
        toks = body.split()
        j = len(toks)
        while j > 0 and _upper(toks[j - 1]) and re.search(r"[A-ZÀ-Ý]{2}|^&$|^[A-Z]\.?$", toks[j - 1]) \
                and not re.fullmatch(r"DOCG?|IGT|IGP|AOC|DOP|AOP|MG|BIO|[IVX]+", toks[j - 1]):
            j -= 1
        if 0 < j < len(toks):
            return " ".join(toks[:j]), _titled(" ".join(toks[j:])), False
        return body, None, False
    if split == "after_year":
        m = None
        for m in re.finditer(rf"(?<!\d){YEAR}(?!\d)|\b[Ss]\.\s?[Aa]\.?(?=\s)", body):
            pass
        if m and body[m.end():].strip():
            return _tidy(body[:m.end()]), _tidy(body[m.end():]), False
        return body, None, False
    if split == "splitter" and splitter is not None:
        return splitter.split(body)
    return body, None, False


def _line_engine(venue_id: str, lines: list[str], split: str, skip_rx: re.Pattern | None = None,
                 start_rx: re.Pattern | None = None, stop_rx: re.Pattern | None = None,
                 section_rx: re.Pattern | None = None, grapes_next: bool = False, min_price: float = 0,
                 glass_max: float | None = None, takeaway_rx: re.Pattern | None = None) -> list[WineRow]:
    items, section, started = [], "?", start_rx is None
    for i, l in enumerate(lines):
        st = l.strip()
        if not st:
            continue
        if not started:
            started = bool(start_rx.search(st))
            if not started:
                continue
        if stop_rx and stop_rx.search(st):
            break
        m = TAIL_PRICE.match(st)
        is_sec = (section_rx.search(st) if section_rx else (_upper(st) and len(st) < 60 and not m))
        if is_sec and not (m and not section_rx):
            section = clean_space(st)
            continue
        if not m or re.fullmatch(r"[\d\s.,€]+", st):
            continue
        body = re.sub(r"\s{2,}", "  ", m.group("body")).strip()
        nxt = next((x.strip() for x in lines[i + 1:i + 2] if x.strip()), "")
        grapes = nxt if grapes_next and nxt and not TAIL_PRICE.match(nxt) and not _upper(nxt) else None
        items.append((section, body, _price(m.group("price")), st, grapes))
    splitter = ProducerSplitter([_no_year_body(b) for _, b, _, _, _ in items]) if split == "splitter" else None
    rows = []
    for section, body, price, st, grapes in items:
        if _sec_skip(section) or (skip_rx and (skip_rx.search(section) or skip_rx.search(body))):
            continue
        if price is None or price < min_price or (glass_max and price <= glass_max):
            continue
        body = re.sub(r"\s*[.…]{3,}\s*", " ", body)
        years = _years(body)
        wine, producer, guessed = _split_body(re.sub(r"\s{2,}", " ", body), split, splitter)
        rows.append(_mk(venue_id, section, wine, producer, st, price, year=years[0] if years else "-",
                        grapes=grapes, fmt=_fmt(body, section), guessed=guessed))
    return rows


def _no_year_body(b: str) -> str:
    return clean_space(YEAR_RX.sub(" ", b))


# ==========================================================================
# Remulass (Milan): 'Wine “Label” 2023, Producer   48' + 'grapes_Region'.
# ==========================================================================
def n26n_remulass_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    return _line_engine(venue_id, _pdf_flat(raw), "last_comma", grapes_next=True)


# ==========================================================================
# Belé (Milan): 2-up pages, 'NAME .... 2022 .... 45€' then
# 'grapes / Producer – Place'. Two vintages share a line: '2020/2021 ... 55€/45€'.
# ==========================================================================
DOT_LINE = re.compile(r"^(?P<name>\S.*?)\s*[.…]{3,}[.,\s…]*(?P<year>(?:" + YEAR + r"|S\.?\s?A\.?)(?:\s*/\s*" + YEAR +
                      r")?)?\s*[.…\s]*?\s*(?P<price>" + PRICE + r")\s*€(?:\s*/\s*(?P<p2>" + PRICE + r")\s*€)?\s*(?:N\.?D\.?)?$")


def n26n_bele_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section = "?"
    for lines in _pdf_halves(raw, min_w=700):
        for i, l in enumerate(lines):
            s = l.strip()
            if not s:
                continue
            m = DOT_LINE.match(s)
            if not m:
                if re.fullmatch(r"[A-ZÀ-Ý’' ]+(?:/[A-Z’' ]+)?(?:\s*\(.*\))?", s) and "/" in s or re.search(
                        r"(?i)al calice|by the glass|magnum|dessert|birre", s) and _upper(s):
                    section = s.split("/")[0].strip().title()
                elif re.fullmatch(r"\d+\s+BEL[ÉE] - CARTA DEI VINI - .*", s):
                    pass
                continue
            if _sec_skip(section):
                continue
            nxt = next((x.strip() for x in lines[i + 1:i + 3] if x.strip()), "")
            producer, grapes = None, None
            if "/" in nxt and not DOT_LINE.match(nxt):
                grapes, rest = nxt.split("/", 1)
                producer = re.split(r"\s+[–-]\s+|\s*/\s*", rest.strip())[0]
            years = re.findall(YEAR + r"|S\.?\s?A\.?", m.group("year") or "")
            prices = [m.group("price")] + ([m.group("p2")] if m.group("p2") else [])
            wine = m.group("name").strip(" .")
            fmt = 1500 if re.search(r"(?i)magnum", section) else None
            for j, y in enumerate(years or [None]):
                p = prices[min(j, len(prices) - 1)]
                rows.append(_mk(venue_id, section, wine, producer, s + " | " + nxt, _price(p),
                                year=y if y and y[0].isdigit() else "-", grapes=_tidy(grapes) or None, fmt=fmt))
    return rows


# ==========================================================================
# Al Fresco (Milan): HTML, 'Wine DOC 2023 Producer' then a grapes line; no
# prices (labels only). Region headings are letter-spaced ('t o s c a n a').
# ==========================================================================
GRAPES_LINE = re.compile(r"(?i)^(?:\d+\s?%|blend|prevalentemente|\(|[a-zàèéìòù’' ]+(?:,| e )[a-zàèéìòù’' ,]+$|[a-zàèéìòù’'\s]+$)")


def n26n_alfresco_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    start = next((i for i, l in enumerate(lines) if re.match(r"(?i)^bollicine|^spumanti|^vini bianchi", l)), 0)
    rows, section, region, frag = [], "?", None, []
    for l in lines[start:]:
        if re.fullmatch(r"(?:\S ){2,}\S", l):                          # 'p i e m o n t e'
            region, frag = l.replace(" ", "").title(), []
            continue
        if re.match(r"(?i)^vini |^champagne$|^franciacorta$|^trento|^francesi$|^italiani$", l) and not _years(l):
            section, frag = l, []
            continue
        if re.search(r"(?i)copyright|privacy|cookie|p\.?\s?iva", l):
            break
        m = re.search(rf"\b({YEAR})(?:/(?:\d{{2}}|{YEAR}))?\b", l)
        if not m:
            if GRAPES_LINE.match(l) or len(l) > 60:
                frag = []
            else:
                frag.append(l)
            continue
        wine = clean_space(" ".join(frag[-2:] + [l[:m.start()]]))
        producer = _tidy(re.sub(r"^(?:\((?:Bio|Isola[^)]*)\)\s*)+|^(?:DOCG?|IGT|AOC)\b", "", l[m.end():].strip()))
        producer = _tidy(re.sub(r"^\(.*?\)", "", producer))
        frag = []
        if not wine:
            continue
        rows.append(_mk(venue_id, section, wine, producer or None, l, None, year=m.group(1), region=region,
                        fmt=375 if re.search(r"(?i)mezze", section) else None))
    return rows


# ==========================================================================
# Osteria dell'Acquabella (Milan): 'Producer - Wine' / 'Region' pairs under
# Rossi / Bianchi / da Dessert / Spumanti / Rosati; no prices, no vintages.
# ==========================================================================
def n26n_acquabella_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    heads = {"Rossi", "Bianchi", "da Dessert", "Spumanti", "Rosati"}
    start = max(i for i, l in enumerate(lines[:60]) if l in heads)          # after the tab bar
    start = next(i for i, l in enumerate(lines) if i > start - 1 and l in heads and lines[i + 1] not in heads)
    rows, section = [], "?"
    i = start
    while i < len(lines) - 1:
        l = lines[i]
        i += 1
        if l in heads:
            section = l
            continue
        if l.startswith("Osteria dell"):
            break
        if " - " not in l or l == "Mostra altri":
            continue
        producer, wine = l.split(" - ", 1)
        region = lines[i]
        i += 1                                                          # the region line
        cl = re.search(r"\(cl\s*(\d+)\)", wine)
        rows.append(_mk(venue_id, section, re.sub(r"\s*\(cl\s*\d+\)", "", wine), producer, l, None, year="-",
                        region=region, fmt=int(cl.group(1)) * 10 if cl else None))
    return rows


# ==========================================================================
# Giulio Pane e Ojo (Milan): price tiers ('€24,00') followed by 'Wine' (one or
# two lines) / 'Producer (Region)' [€ 75,00]. The glass and house-wine part
# that follows the bottles repeats some labels and is skipped.
# ==========================================================================
def n26n_giulio_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    start = next(i for i, l in enumerate(lines) if l == "I ROSSI")
    rows, section, price, buf = [], "I Rossi", None, []
    for l in lines[start:]:
        if re.match(r"(?i)al calice|vino della casa", l):
            break
        if l in ("I ROSSI", "I BIANCHI", "LE BOLLICINE"):
            section, buf = l.title(), []
            continue
        m = re.fullmatch(r"€\s*(\d+[.,]\d{2})(?:\s*/.*)?", l)
        if m:
            price, buf = _price(m.group(1)), []
            continue
        if l.startswith("i nostri vini"):
            buf = []
            continue
        m = re.fullmatch(r"(.+?)\s*\(\s*([^()]+?)\s*\)(?:\s*€\s*(\d+[.,]\d{2}))?", l)
        if m and buf:
            producer = re.sub(r"^“[^”]+”\s*", "", m.group(1))
            label = re.match(r"^“[^”]+”", m.group(1))
            wine = " ".join(buf + ([label.group(0)] if label else []))
            rows.append(_mk(venue_id, section, wine, producer, " | ".join(buf + [l]), _price(m.group(3)) or price,
                            year="-", region=m.group(2).title()))
            buf = []
            continue
        buf.append(l)
    return _dedupe(rows)


# ==========================================================================
# Qromo (platform, Eden Wine & More): the page embeds its menu as JS arrays
# (menus, menusCategories, menusItems). Only the menu named 'Carta dei vini'
# is read; price is in cents; the producer is in the description
# ('Piemonte, Poderi Colla, Nebbiolo…' or 'Tenuta Il Poggione, Toscana. …').
# ==========================================================================
PLACE_RX = re.compile(r"(?i)^(?:piemonte|lombardia|veneto|friuli|friuli[- ]venezia[- ]giulia|trentino|alto adige|toscana|"
                      r"umbria|marche|lazio|abruzzo|molise|campania|puglia|basilicata|calabria|sicilia|sardegna|liguria|"
                      r"emilia|emilia[- ]romagna|valle d.aosta|francia|borgogna|bourgogne|champagne|loira|alsazia|"
                      r"bordeaux|rodano|germania|austria|spagna|portogallo|isola di \w+|bolgheri.*|franciacorta|"
                      r"oltrep[oò].*|valtellina|langhe|etna|jura|provenza|italia|c[oô]te de[s]? .*|montagne de reims|vall[ée]e de la marne|.*\bdoc[g]?\b.*)$")


def _qromo_arr(t: str, name: str):
    i = t.find(f"const {name} = ")
    return json.JSONDecoder(strict=False).raw_decode(t[i + len(name) + 9:])[0] if i >= 0 else []


def n26n_qromo(venue_id: str, raw: bytes) -> list[WineRow]:
    t = raw.decode("utf-8", errors="replace")
    menus = {m["menu_id"]: m.get("name") or "" for m in _qromo_arr(t, "menus")}
    cats = {c["menu_category_id"]: (c["name"], menus.get(c["menu_id"], "")) for c in _qromo_arr(t, "menusCategories")}
    rows = []
    for it in _qromo_arr(t, "menusItems"):
        cat, menu = cats.get(it["category_id"], ("?", ""))
        if not re.search(r"(?i)carta dei vini", menu) or _sec_skip(cat) or not it.get("available", 1):
            continue
        name = clean_space(it["name"])
        take = re.search(r"\(asporto\s*(\d+)\s*€?\)", name, re.I)
        name = _tidy(re.sub(r"\(asporto[^)]*\)", "", name, flags=re.I))
        desc = clean_space(it.get("ingredients") or "")
        first = re.split(r"\.\s|\n", desc)[0]
        parts = [_tidy(x) for x in first.split(",") if _tidy(x)]
        producer = next((x for x in parts if not PLACE_RX.match(x) and not re.search(r"%|purezza|\d", x)), None)
        region = next((x for x in parts if PLACE_RX.match(x)), None)
        price = it["price"] / 100 if it.get("price") else None
        rows.append(_mk(venue_id, cat, name, producer, f"{it['name']} | {first} | {it.get('price')}", price,
                        region=region, takeaway=float(take.group(1)) if take else None))
    return rows


# ==========================================================================
# Food Writers (Milan): blocks 'PRODUCER' / 'Wine' (1-2 lines) /
# 'grapes   2023|N.D.A.|Dég. 2026   Region   € 58,00'. The glass pages
# (before 'Ancestrali e Rifermentati') are skipped.
# ==========================================================================
def n26n_foodwriters_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [l.strip() for l in _pdf_flat(raw) if l.strip()]
    start = next(i for i, l in enumerate(lines) if l.startswith("Ancestrali"))
    rows, section, producer, buf = [], "Bollicine", None, []
    for l in lines[start:]:
        m = re.match(r"^(?P<grapes>.*?)\s{2,}(?:(?P<meta>(?:Dég\.?\s*[\d/]+|N\.D\.A?\.?|\d{3,4}))\s+)?(?:(?P<region>[^€]*?)\s+)?€\s*(?P<price>[\d.,]+)$", l)
        if m:
            if producer and buf:
                meta = m.group("meta") or ""
                y = meta if re.fullmatch(YEAR, meta) else None
                wine = " ".join(buf)
                if not y:
                    yy = re.search(r"Mill\.?\s*[’']?(\d{2,4})", wine)
                    y = (yy.group(1) if len(yy.group(1)) == 4 else "20" + yy.group(1)) if yy else None
                rows.append(_mk(venue_id, section, re.sub(r"\s*\bMAGNUM\b", "", wine), producer,
                                f"{producer} | {wine} | {l}", _price(m.group("price")), year=y or "-",
                                grapes=_tidy(m.group("grapes")), region=_tidy(m.group("region")) or None,
                                fmt=_fmt(wine)))
            buf = []
            continue
        if l.startswith("Continua da") or l.startswith("@") or "food-writers" in l:
            continue
        if _upper(l) and len(l) > 2 and not re.match(r"^\d", l):
            producer, buf = _titled(l), []
            continue
        if re.fullmatch(r"(?i)bollicine|bianchi.*|rossi.*|rosati|macerati|orange.*|vini dolci.*|champagne|"
                        r"metodo classico|italia.*|francia|germania|austria|slovenia|spagna|"
                        r"ancestrali.*|montagne de reims|c[oô]te des .*|vall[ée]e de .*|aube|.*marne", l):
            section = l if not re.fullmatch(r"(?i)italia.*|francia|germania|austria|slovenia|spagna|montagne.*|"
                                            r"c[oô]te.*|vall[ée]e.*|aube|.*marne", l) else section
            buf = []
            continue
        if re.match(r"^\d+%|^[A-Z][a-z]+ [A-Z][a-z]+, ", l) and buf:
            continue                                                 # grapes wrapped onto a line
        buf.append(l)
        buf = buf[-2:]
    return rows


# ==========================================================================
# Cantina Piemontese (Milan), pdftotext reading order: 'Wine' (1-2 lines) /
# 'Az. Producer | 2019 …' [/ '| 2016 Riserva' more vintages] / price lines
# (one per vintage). Map pages (upper-case vineyard names) are ignored.
# ==========================================================================
AZ_LINE = re.compile(r"^Az[.,]\s*(?P<prod>[^|]*?)\s*(?:\|\s*(?P<rest>.*))?$")
CP_SECTIONS = re.compile(r"^(?:BOLLICINE|BIANCHI|ROSSI|ROSATI|DOLCI|PASSITI|VINI DOLCI.*|MAGNUM|GRANDI FORMATI|CHAMPAGNE)$")


def n26n_az_blocks_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [_clean(l).strip() for l in _pdf_text(raw, False).splitlines()]
    rows, section, buf = [], "?", []
    i = 0
    while i < len(lines):
        l = lines[i]
        i += 1
        if not l:
            continue
        if CP_SECTIONS.match(l):
            section, buf = l.title(), []
            continue
        m = AZ_LINE.match(l)
        if not m or not buf:
            if _upper(l) or re.fullmatch(r"[\d.,\s]+", l) or len(l) > 90:
                buf = []
            else:
                buf = (buf + [l])[-2:]
            continue
        producer = _tidy(m.group("prod"))
        metas = [m.group("rest") or ""]
        while i < len(lines) and (lines[i].startswith("|") or not lines[i]):
            if lines[i]:
                metas.append(lines[i].lstrip("| "))
            i += 1
        prices = []
        while i < len(lines) and (re.fullmatch(r"\d{1,4}(?:\.\d{3})*,\d{2}", lines[i]) or not lines[i]):
            if lines[i]:
                prices.append(_price(lines[i]))
            i += 1
        wine = " ".join(buf)
        buf = []
        for k, meta in enumerate(metas):
            y = re.match(rf"\s*({YEAR})", meta)
            price = prices[k] if k < len(prices) else (prices[0] if len(metas) == 1 and prices else None)
            extra = re.search(r"(?i)\briserva\b|\bmagnum\b", meta)
            rows.append(_mk(venue_id, section, wine + (" " + extra.group(0) if extra and extra.group(0).lower() not in wine.lower() else ""),
                            producer, f"{wine} | {l} | {meta} | {price}", price, year=y.group(1) if y else "-",
                            fmt=_fmt(meta, wine)))
    return rows


REGION_IMPORTERS = {
    "n26n_az_blocks_pdf": n26n_az_blocks_pdf,
    "n26n_foodwriters_pdf": n26n_foodwriters_pdf,
    "n26n_qromo": n26n_qromo,
    "n26n_giulio_html": n26n_giulio_html,
    "n26n_acquabella_html": n26n_acquabella_html,
    "n26n_remulass_pdf": n26n_remulass_pdf,
    "n26n_alfresco_html": n26n_alfresco_html,
    "n26n_bele_pdf": n26n_bele_pdf,
}
REGION_FETCHERS: dict = {}
