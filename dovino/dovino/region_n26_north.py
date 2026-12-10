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
from .region_piemonte import SuffixSplitter
from .roma import ProducerSplitter, ZW_RX, _pdf_blobs, _sleep_for, linked_pdfs_fetch
from .shops import Blocked, _get, _pdf_text, _split_urls
from .shops import _pdf_pages as _npages
from .region_extra import (_name_price_items, _rows_from_items, _first_sep, _html_lines, _is_glass, _last_sep, _mk, _price, _skip, _split_columns,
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


def _two_line_items(lines: list[str], is_heading, start_rx: re.Pattern | None = None,
                    stop_rx: re.Pattern | None = None, max_name: int = 2) -> list[dict]:
    """Items whose price sits at the end of the LAST line: name lines (up to
    max_name, not headings) + the price line. -> {section, name, body, price, raw}."""
    items, section, started, buf = [], "?", start_rx is None, []
    for l in lines:
        st = l.strip()
        if not st:
            continue
        if not started:
            started = bool(start_rx.search(st))
            if not started:
                continue
            if is_heading(st):
                section = st
            continue
        if stop_rx and stop_rx.search(st):
            break
        m = TAIL_PRICE.match(st)
        if m and not re.fullmatch(r"[\d\s.,€]+", st):
            items.append({"section": section, "name": buf[-max_name:], "body": _tidy(m.group("body")),
                          "price": _price(m.group("price")), "raw": " | ".join(buf[-max_name:] + [st])})
            buf = []
            continue
        if is_heading(st):
            section, buf = st, []
            continue
        buf.append(st)
    return items


# ==========================================================================
# Ratanà (Milan): 'Wine 2022, Producer,' / '[grapes] - Place   45' (the
# producer is on the second line when the first has none: 'Producer – Place').
# Glass list and 'La selezione del mese' (repeats) skipped (Paolo).
# ==========================================================================
def n26n_ratana_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _pdf_flat(raw)
    def head(s): return bool(re.fullmatch(r"[A-Z][A-Z ’'&]+|Bolle|Bianchi|Rossi|Rosati|Orange|Macerati|Dolci|Annate storiche", s))
    items = _two_line_items(lines, head, re.compile(r"^VALLE D'AOSTA$"))
    rows, region = [], None
    for it in items:
        name = clean_space(" ".join(it["name"]))
        body = it["body"]
        if not name:
            continue
        name_n, grapes = re.sub(r"\s*\[[^\]]*\]", "", name), (re.findall(r"\[([^\]]*)\]", name + " " + body) or [None])[0]
        body_n = _tidy(re.sub(r"\[[^\]]*\]", "", body))
        name_n = name_n.rstrip(" ,")
        y = None
        for y in re.finditer(rf"(?<![\d“\"])({YEAR})(?![\d”\"])", name_n):
            pass
        producer = None
        if y and _tidy(name_n[y.end():]):
            producer = _tidy(name_n[y.end():].lstrip(".,"))
            wine = _tidy(name_n[:y.end()])
        else:
            wine = name_n
            if "," in name_n and not y:
                wine, producer = [_tidy(x) for x in name_n.rsplit(",", 1)]
            elif re.search(r"\s[–-]\s", body_n):
                producer = _tidy(re.split(r"\s[–-]\s", body_n)[0])
        rows.append(_mk(venue_id, it["section"], wine, producer or None, it["raw"], it["price"],
                        year=y.group(1) if y else "-", grapes=grapes, fmt=_fmt(name)))
    return rows


# ==========================================================================
# Generic 'producer header' engine: a producer line, then its wines each on a
# line ending with a price, each optionally followed by ONE description line
# (grapes). A line right after an item is its description; any other
# non-price line is a producer (or a section when it matches `section_rx`).
# ==========================================================================
GRAPE_RX = re.compile(r"(?i)\b(?:chardonnay|pinot|nebbiolo|sangiovese|barbera|dolcetto|cabernet|merlot|syrah|shiraz|"
                      r"riesling|sauvignon|glera|moscato|malvasia|trebbiano|vermentino|nerello|corvin\w*|rondinella|"
                      r"molinara|lagrein|teroldego|schiava|garganega|cortese|arneis|timorasso|erbaluce|fiano|greco|"
                      r"falanghina|aglianico|primitivo|negroamaro|nero d.avola|grillo|catarratto|carricante|cannonau|"
                      r"carignan\w*|grenache|gamay|chenin|meunier|petit verdot|tannat|refosco|ribolla|friulano|"
                      r"kerner|sylvaner|gew[uü]rztraminer|traminer|muller|müller|incrocio|croatina|uva rara|bonarda|"
                      r"montepulciano|verdicchio|pecorino|passerina|sagrantino|canaiolo|colorino|ciliegiolo|freisa|"
                      r"grignolino|ruch[eè]|pelaverga|vespolina|chiavennasca|marzemino|vitovska|terrano|albana|"
                      r"lambrusco|ancellotta|garnacha|tempranillo|albari[nñ]o|mencia|viognier|marsanne|roussanne|"
                      r"semillon|s[eé]millon|aligot[eé]|savagnin|poulsard|trousseau|mourv[eè]dre|cinsault|blend|uve)\b")


GRAPE_EXTRA = re.compile(r"(?i)\b(?:franc|nero|nera|noir|blanc|bianco|bianca|grigio|gris|mascalese|cappuccio|gentile|"
                         r"aromatica|aromatico|di|d.|del|della|e|and|et|vieilles|rosso|rossa|giallo|gialla|nobile|"
                         r"renano|italico|bianco|petit|gros|meunier|semillon|cuvée|varie|altri|other|uve|blend|in|"
                         r"prevalenza|vitigni|autoctoni|internazionali|corvinone|nebbiolo|spanna|vespolina|bonarda)\b")


def _desc_like(s: str) -> bool:
    """Grapes / description line ('100% Glera', 'Chardonnay, Pinot Bianco', 'Cabernet Franc')."""
    if re.search(r"\d\s*%|%\s*\w", s):
        return True
    if not GRAPE_RX.search(s):
        return False
    rest = GRAPE_EXTRA.sub(" ", GRAPE_RX.sub(" ", s))
    return not re.sub(r"[\s,;/&+\-–().]+", "", rest)


def _prodhead_engine(venue_id: str, lines: list[str], section_rx: re.Pattern, start_rx: re.Pattern | None = None,
                     stop_rx: re.Pattern | None = None, desc_lines: int = 1, prod_fn=None,
                     price_rx: re.Pattern = TAIL_PRICE, skip_rx: re.Pattern | None = None) -> list[WineRow]:
    rows, section, producer, started, after = [], "?", None, start_rx is None, 0
    for l in lines:
        st = l.strip()
        if not st or re.fullmatch(r"\d{1,3}", st):
            continue
        if not started:
            started = bool(start_rx.search(st))
            if started and section_rx.search(st):
                section = st
            continue
        if stop_rx and stop_rx.search(st):
            break
        if section_rx.search(st):
            section, producer, after = clean_space(st), None, 0
            continue
        m = price_rx.match(st)
        if m and rows and re.fullmatch(rf"{YEAR}", m.group("body").strip()) and rows[-1].producer == producer:
            last = rows[-1]                                    # '2016   € 65': another vintage of the last wine
            if not (_sec_skip(section) or (skip_rx and skip_rx.search(section))):
                rows.append(_mk(venue_id, section, last.wine, producer, f"{producer} | {last.wine} | {st}",
                                _price(m.group("price")), year=m.group("body").strip(), fmt=last.format_ml))
            continue
        if m and m.group("body").strip() and not re.fullmatch(r"[\d\s.,€]+", m.group("body")):
            body = re.sub(r"\s{2,}", "  ", m.group("body")).strip()
            after = desc_lines
            if _sec_skip(section) or (skip_rx and skip_rx.search(section + " " + body)):
                continue
            years = _years(body)
            wine = _tidy(re.sub(rf"\s{{2,}}(?:{YEAR}|s\.?\s?a\.?|n\.?v\.?)\s*$", "", body, flags=re.I))
            rows.append(_mk(venue_id, section, re.sub(r"\s{2,}", " ", wine), producer, f"{producer} | {st}",
                            _price(m.group("price")), year=years[-1] if years else "-", fmt=_fmt(body, section)))
            continue
        if (after > 0 and not (_upper(st) and not _desc_like(st) and re.search(r"[A-ZÀ-Ý]{3}", st))) or _desc_like(st):
            after = max(0, after - 1)
            if rows and rows[-1].grapes is None and rows[-1].producer == producer and re.search(r"%|,|\b[a-z]", st):
                rows[-1].grapes = st
            continue
        producer = prod_fn(st) if prod_fn else _titled(_tidy(re.split(r"\s+[–-]\s+", st)[0]))
    return rows


# ==========================================================================
# Generic wrapped table: 'Wine   Producer   2020   90€' where a long cell
# wraps onto the lines just above and below the price line (pdftotext
# centres the row). Continuation lines are split at the producer column.
# ==========================================================================
WRAP_ITEM = re.compile(rf"^(?P<pre>.*?\S)\s{{2,}}(?P<year>{YEAR}|n\.?\s?v\.?|s\.?\s?a\.?|m\.?a\.?|-)?\s*(?:€\s*)?"
                       r"(?P<price>\d{1,4}(?:[.,]\d{2})?)\s*€?\s*$", re.I)


def _segments(l: str) -> list[tuple[int, str]]:
    return [(m.start(), m.group(0)) for m in re.finditer(r"\S+(?: \S+)*", l)]


def _wrapped_table(venue_id: str, lines: list[str], is_heading, skip_rx: re.Pattern | None = None,
                   min_prod_x: int = 20) -> list[WineRow]:
    entries = []                                    # ('item'|'cont'|'head', line)
    for l in lines:
        st = l.strip()
        if not st or re.fullmatch(r"\d{1,3}", st):
            continue
        if is_heading(st):
            entries.append(("head", st))
        elif WRAP_ITEM.match(l.rstrip()) and len(_segments(l)) >= 3:
            entries.append(("item", l.rstrip()))
        else:
            entries.append(("cont", l.rstrip()))
    def info(l):
        m = WRAP_ITEM.match(l)
        segs = _segments(m.group("pre"))
        return m, segs, any(x < min_prod_x for x, _ in segs), any(x >= min_prod_x for x, _ in segs)

    idx = [k for k, e in enumerate(entries) if e[0] == "item"]
    lacks = {k: not all(info(entries[k][1])[2:]) for k in idx}
    owner: dict[int, int] = {}                          # cont line index -> item index
    for n, k in enumerate(idx):
        prev = idx[n - 1] if n else None
        conts = [j for j in range((prev or -1) + 1, k) if entries[j][0] == "cont"]
        if prev is not None and entries[prev + 1:k] and any(entries[j][0] == "head" for j in range(prev + 1, k)):
            hp = max(j for j in range(prev + 1, k) if entries[j][0] == "head")
            conts_a = [j for j in conts if j < hp]
            conts = [j for j in conts if j > hp]
            for j in conts_a:
                owner[j] = prev
            prev = None
        if prev is None:
            for j in conts:
                owner[j] = k
            continue
        if lacks[prev] and not lacks[k]:
            cut = len(conts)
        elif lacks[k] and not lacks[prev]:
            cut = 0
        else:
            cut = (len(conts) + 1) // 2
        for j in conts[:cut]:
            owner[j] = prev
        for j in conts[cut:]:
            owner[j] = k
    items, section, last_px = [], "?", None
    for k, (kind, l) in enumerate(entries):
        if kind == "head":
            section = l
            continue
        if kind != "item":
            continue
        m, segs, _, _ = info(l)
        prod_x = next((x for x, t in segs if x >= min_prod_x), None) or last_px
        last_px = prod_x
        mine = [entries[j][1] for j in sorted(owner) if owner[j] == k]
        above = [x for j, x in zip(sorted(j for j in owner if owner[j] == k), mine) if j < k]
        below = [x for j, x in zip(sorted(j for j in owner if owner[j] == k), mine) if j > k]
        wine, prod = [], []
        for ln in above + [m.group("pre")] + below:
            for x, t in _segments(ln):
                (prod if prod_x is not None and x >= prod_x - 2 else wine).append(t)
        items.append((section, " ".join(wine), " ".join(prod), m.group("year"), _price(m.group("price")), l))
    rows = []
    for section, wine, prod, year, price, l in items:
        if _sec_skip(section) or (skip_rx and skip_rx.search(section)):
            continue
        rows.append(_mk(venue_id, section, wine, prod or None, l.strip(), price,
                        year=year if year and year[0].isdigit() else "-", fmt=_fmt(wine, section)))
    return rows


# ==========================================================================
# Multi-page fetcher: list_url = 'url1 | url2 | …' (one category page each);
# the blob is JSON {"pages": [{"url", "html"}]} (same shape as region_extra).
# ==========================================================================
def n26n_pages_fetch(list_url: str) -> bytes:
    s = requests.Session()
    pages = []
    for u in _split_urls(list_url):
        r = _pget(u, s)
        pages.append({"url": u, "html": r.content.decode(r.encoding or "utf-8", errors="replace")})
    return json.dumps({"pages": pages}).encode()


def _blob_pages(raw: bytes) -> list[dict]:
    try:
        return json.loads(raw)["pages"]
    except (ValueError, KeyError):
        return [{"url": "", "html": raw.decode("utf-8", errors="replace")}]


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
    start = max((i for i, l in enumerate(lines[:60]) if l in heads), default=0)          # after the tab bar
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


# ==========================================================================
# Frangente (Milan): 'Producer – Wine 2021 (grapes)   53' under region /
# type headings; glass, sweet-by-the-glass, spirits, beer, vermouth skipped.
# ==========================================================================
SHORT_HEAD = re.compile(r"^[^\d€()\[\]]{2,45}$")


def n26n_frangente_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = _line_engine(venue_id, _pdf_flat(raw), "first_dash", section_rx=SHORT_HEAD)
    for r in rows:
        r.wine, r.grapes = re.sub(r"\s*\([^)]*\)\s*$", "", r.wine), (re.findall(r"\(([^)]*)\)", r.raw) or [None])[-1]
    return [r for r in rows if not (re.search(r"(?i)dolci", r.section) and (r.price_bottle or 0) < 20)]


# ==========================================================================
# Il Passerotto (Saronno): producer header / 'Wine  2023  € 40' / grapes.
# Glass page, spirits, amari and grappe skipped (Paolo).
# ==========================================================================
PASSEROTTO_SEC = re.compile(r"^(?:[A-Z][A-Z ’'&]{3,}|VINI Da dessert.*|la [A-Z]+.*|Vini al calice)$")


def n26n_passerotto_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    return _prodhead_engine(venue_id, _pdf_flat(raw), PASSEROTTO_SEC, start_rx=re.compile(r"^SPUMANTI E CHAMPAGNE"))


# ==========================================================================
# I Castagni (Vigevano): nine PDFs linked from the Cantina page (fetcher
# n26n_castagni: every '<n>-….pdf'), columns 'Wine  Producer  2020  86,00';
# ranges '2014-2016  70,00-85,00' give one row per vintage.
# ==========================================================================
def n26n_castagni_fetch(list_url: str) -> bytes:
    return linked_pdfs_fetch(list_url, r"^\d[-_]")


def _cols(l: str) -> list[str]:
    return [c for c in re.split(r"\s{2,}", l.strip()) if c]


def _wpyp_rows(venue_id: str, lines: list[str], section: str = "?", skip_rx: re.Pattern | None = None,
               sec_rx: re.Pattern | None = None) -> list[WineRow]:
    """Column table 'Wine  Producer  Year  Price' (year column optional)."""
    rows = []
    for l in lines:
        c = _cols(re.sub(r"€\s*", "", l))
        if len(c) < 3 or not re.fullmatch(r"[\d.,\-– ]+", c[-1]) or not re.search(r"\d[,.]\d{2}|^\d{2,4}$", c[-1]):
            if len(c) == 1 and (sec_rx.search(c[0]) if sec_rx else (_upper(c[0]) and len(c[0]) < 50)):
                section = c[0]
            continue
        if _sec_skip(section) or (skip_rx and skip_rx.search(section)):
            continue
        prices = [_price(x) for x in re.split(r"\s*[-–]\s*", c[-1]) if x.strip()]
        yr = c[-2] if re.fullmatch(r"[\d\s\-–/]+|s[.,]?\s?a\.?|n\.?\s?[vm]\.?", c[-2], re.I) else None
        rest = c[:-2] if yr is not None else c[:-1]
        if len(rest) < 2:
            wine, producer = (rest[0] if rest else ""), None
        else:
            wine, producer = " ".join(rest[:-1]), rest[-1]
        years = re.findall(r"\d{4}", yr or "")
        if len(years) == 2 and len(prices) == 2:
            pairs = list(zip(years, prices))
        elif len(years) == 2 and len(prices) == 1 and "-" in (yr or ""):
            pairs = [(None, prices[0])]                                         # a range of vintages, one price
        else:
            pairs = [(years[0] if years else None, prices[0])]
        for y, pr in pairs:
            rows.append(_mk(venue_id, section, wine, _titled(producer) if producer else None, l.strip(), pr,
                            year=y or "-", fmt=_fmt(wine, section)))
    return rows


def n26n_castagni_pdfs(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    for pdf in _pdf_blobs(raw):
        lines = _pdf_flat(pdf)
        section = next((l.strip() for l in lines if l.strip()), "?")
        rows += _wpyp_rows(venue_id, lines, section)
    return rows


def n26n_wpyp_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """One PDF, columns 'Wine  Producer  Year  Price' under upper-case sections."""
    return _wpyp_rows(venue_id, _pdf_flat(raw))


def n26n_collina_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Collina: same columns; magnums and beers skipped (Paolo)."""
    return _wpyp_rows(venue_id, _pdf_flat(raw), skip_rx=re.compile(r"(?i)magnum|birr"))


def n26n_gigianca_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Al Gigianca: 'Appellation Wine grapes   Producer   2023   € 30,00'; take-away = price - 7 €
    ('riduzione di € 7,00 sul prezzo esposto'), except wines marked '*'. Glass list and beers skipped."""
    sec = re.compile(r"^(?:Vini .{0,40}|Le Mezze Bottiglie.*|I Grandi Formati.*|Champagne.{0,30}|Il Pinot Nero.{0,20}|La Birra.*)$")
    rows = _wpyp_rows(venue_id, _pdf_flat(raw), sec_rx=sec)
    for r in rows:
        r.wine = re.sub(r"^natural\s+", "", r.wine)
        if r.price_bottle and "*" not in r.raw and r.price_bottle > 14:
            take = r.price_bottle - 7
            r.flags.append(f"takeaway:{take:g}")
    return rows


# ==========================================================================
# Upper-case producer headers, 'Wine   2023   55' items, grapes line below
# (La Corte del Noce and others). Sections are centred upper-case lines
# starting with VINI / BOLLICINE / CHAMPAGNE …
# ==========================================================================
CAPS_SEC = re.compile(r"^(?:VINI\b.*|BOLLICINE.*|SPUMANTI.*|CHAMPAGNE|METODO CLASSICO.*|MAGNUM.*|MEZZE.*|GRANDI FORMATI.*|"
                      r"ROSSI|BIANCHI|ROSATI|ORANGE.*|MACERATI|DOLCI|PASSITI.*|DESSERT.*|FORMATI.*|BIRRE.*|DISTILLATI.*)$")


def n26n_caps_producer_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    return _prodhead_engine(venue_id, _pdf_flat(raw), CAPS_SEC)


# ==========================================================================
# Da Annetta (Varese): 'L E T T E R - S P A C E D  W I N E   PRODUCER   ’15',
# no prices (labels only). The words of the wine are recovered from the
# pdftotext -raw line that has the same letters.
# ==========================================================================
def _nospace(s: str) -> str:
    return re.sub(r"\s+", "", s)


def n26n_annetta_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    raw_lines = {_nospace(l): clean_space(l) for l in _pdf_text(raw, "raw").splitlines() if l.strip()}
    rows, section = [], "?"
    for l in _pdf_flat(raw):
        c = _cols(l)
        if len(c) == 1 and re.fullmatch(r"(?i)vini \w+|spumanti|champagne|bollicine|vini da dessert.*|magnum.*|mezze.*", c[0]):
            section = c[0]
            continue
        if len(c) < 2 or not _upper(c[0]) or _sec_skip(section):
            continue
        y = c[-1] if re.fullmatch(r"[’‘'`]\s?\d{2}.*", c[-1]) else None
        producer = c[-2] if y else c[-1]
        if not _upper(producer) or len(c) > (3 if y else 2):
            continue
        key = _nospace(" ".join(c))
        full = raw_lines.get(key)
        wine = full[:len(full) - len(" ".join(c[-2:] if y else c[-1:]))] if full else c[0]
        if full and _nospace(" ".join(c[-2:] if y else c[-1:])) and not _nospace(full).endswith(_nospace(" ".join(c[-2:] if y else c[-1:]))):
            wine = c[0]
        yy = re.match(r"[’‘'`]\s?(\d{2})", y) if y else None
        year = ("19" if yy and int(yy.group(1)) > 40 else "20") + yy.group(1) if yy else "-"
        wine = _titled(_tidy(wine))
        rows.append(_mk(venue_id, section, wine, _titled(producer), l.strip(), None, year=year, fmt=_fmt(wine)))
    return rows


# ==========================================================================
# Trattoria di Coronate (Morimondo): table blocks 'Producer' / 'Wine
# [ageing]  2019  12,5  € 68,00' (one price line per vintage, before or after
# the wine line) / 'grapes'. A section title ends with ':'.
# ==========================================================================
AGEING_RX = re.compile(r"(?i)mesi|anni|barrique|acciaio|legno|anfora|cemento|tonneau|botte|lieviti|^\+$|cocciopesto|"
                       r"^grandi\b|^affinamento|^solera|^vasca|^inox|^uova")
CORONATE_PRICE = re.compile(r"^(?P<text>.*?)\s*(?P<year>(?:19|20)\d{2}|N\.?M\.?|S\.?A\.?)?\s+(?P<vol>\d{1,2}(?:,\d)?)\s+€\s*(?P<price>[\d.,]+)$")


def _pdf_words(raw: bytes) -> list[list[tuple[float, float, float, str]]]:
    """Words of each page with their box (x0, y0, height, text), from pdftotext -bbox."""
    import html as _html
    import subprocess
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(raw)
        f.flush()
        out = subprocess.run(["pdftotext", "-bbox", f.name, "-"], capture_output=True, check=False).stdout
    pages = []
    for pg in out.decode("utf-8", "replace").split("<page ")[1:]:
        pages.append([(float(x0), float(y0), float(y1) - float(y0), _html.unescape(t)) for x0, y0, x1, y1, t in
                      re.findall(r'<word xMin="([\d.]+)" yMin="([\d.]+)" xMax="([\d.]+)" yMax="([\d.]+)">([^<]*)</word>', pg)])
    return pages


def _rows_by_y(words, tol=2.5):
    rows: list[list] = []
    for w in sorted(words, key=lambda w: (w[1], w[0])):
        if rows and abs(rows[-1][0][1] - w[1]) <= tol:
            rows[-1].append(w)
        else:
            rows.append([w])
    return [(sum(w[1] for w in r) / len(r), " ".join(w[3] for w in sorted(r))) for r in rows]


def n26n_coronate_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Each wine is a few lines in the left column (producer, wine, grapes; a long name wraps on one
    more line); the ageing sits in a middle column and the vintages with their prices in a right
    column, centred on the wine, so a vintage line may come before the producer (Paolo 10/12:
    «Bartolo Mascarello» read as a wine). Read with the word positions: the wines are the runs of
    close left-column lines, and each price line goes to the wine whose lines it is nearest to."""
    rows: list[WineRow] = []
    for words in _pdf_words(raw):
        title = [w for w in words if w[2] > 14 and w[1] < 70]
        if not title:
            continue
        section = " ".join(w[3] for w in sorted(title, key=lambda w: w[0])).rstrip(":")
        body = [w for w in words if w[1] > 75 and w[2] < 14]
        left = _rows_by_y([w for w in body if w[0] < 355])
        right = _rows_by_y([w for w in body if w[0] >= 440])
        entries: list[list] = []
        for y, t in left:
            if re.fullmatch(r"\d{1,3}", t):
                continue
            # lines of one wine are 13.4-13.6 pt apart; the next wine starts after a wider gap (15.5 pt or
            # more), or overlaps the line before it when the list is squeezed
            if entries and 6 < y - entries[-1][-1][0] < 14.6:
                entries[-1].append((y, t))
            else:
                entries.append([(y, t)])
        # some pages have no wider gap between wines: there a run of lines is cut every three lines
        entries = [c for e in entries for c in ([e] if len(e) <= 4 else [e[i:i + 3] for i in range(0, len(e), 3)])]
        entries = [e for e in entries if len(e) >= 2]
        if not entries:
            continue
        for y, t in right:
            m = re.search(r"(?P<year>(?:19|20)\d{2}(?:/(?:19|20)\d{2})?|N\.?M\.?|S\.?A\.?)?\s*(?P<vol>\d{1,2}(?:[,.]\d)?)\s+€\s*(?P<price>[\d.,]+)\s*$", t)
            if not m:
                continue
            e = min(entries, key=lambda e: abs((e[0][0] + e[-1][0]) / 2 - y))
            lines = [x[1].rstrip(".") for x in e]
            prod = lines[0]
            grapes = lines[-1] if len(lines) > 2 else None
            wine = " ".join(lines[1:-1]) if len(lines) > 2 else lines[1]
            y0 = m.group("year")
            year = y0.split("/")[0] if y0 and y0[0].isdigit() else "-"
            rows.append(_mk(venue_id, section, wine, prod, f"{prod} | {wine} | {t}", _price(m.group("price")),
                            year=year, grapes=grapes, fmt=_fmt(wine, section)))
    return [r for r in _dedupe(rows) if not _sec_skip(r.section)]


# ==========================================================================
# Da Giacomo (Pizzighettone): HTML items 'Wine' / '2021|N.M.' / 'Producer' /
# '€ 45,00'. Stops at the sweet & fortified wines and spirits (Paolo).
# ==========================================================================
def n26n_dagiacomo_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    rows, section = [], "?"
    for i, l in enumerate(lines):
        if re.match(r"(?i)vini dolci|distillati", l):
            break
        if re.fullmatch(r"(?i)champagne|spumanti italiani|vini bianchi italiani|vini rossi italiani|slovenia|francia", l):
            section = l
            continue
        m = re.fullmatch(r"€\s*([\d.,]+)", l)
        if not m or i < 3:
            continue
        a, b, c = lines[i - 3], lines[i - 2], lines[i - 1]
        if re.fullmatch(rf"{YEAR}|N\.?M\.?|S\.?A\.?|N\.?V\.?", b):
            wine, year, producer = a, b, c
        else:
            wine, year, producer = b, "-", c
        if re.fullmatch(r"€.*|[A-Z’' ]+|.*:", wine):
            continue
        rows.append(_mk(venue_id, section, wine, producer, f"{wine} | {year} | {producer} | {l}", _price(m.group(1)),
                        year=year if year[0].isdigit() else "-", fmt=_fmt(wine)))
    return rows


# ==========================================================================
# I 5 Campanili (Busto Arsizio): HTML 'WINE' / 'Producer 2024' / '40,00 €'
# after the food menu; glass suggestions and services come before and are
# skipped.
# ==========================================================================
def n26n_campanili_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    start = next(i for i, l in enumerate(lines) if re.match(r"Vini (?:Bianchi|Rossi)", l))
    rows, section, half = [], "?", False
    for i in range(start, len(lines)):
        l = lines[i]
        if re.match(r"(?i)^(?:vini |bollicine|champagne|spumanti|mezze bottiglie)", l) and not re.search(r"\d", l):
            section = l if not half else f"Mezze bottiglie {l}"
            half = half or l.startswith("Mezze")
        m = re.fullmatch(r"([\d.,]+)\s*€", l)
        if not m:
            continue
        prod, wine = lines[i - 1], lines[i - 2]
        y = re.search(rf"\s*\b({YEAR}|S\.?A\.?)\s*$", prod)
        producer = _titled(prod[:y.start()] if y else prod)
        if re.fullmatch(r"[\d.,]+\s*€", wine) or _sec_skip(section):
            continue
        rows.append(_mk(venue_id, section, _titled(wine), _tidy(producer) or None, f"{wine} | {prod} | {l}",
                        _price(m.group(1)), year=y.group(1) if y and y.group(1)[0].isdigit() else "-",
                        fmt=375 if half else _fmt(wine)))
    return rows


# ==========================================================================
# Osteria Numero 2 (San Giorgio Bigarello): '.' / 'Label' / 'Appellation
# 2022 PRODUCER 750 ml € 33,00' / '(grapes)'.
# ==========================================================================
def n26n_numero2_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    rows, section, label = [], "?", None
    for l in lines:
        if re.match(r"(?i)birre\b|distillat|grapp", l):
            break
        l2 = l.lstrip(". ").strip()
        offers = list(re.finditer(rf"(?:\b({YEAR})\s+)?(\d{{3,4}})\s*ml\s*€\s*([\d.,]+)", l2))
        if not offers:
            if l.strip() == ".":
                label = None
            elif re.fullmatch(r"(?i)vini? .*|bollicine.*|spumanti.*|champagne.*", l2) and len(l2) < 40:
                section, label = l2, None
            elif not l2.startswith("(") and not PLACE_RX.match(l2) and " – " not in l2:
                label = l2
            continue
        body = l2[:offers[0].start()].strip()
        if offers[0].group(1):
            body += " " + offers[0].group(1)
        wine, producer, _ = _split_body(re.sub(rf"\s*\b{YEAR}\s*$", "", body), "caps_tail")
        wine = clean_space(f"{label or ''} {wine}")
        label = None
        if _sec_skip(section):
            continue
        for o in offers:
            y = o.group(1) or (_years(body) or ["-"])[-1]
            rows.append(_mk(venue_id, section, wine, producer, l2, _price(o.group(3)), year=y,
                            fmt=int(o.group(2)) if o.group(2) != "750" else None))
    return rows


# ==========================================================================
# Il Poggio (Poggiridenti): glass list first (skipped), then upper-case
# producer / ' Wine 2021   € 35' / ' 2016   € 65' (another vintage).
# 'Le Piccole' (half bottles) skipped (Paolo).
# ==========================================================================
POGGIO_SEC = re.compile(r"^(?:ROSSI|BIANCHI|BOLLICINE|SPUMANTI|CHAMPAGNE|ROSATI|DOLCI|PASSITI|LE PICCOLE|MAGNUM|VINI)\b.*$|"
                        r"^(?:Nebbiolo|Chiavennasca)$")


def n26n_poggio_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    # mixed-case region lines (national / foreign wines) are not producers: those rows stay without one
    return _prodhead_engine(venue_id, _pdf_flat(raw), POGGIO_SEC, start_rx=re.compile(r"15% di sconto"),
                            skip_rx=re.compile(r"(?i)le piccole"),
                            prod_fn=lambda l: _titled(l.strip()) if _upper(l) else None)


# ==========================================================================
# Sücar Brüsc (Mantova): 'PRODUCER Wine …   78   [ROSÈ]' (price sometimes on
# its own line), 'Uvaggio: …' below. Glass, beer, spirits, cocktails skipped.
# ==========================================================================
def n26n_sucar_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, section, pending = [], "?", None
    for l in _pdf_flat(raw):
        st = l.strip()
        if not st or st.startswith(("Uvaggio", "SÜCAR BRÜSC")):
            continue
        c = _cols(st)
        if len(c) >= 2 and c[-1] in ("Note",) or (len(c) >= 2 and c[-2:] == ["Bottiglia", "Note"]):
            section, pending = c[0], None
            continue
        if c and not re.search(r"\d", c[-1]) and len(c) >= 3 and re.fullmatch(r"\d{1,4}(?:[.,]\d{2})?", c[-2]):
            c = c[:-1]                                                  # note column ('ROSÈ', 'BIO')
        if len(c) == 1 and _upper(st) and not re.search(r"\d", st):
            section, pending = st, None
            continue
        if len(c) == 1 and re.fullmatch(r"\d{1,4}(?:[.,]\d{2})?", c[0]) and pending:
            name, price = pending, c[0]
        elif len(c) >= 2 and re.fullmatch(r"\d{1,4}(?:[.,]\d{2})?", c[-1]):
            name, price = " ".join(c[:-1]), c[-1]
        else:
            pending = st if _upper(st.split()[0]) else None
            continue
        pending = None
        if _sec_skip(section):
            continue
        producer, wine = _caps_head(name)
        if _skip(name) or re.search(r"(?i)\b(?:rum|gin|whisk|vodka|tequila|mezcal|calvados|bitter|spritz)\b", name):
            continue
        producer = _tidy(re.sub(r"\s*\([a-z]{2}\)\s*$", "", producer or "", flags=re.I)) or None
        y = _years(wine)
        rows.append(_mk(venue_id, section, wine, producer, f"{name} | {price}", _price(price), year=y[-1] if y else "-",
                        fmt=_fmt(wine)))
    return rows


# ==========================================================================
# Roteo (Musa Lago di Como): glass list, then 'WINE LIST': 'Producer, Wine[,
# grapes]   2018   85' under letter-spaced region headings.
# ==========================================================================
def n26n_roteo_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _pdf_flat(raw)
    rows = _line_engine(venue_id, lines, "first_comma", start_rx=re.compile(r"^WINE LIST$"),
                        section_rx=re.compile(r"^(?:[A-ZÀ-Ý’' ]{3,})$"))
    for r in rows:
        r.wine = _tidy(re.sub(rf"\s+(?:{YEAR}|s\.a\.)$", "", r.wine))
    return rows


# ==========================================================================
# Cut (Caravaggio): 'Wine PRODUCER (grapes)   2022   32' (producer = the
# upper-case run inside the line); grapes on the next line for Champagne.
# ==========================================================================
NOT_PRODUCER_CAPS = re.compile(r"^(?:DOCG?|IGT|IGP|AOC|AOP|DOP|VDT|BIO|IGT\.|D\.O\.C\.?G?\.?|I\.G\.T\.?|[IVX]+|MG|NV|SA|S\.A\.|BDB|BDN|XO|VSOP|N\.?V\.?)$")


def _mid_caps(body: str) -> tuple[str, str | None]:
    """'Roero Val dei Preti CORREGGIA (Roero Arneis)' -> ('Roero Val dei Preti', 'Correggia')."""
    toks = body.split()
    best = None
    i = 0
    while i < len(toks):
        if re.search(r"[A-ZÀ-Ý]{2}", toks[i]) and _upper(toks[i]) and not NOT_PRODUCER_CAPS.match(toks[i].strip(".,()")):
            j = i
            while j < len(toks) and (_upper(toks[j]) and re.search(r"[A-ZÀ-Ý]", toks[j]) or toks[j] in ("&", "-", "E", "DI", "DE")) \
                    and not toks[j].startswith("("):
                j += 1
            if best is None or j - i > best[1] - best[0]:
                best = (i, j)
            i = j
        else:
            i += 1
    if not best:
        return body, None
    wine = " ".join(toks[:best[0]] + toks[best[1]:])
    return _tidy(re.sub(r"\s*\([^)]*\)", "", wine)), _titled(" ".join(toks[best[0]:best[1]]).strip(" -&"))


def n26n_cut_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = _line_engine(venue_id, _pdf_flat(raw), "none", section_rx=re.compile(r"^[A-ZÀ-Ý’' ]{4,}$"))
    for r in rows:
        body = re.sub(rf"\s+(?:{YEAR}|s\.a\.)\s*$", "", r.wine)
        g = re.search(r"\(([^)]*)\)", body)
        r.wine, r.producer = _mid_caps(body)
        r.grapes = g.group(1) if g else None
        r.flags = [f for f in r.flags if f != "producer_missing"] + ([] if r.producer else ["producer_missing"])
    return rows


def n26n_strecciolo_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Osteria dello Strecciolo: wrapped table; the opening 'Proposte al bicchiere' is skipped."""
    lines = _pdf_flat(raw)
    start = next(i for i, l in enumerate(lines) if l.strip() == "BOLLICINE ITALIA")
    return _wrapped_table(venue_id, lines[start:], lambda s: bool(re.fullmatch(r"[A-ZÀ-Ý’'&.\- –]{3,}", s)))


# ==========================================================================
# Small HTML lists 'Name' / price line: Locanda Viola ('PRODUCER WINE … –
# REGION' / 'EURO 50') and Radicì ('Producer Wine 2021' / '42' / grapes).
# The producer is split off by roma.ProducerSplitter (guessed).
# ==========================================================================
def n26n_viola_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    items = _name_price_items(lines, re.compile(r"EURO\s*(?P<price>\d+(?:[.,]\d+)?)"), start_rx=re.compile(r"^Bollicine"),
                              heading_rx=re.compile(r"(?:Bollicine|Champagne|Ros[eè] |Bianchi |Rossi |Dolci|Passiti|Vini ).{0,30}"))
    for it in items:
        it["name"] = [_tidy(re.sub(r"\s+–\s+[^–]+$", "", n)) for n in it["name"]]
    items = [it for it in items if len(it["name"][-1]) < 90 and _upper(it["name"][-1][:12])]
    rows = _rows_from_items(venue_id, items, "head")
    for r in rows:
        r.producer, r.wine = (_titled(r.producer) if r.producer else None), _titled(r.wine)
    return rows


def n26n_radici_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    start = next(i for i, l in enumerate(lines) if l.startswith("Vini Rossi, Vini Bianchi"))
    items = _name_price_items(lines[start + 1:], re.compile(r"(?P<price>\d{1,4})"), heading_rx=re.compile(r"$^"))
    items = [it for it in items if not re.search(r"(?i)calice", it["name"][-1])]
    return _rows_from_items(venue_id, items, "head")


# ==========================================================================
# Vino Buono (Grumello del Monte): 'Wine' / 'Producer' pairs under upper-case
# type and region headings; no prices (labels only). 'Vini da dessert'
# (repeats the Lombard reds, Paolo) is skipped.
# ==========================================================================
def n26n_vinobuono_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    start = next(i for i, l in enumerate(lines) if l == "VINI ROSSI")
    end = next(i for i, l in enumerate(lines) if i > start and l == "Vini Rossi")
    rows, section, region, block = [], "?", None, []

    def flush():
        merged = []
        for l in block:
            if merged and (l[:1].islower() or (len(merged[-1].split()) == 1 and len(block) % 2)):
                merged[-1] += " " + l
            else:
                merged.append(l)
        for k in range(0, len(merged) - 1, 2):
            wine, producer = merged[k], merged[k + 1]
            if not re.search(r"(?i)dessert", section):
                rows.append(_mk(venue_id, section, wine, producer, f"{wine} | {producer}", None, region=region,
                                fmt=_fmt(wine, section)))

    for l in lines[start:end]:
        if re.fullmatch(r"[A-Z][A-Z ’'&]+", l) or l == "selezione Vino Buono":
            flush()
            block = []
            if l.startswith(("VINI", "CHAMPAGNE", "SPUMANTI", "MAGNUM", "PROGETTO")):
                section, region = l.title(), None
            else:
                region = l.title()
            continue
        block.append(l)
    flush()
    return rows


# ==========================================================================
# La Fortuna (Campagnola Cremasca): one page per type (fetcher n26n_pages),
# items 'WINE' / '2020' / 'GRAPES' / 'PRODUCER, PLACE (PROV)' / '€ 75'.
# ==========================================================================
def n26n_fortuna_html(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    for pg in _blob_pages(raw):
        lines = _html_lines(pg["html"])
        title = next((l for l in lines if re.fullmatch(r"(?i)(?:vini \w+'?|bollicine|champagne|dessert & vini dolci)\s*", l)), "?")
        if _sec_skip(title):
            continue
        for i, l in enumerate(lines):
            m = re.fullmatch(r"€\s*([\d.,]+)", l)
            if not m or i < 3:
                continue
            back = lines[max(0, i - 4):i]
            yi = next((k for k in range(len(back) - 1, -1, -1) if re.fullmatch(rf"{YEAR}|S\.?A\.?|N\.?V\.?|-", back[k])), None)
            if yi is None or yi == 0:
                continue
            wine, year = back[yi - 1], back[yi]
            rest = back[yi + 1:]
            producer = rest[-1].split(",")[0] if rest else None
            grapes = rest[0] if len(rest) > 1 else None
            rows.append(_mk(venue_id, title.title(), _titled(wine), _titled(producer) if producer else None,
                            " | ".join(back[yi - 1:] + [l]), _price(m.group(1)),
                            year=year if year[0].isdigit() else "-", grapes=grapes, fmt=_fmt(wine)))
    return rows


# ==========================================================================
# Trattoria Visconti (Ambivere): one page per type (fetcher n26n_pages),
# 'Wine Doc (2017)' / 'Producer' pairs under region headings; no prices.
# ==========================================================================
def n26n_visconti_html(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    for pg in _blob_pages(raw):
        lines = _html_lines(pg["html"])
        try:
            start = next(i for i, l in enumerate(lines) if l == "Prenota") + 1
        except StopIteration:
            continue
        section = lines[start] if start < len(lines) else "?"
        region = None
        k = start + 1
        while k < len(lines) - 1:
            l = lines[k]
            if re.search(r"(?i)newsletter|trattoria visconti|via de gasperi|cookie|©", l):
                break
            if re.search(r"\((?:\d{4}|s\.?a\.?|n\.?v\.?|[^)]*\d{4}[^)]*)\)\s*$", l) or re.search(r"(?i)\b(?:docg?|igt|aoc|igp)\b", l):
                rows.append(_mk(venue_id, section, re.sub(r"\s*\([^)]*\)\s*$", "", l), lines[k + 1], f"{l} | {lines[k + 1]}",
                                None, year=(_years(l) or ["-"])[-1], region=region, fmt=_fmt(l, section)))
                k += 2
                continue
            region = l
            k += 1
    return rows


# ==========================================================================
# San Tommaso 10 (Turin): 'PRODUCER   Place (Prov)' headers, items
# 'Wine 2019_grapes   85'. Legend and index skipped; glass list skipped.
# ==========================================================================
SANTOMMASO_SEC = re.compile(r"^(?:BOLLE|BIANCHI|ROSATI|ROSSI|RESTO|VINI|DOLCI|PASSITI|CALICE|AL CALICE|MAGNUM)\b[A-ZÀ-Ý’' ]*$|"
                            r"^(?:Champagne|Resto Francia|Piemonte|Resto d’Italia|Italia|Francia|Barolo|Barbaresco)$")


def n26n_santommaso_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = _prodhead_engine(venue_id, _pdf_flat(raw), SANTOMMASO_SEC, start_rx=re.compile(r"^BOLLE ITALIA$"), desc_lines=0,
                            prod_fn=lambda l: _titled(_cols(l)[0]))
    for r in rows:
        if "_" in r.wine:
            r.wine, r.grapes = [_tidy(x) for x in r.wine.split("_", 1)]
    return rows


# ==========================================================================
# Year-anchored column tables: the year column (2020 / s.a.) splits the line;
# `before` names the columns before it ('PW' producer+wine, 'W' wine) and
# `after` those after it ('P' producer, 'G' grapes, 'R' region, '.' other)
# up to the final price. A blank producer cell repeats the one above.
# ==========================================================================
YEAR_CELL = re.compile(rf"^(?:{YEAR}|s\.?\s?a\.?|n\.?\s?v\.?|m\.?a\.?|-)$", re.I)


def _year_cols(venue_id: str, lines: list[str], before: str, after: str, section_rx: re.Pattern,
               start_rx: re.Pattern | None = None, stop_rx: re.Pattern | None = None, prod_x: int | None = None,
               lead_rx: re.Pattern | None = None) -> list[WineRow]:
    rows, section, producer, started, last_text = [], "?", None, start_rx is None, None
    for l in lines:
        st = l.strip()
        if not st:
            continue
        if not started:
            started = bool(start_rx.search(st))
            if started and section_rx.search(st):
                section = st
            continue
        if stop_rx and stop_rx.search(st):
            break
        if section_rx.search(st):
            section, last_text = st, None
            continue
        line = lead_rx.sub("", l) if lead_rx else l
        segs = _segments(re.sub(r"€\s*", "", line.rstrip()))
        c = [t for _, t in segs]
        if len(c) < 3 or not re.fullmatch(r"\d{1,4}(?:[.,]\d{2})?", c[-1]):
            last_text = st if not st.startswith("(") else last_text
            continue
        yi = next((k for k in range(len(c) - 2, -1, -1) if YEAR_CELL.match(c[k])), None)
        if yi is None:
            continue
        pre, post = c[:yi], c[yi + 1:-1]
        wine = None
        if before == "PW":
            if len(pre) >= 2:
                producer, wine = pre[0], " ".join(pre[1:])
            elif pre and prod_x is not None and segs[0][0] < prod_x:
                producer, wine = pre[0], ""
            elif pre:
                wine = pre[0]
        else:
            wine = " ".join(pre) or last_text
        last_text = None
        for role, val in zip(after, post):
            if role == "P":
                producer = val
        grapes = next((v for r_, v in zip(after, post) if r_ == "G"), None)
        region = next((v for r_, v in zip(after, post) if r_ == "R"), None)
        if not wine or _sec_skip(section):
            continue
        y = c[yi]
        rows.append(_mk(venue_id, section, wine, producer, st, _price(c[-1]), year=y if y[0].isdigit() else "-",
                        grapes=grapes, region=region, fmt=_fmt(wine, section)))
    return rows


def n26n_gaudenzio_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Gaudenzio: 'Producer  Wine  2021  grapes  place  58' (blank producer = same as above). Beers and
    soft drinks skipped (Paolo)."""
    return _year_cols(venue_id, _pdf_flat(raw), "PW", "G.", re.compile(r"^(?:Bianchi|Rossi|Rosati|Bollicine|Orange|"
                      r"Macerati|Dolci|Champagne|Spumanti|Birre?|Analcolic\w*|Bevande|[A-Z][\w’' ]+ (?:Amour|Loira|Italia))\b.{0,30}$"),
                      prod_x=14)


def n26n_tregalline_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Tre Galline: '[A|L|B]  Wine  2020  Producer  Region  42,00' (+ grapes line); legend letters dropped."""
    return _year_cols(venue_id, _pdf_flat(raw), "W", "PR", re.compile(r"^(?:[A-Z][a-zà-ú’' ]+|[a-z]{1,3} [A-Z][\w’' ]+)$"),
                      start_rx=re.compile(r"^Spumanti$"), lead_rx=re.compile(r"^\s*[ALB]\s+(?=[A-Z0-9“\"])"))


def n26n_carloecamillo_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Carlo e Camillo: 'Wine 2024 “Label” – Producer   23.00 €' after 'Vini in bottiglia' (glass list skipped)."""
    return _line_engine(venue_id, _pdf_flat(raw), "last_dash", start_rx=re.compile(r"Vini in bottiglia"),
                        section_rx=re.compile(r"^[A-ZÀ-Ý’' \-–]{4,}$"))


def n26n_guviol_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Ristrot Guviol: 'Wine  2023  Producer  36,00' (+ grapes in brackets; long names wrap onto the line
    above). Glass and Coravin pages skipped; spirits skipped (Paolo)."""
    return _year_cols(venue_id, _pdf_flat(raw), "W", "P", re.compile(r"^(?:VINI|CHAMPAGNE|BOLLICINE|SPUMANTI|DISTILLATI|"
                      r"GRAPP|MAGNUM|MEZZE|ULTIME|DOLCI|PASSITI)[A-ZÀ-Ý’' ,\-–]*$"),
                      start_rx=re.compile(r"^VINI SPUMANTI PIEMONTE$"))


def n26n_almondo_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Almondo Trattoria: 'Wine  2024  29' then 'Producer, Place (Prov), …, grapes'. Kombucha, beers and
    spirits skipped (Paolo)."""
    lines = [l.strip() for l in _pdf_flat(raw) if l.strip()]
    rows, section, prev = [], "?", None
    for k, l in enumerate(lines):
        m = re.match(rf"^(?P<w>.*?)\s{{2,}}(?:(?P<y>{YEAR}|NV|SA|S\.A\.)\s+)?(?P<p>\d{{1,4}})$", l)
        if not m:
            if re.fullmatch(r"[A-ZÀ-Ý’' &]{4,}", l):
                section = l
            prev = l
            continue
        wine = m.group("w").strip()
        if prev and not re.search(r",", prev) and re.match(r"^Metodo|^Timorasso|^\(", wine) and len(prev) < 40:
            wine = f"{prev} {wine}"                                     # 'Alta Langa' / 'Metodo Classico Docg 48 Mesi'
        nxt = lines[k + 1] if k + 1 < len(lines) else ""
        producer = nxt.split(",")[0].strip() if "," in nxt else None
        prev = None
        if _sec_skip(section) or _skip(wine) or re.search(r"(?i)kombucha|birr|ale\b|lager", wine + " " + nxt):
            continue
        rows.append(_mk(venue_id, section, wine, producer, f"{l} | {nxt}", _price(m.group("p")),
                        year=m.group("y") if m.group("y") and m.group("y")[0].isdigit() else (_years(wine) or ["-"])[-1],
                        fmt=_fmt(wine)))
    return rows


def n26n_guarini_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Guarini: drinks, beers and the glass list first (skipped: start at the second 'BOLLICINE'), then
    'Producer Wine "Label"  2020  [denomination]  40' + grapes line; the denomination headings ('Alta Langa
    DOCG') are kept as the start of the wine name. Producer split by ProducerSplitter (guessed); duplicated
    labels across sections are removed (Paolo)."""
    lines = _pdf_flat(raw)
    start = [i for i, l in enumerate(lines) if l.strip() == "BOLLICINE"][-1]
    items, section, denom = [], "Bollicine", None
    for l in lines[start:]:
        st = l.strip()
        if not st:
            continue
        if re.match(r"(?i)distillat|grapp|whisk|scotch|rum\b|cognac|armagnac|amar[io]\b|liquor|digestiv", st):
            break
        m = re.match(rf"^(?P<body>.+?)(?:\s{{2,}}(?P<y>{YEAR}|S\.?A\.?))?(?:\s+(?P<d>[^\d]{{2,40}}?))?\s{{2,}}(?P<p>\d{{1,4}})$", st)
        if m and l.startswith(" "):
            items.append((section, denom, m.group("body").strip(), m.group("y"), _price(m.group("p")), st))
            continue
        if re.fullmatch(r"[A-ZÀ-Ý’' ]{4,}", st):
            section, denom = st.title(), None
        elif not l.startswith(" ") and not re.search(r"\d", st):
            denom = st
    sp = ProducerSplitter([b for _, _, b, _, _, _ in items])
    rows = []
    for section, denom, body, y, price, st in items:
        if _sec_skip(section):
            continue
        q = re.match(r"^(?P<pre>[^\"“]*)[\"“][^\"”]+[\"”]\s*(?P<post>.*)$", body)
        if q and q.group("post") and (GRAPE_RX.search(q.group("pre")) or re.search(r"(?i)barolo|barbaresco|nebbiolo|"
                                                                                   r"langhe|roero|grignolino|ruch", q.group("pre"))):
            wine, producer, guessed = _tidy(body[:len(body) - len(q.group("post"))]), q.group("post"), False
        elif not re.search(r"[\"“]", body) and len(body.split()) <= 4 and denom and not GRAPE_RX.search(body):
            wine, producer, guessed = denom, body, True
        else:
            wine, producer, guessed = sp.split(body)
            if denom and producer and len(wine.split()) <= 3 and not re.search(r"(?i)\b(?:doc|docg|igt|aoc)\b", wine):
                wine = f"{denom} {wine}"
        rows.append(_mk(venue_id, section, wine, producer, f"{denom} | {st}", price, year=y if y and y[0].isdigit() else "-",
                        fmt=_fmt(body), guessed=guessed, region=denom))
    return _dedupe(rows)


# ==========================================================================
# Menumal with producer headers (Ristorante Consorzio): rendered by the
# existing tools/render_menumal.js ({"categories": {name: [lines]}}); lines
# 'Producer - Region' head their wines 'Name' / '120' / 'grapes, 2019'.
# ==========================================================================
MENUMAL_WINE = re.compile(r"(?i)bollicin|bianch|rosat|ross[io]|dolci|inossidabil|orange|macerat|champagne|spumant")


def n26n_menumal_producer(venue_id: str, raw: bytes) -> list[WineRow]:
    cats = json.loads(raw).get("categories", {})
    rows = []
    for cat, lines in cats.items():
        if "categoria menu:" in cat or "\n" in cat or not MENUMAL_WINE.search(cat) or _sec_skip(cat):
            continue
        lines = [l for l in lines if l.strip() and l != "📍"]
        producer, region = None, None
        k = 0
        while k < len(lines):
            l = lines[k]
            nxt = lines[k + 1] if k + 1 < len(lines) else ""
            if re.fullmatch(r"\d{1,4}(?:[.,]\d{1,2})?", nxt):
                det = lines[k + 2] if k + 2 < len(lines) else ""
                has_det = det and not re.fullmatch(r"\d{1,4}", det) and not (k + 3 < len(lines) and re.fullmatch(r"\d{1,4}", lines[k + 3])) \
                    and not re.search(r" - ", det)
                y = re.search(rf"(?<!\d){YEAR}(?!\d)", (det if has_det else "") + " " + l)
                rows.append(_mk(venue_id, cat, l, producer, f"{producer} | {l} | {nxt} | {det if has_det else ''}",
                                _price(nxt), year=y.group(0) if y else "-",
                                grapes=_tidy(YEAR_RX.sub("", det)) if has_det else None, region=region,
                                fmt=_fmt(l, det if has_det else "")))
                k += 3 if has_det else 2
                continue
            if re.search(r"\s[-–]\s|-(?=[A-Z][a-z]+$)", l) and not re.search(r"\d", l):
                producer, region = [x.strip() for x in re.split(r"\s[-–]\s|-(?=[A-Z][a-z]+$)", l)[-2:]]
                producer = re.split(r"\s[-–]\s", l)[0].strip() if re.search(r"\s[-–]\s", l) else producer
            elif len(l) < 40 and not re.search(r"\d", l):
                producer, region = l, None
            k += 1
    return rows


def n26n_rabezzana_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """Osteria Rabezzana: 'Wine' / 'Producer' / '28,00 €' under type and region headings; stops at
    'FINE PASTO' (sweet wines, grappe, amari, whisky: skipped, Paolo)."""
    lines = _html_lines(raw)
    start = [i for i, l in enumerate(lines) if l == "BOLLICINE"][-1]
    rows, section = [], "Bollicine"
    for i in range(start, len(lines)):
        l = lines[i]
        if l == "FINE PASTO":
            break
        if l in ("BOLLICINE", "BIANCHI", "ROSATI", "ROSSI"):
            section = l.title()
        m = re.fullmatch(r"([\d.,]+)\s*€", l)
        if m and i >= 2 and not re.search(r"€", lines[i - 2] + lines[i - 1]):
            rows.append(_mk(venue_id, section, lines[i - 2], lines[i - 1], f"{lines[i - 2]} | {lines[i - 1]} | {l}",
                            _price(m.group(1)), fmt=_fmt(lines[i - 2])))
    return rows


def n26n_piazza_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """Piazza dei Mestieri: 'Wine Producer [2019]' / '35 euro' under region headings; producer split by
    ProducerSplitter (guessed). Beers and the entries without a producer skipped (Paolo)."""
    lines = _html_lines(raw)
    items = _name_price_items(lines, re.compile(r"(?P<price>\d+(?:[.,]\d+)?)\s*euro", re.I),
                              start_rx=re.compile(r"^\{ Bollicine \}$"), heading_rx=re.compile(r"\{[^}]*\}|[A-ZÀ-Ý][^\d]{2,30}"))
    items = [it for it in items if not re.search(r"(?i)birr|beer|\bipa\b|lager|weiss", it["name"][-1] + it["section"])]
    return [r for r in _rows_from_items(venue_id, items, "head") if r.producer]


# ==========================================================================
# 'Wine … € 55' followed by 'Producer, Place' (Casa Crippa), and the same
# with the place on the next line only (generic `_wine_then_producer`).
# ==========================================================================
def _wine_then_producer(venue_id: str, lines: list[str], section_rx: re.Pattern, skip_rx: re.Pattern | None = None,
                        sep: str = ",") -> list[WineRow]:
    lines = [l.strip() for l in lines if l.strip()]
    rows, section = [], "?"
    for k, l in enumerate(lines):
        m = re.match(r"^(?P<w>.+?)\s*€\s*(?P<p>\d{1,4}(?:[.,]\d{2})?)$", l)
        if not m:
            if section_rx.search(l):
                section = l
            continue
        nxt = lines[k + 1] if k + 1 < len(lines) else ""
        producer = re.split(sep, nxt)[0].strip() if nxt and not re.search(r"€\s*\d", nxt) else None
        wine = m.group("w").strip()
        if _sec_skip(section) or (skip_rx and skip_rx.search(section + " " + wine)):
            continue
        y = _years(wine)
        rows.append(_mk(venue_id, section, wine, producer, f"{l} | {nxt}", _price(m.group("p")), year=y[-1] if y else "-",
                        fmt=_fmt(wine, section)))
    return rows


def n26n_casacrippa_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    return _wine_then_producer(venue_id, _pdf_flat(raw), re.compile(r"^(?:[A-ZÀ-Ý’' ]{4,}|Bollicine.*|Vini .*)$"))


# ==========================================================================
# Ristorante Verum (Cortese Hotel): 'S. 9   Wine [2013]   Producer   € 51,00'
# (+ grapes line). Spirits skipped (Paolo).
# ==========================================================================
def n26n_verum_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, section = [], "?"
    for l in _pdf_flat(raw):
        st = l.strip()
        c = _cols(st)
        if len(c) == 1 and _upper(c[0]) and len(c[0]) < 50:
            section = c[0]
            continue
        if len(c) < 3 or not re.match(r"^[A-Z]{1,2}\.\s?\d+$", c[0]) or not re.match(r"€\s*[\d.,]+$", c[-1]):
            continue
        body = c[1:-1]
        producer = body[-1] if len(body) >= 2 else None
        wine = " ".join(body[:-1]) if len(body) >= 2 else body[0]
        if _sec_skip(section):
            continue
        y = _years(wine)
        rows.append(_mk(venue_id, section, wine, producer, st, _price(c[-1]), year=y[-1] if y else "-", fmt=_fmt(wine, section)))
    return rows


# ==========================================================================
# Cacciatori (Cartosio): four PDFs linked from the wine page (fetcher
# n26n_cacciatori: links to wp-content/uploads PDFs); 'Wine 2016   105,00
# 85,00' (table / take-away) + 'Producer — grapes'.
# ==========================================================================
def n26n_cacciatori_fetch(list_url: str) -> bytes:
    return linked_pdfs_fetch(list_url, r"\.pdf$")


def n26n_cacciatori_pdfs(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    for pdf in _pdf_blobs(raw):
        lines = [l.strip() for l in _pdf_flat(pdf) if l.strip()]
        section, wine, producer, grapes = "?", None, None, None
        for k, l in enumerate(lines):
            m = re.match(r"^(?P<w>.+?)\s{2,}(?P<a>\d{1,4},\d{2})\s+(?P<b>\d{1,4},\d{2})$", l)
            if not m:
                if re.search(r"[—–]", l) and wine is not None and k and not re.search(r"\d,\d{2}", l):
                    producer, _, grapes = [x.strip() for x in re.split(r"\s*([—–])\s*", l, maxsplit=1)]
                elif _upper(l) and len(l) < 60 and "Tavolo" not in l:
                    section = l
                elif "Tavolo" not in l and not l.startswith("•"):
                    wine, producer, grapes = l, None, None       # atlas: 'Barbaresco, Asili' / 'Producer — grapes' / '• 2021 …'
                continue
            body = m.group("w").strip()
            if body.startswith("•") or re.fullmatch(rf"(?:Riserva\s+)?{YEAR}(?:\s+Magnum)?", body):
                if not wine:
                    continue
                w = wine + (" Riserva" if "Riserva" in body else "")
                y = _years(body)
            else:
                nxt = lines[k + 1] if k + 1 < len(lines) else ""
                w = body
                producer = re.split(r"\s*[—–]\s*", nxt)[0].strip() if re.search(r"[—–]", nxt) else None
                grapes = re.split(r"\s*[—–]\s*", nxt, maxsplit=1)[1].strip() if producer else None
                y = _years(body)
                wine = None
            if _sec_skip(section):
                continue
            rows.append(_mk(venue_id, section, w, producer, f"{l} | {producer}", _price(m.group("a")),
                            year=y[-1] if y else "-", grapes=grapes, takeaway=_price(m.group("b")), fmt=_fmt(body, w, section)))
    return rows


# ==========================================================================
# Ristorante Francesco (Stresa): blocks 'WINE' / 'PRODUCER [– PLACE]' /
# '2021   52' (year and price sometimes at the end of a text line). The
# glass list, the Vis-à-Vis flights and the glass dessert list come first and
# are skipped (start at 'BOLLICINE – SPARKLING'). Split vintages
# ('202 0') are rejoined.
# ==========================================================================
FR_ITEM = re.compile(rf"^(?P<t>.*?)\s*(?P<y>{YEAR}|20\d \d|S\.?A\.?)\s+(?P<p>\d{{1,4}})$")


def n26n_francesco_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [l.strip() for l in _pdf_flat(raw) if l.strip()]
    start = next(i for i, l in enumerate(lines) if l.startswith("BOLLICINE – SPARKLING"))
    rows, section, buf = [], "Bollicine", []
    for l in lines[start + 1:]:
        if re.fullmatch(r"\d{1,3}|€", l):
            continue
        m = FR_ITEM.match(l)
        if not m:
            if " – " in l and re.fullmatch(r"[A-ZÀ-Ý’' ]+ – [A-Z][A-Za-z’' ]+", l) and not buf:
                section = l                                         # 'ROSSI – RED WINES'
                continue
            buf.append(re.sub(r"\s*€$", "", l))
            continue
        texts = buf + ([m.group("t")] if m.group("t") else [])
        buf = []
        if len(texts) < 2:
            continue
        wine, prod = texts[-2], texts[-1]
        if len(texts) >= 3 and not re.fullmatch(r"[A-ZÀ-Ý’' ]{3,25}", texts[-3]):
            wine = f"{texts[-3]} {wine}"
        producer = re.split(r"\s[–-]\s", prod)[0]
        y = m.group("y").replace(" ", "")
        rows.append(_mk(venue_id, section, _titled(wine), _titled(producer), " | ".join(texts + [l]), _price(m.group("p")),
                        year=y if y[0].isdigit() else "-", fmt=_fmt(wine)))
    return rows


def n26n_borromeo_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Il Borromeo (Grand Hotel des Iles Borromées): 'Wine 2021 - Producer   60' under region headings."""
    return _line_engine(venue_id, _pdf_flat(raw), "last_dash", section_rx=re.compile(r"^[A-ZÀ-Ý’' ]{4,}$"))


def n26n_acaja_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Acaja (Pinerolo): columns 'PRODUCER  [MAGNUM]  WINE  €. 140,00' + grapes line (OCR-like text)."""
    rows, section = [], "?"
    for l in _pdf_flat(raw):
        c = _cols(l)
        if len(c) == 1 and _upper(c[0]) and len(c[0]) < 60 and not re.search(r"%", c[0]):
            section = c[0]
            continue
        if len(c) < 3 or not re.match(r"€\.?\s*[\d.,]+$", c[-1]):
            continue
        body = [x for x in c[:-1] if not re.fullmatch(r"(?i)magnum|jeroboam|mezza", x)]
        fmt = 1500 if any(re.fullmatch(r"(?i)magnum", x) for x in c) else None
        if len(body) < 2 or _sec_skip(section):
            continue
        producer, wine = body[0], " ".join(body[1:])
        y = _years(wine)
        wine = re.sub(rf"^{YEAR}\s+", "", wine)
        rows.append(_mk(venue_id, section, _titled(wine), _titled(producer), l.strip(), _price(c[-1].lstrip("€. ")),
                        year=y[-1] if y else "-", fmt=fmt or _fmt(wine, section)))
    return rows


def n26n_5sensi_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """I 5 Sensi (Cuneo): 'Wine Producer …… 25' wrapped over 1-3 lines (the producer usually ends the
    text); split with region_piemonte.SuffixSplitter (guessed). Glass, spirits and sake skipped (Paolo)."""
    items, section, cur = [], "?", None
    for l in _pdf_flat(raw):
        st = l.strip()
        if not st or re.fullmatch(r"\d{1,3}", st):
            continue
        m = re.match(r"^(?P<w>.+?)\s*\.{3,}\s*(?P<p>\d{1,4}(?:[.,]\d{2})?)\s*$", st)
        if m:
            cur = {"section": section, "text": [m.group("w")], "price": _price(m.group("p")), "raw": st}
            items.append(cur)
            continue
        if re.search(r"\bp\.\s*\d+$", st):
            continue                                                  # index
        if len(st) < 35 and len(l) - len(l.lstrip()) >= 6 and not re.search(r"\d", st) and len(st.split()) <= 4:
            section, cur = st, None                                   # centred heading ('prosecco', 'Piemonte')
            continue
        if cur is not None and len(cur["text"]) < 3:
            cur["text"].append(st)
    names = [clean_space(" ".join(it["text"])) for it in items]
    sp = SuffixSplitter(names)
    rows = []
    for it, name in zip(items, names):
        if _sec_skip(it["section"]) or _skip(name):
            continue
        wine, producer = sp.split(name)
        y = _years(name)
        rows.append(_mk(venue_id, it["section"], wine, producer, it["raw"] + " | " + name, it["price"],
                        year=y[-1] if y else "-", fmt=_fmt(name, it["section"]), guessed=True))
    return rows


# ==========================================================================
# Giardinetto (Pettenasco): 'Wine   2021 Producer   38' with extra vintages /
# magnums on their own line ('2019   Mg 75'). Beers skipped; impossible
# vintages (Paolo: a '2033') are dropped.
# ==========================================================================
def n26n_giardinetto_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, section, last = [], "?", None
    for l in _pdf_flat(raw):
        st = l.strip()
        if not st:
            continue
        segs = [t for _, t in _segments(l)]
        pm = re.fullmatch(r"(Mg\s+)?(\d{1,4}(?:[.,]\d{1,2})?)", segs[-1]) if segs else None
        if not pm or len(segs) < 2:
            if _upper(st) and len(st) < 60 and not re.search(r"\d", st):
                section = st
            continue
        body = segs[:-1]
        yi = next((k for k, t in enumerate(body) if re.match(rf"^(?:{YEAR}|n\.?\s?m\.?|s\.?\s?a\.?)(?:\s|$)", t, re.I)), None)
        if yi is not None:
            ym = re.match(rf"^({YEAR}|n\.?\s?m\.?|s\.?\s?a\.?)\s*(.*)$", body[yi], re.I)
            year, rest = ym.group(1), ym.group(2)
            wine_parts, prod_parts = body[:yi], ([rest] if rest else []) + body[yi + 1:]
        else:
            year, wine_parts, prod_parts = None, body[:-1], body[-1:]
        if wine_parts:
            wine = " ".join(wine_parts)
            producer = " ".join(prod_parts) or None
        elif last:
            wine, producer = last[0], " ".join(prod_parts) or last[1]
        else:
            continue
        last = (wine, producer)
        if _sec_skip(section) or re.search(r"(?i)\bdraft\b|\bbirr", st):
            continue
        y = year if year and year[0].isdigit() and int(year) <= 2026 else "-"
        rows.append(_mk(venue_id, section, wine, producer, st, _price(pm.group(2)), year=y,
                        fmt=1500 if pm.group(1) else _fmt(wine, section)))
    return rows


# ==========================================================================
# Osteria Mercato (Stresa): 'Wine 2020   Producer   Region   80' + grapes
# line (a long producer wraps onto the grapes line). Beers skipped (Paolo).
# ==========================================================================
def n26n_mercato_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _pdf_flat(raw)
    rows, section = [], "?"
    for k, l in enumerate(lines):
        segs = _segments(l)
        if len(segs) == 1 and _upper(segs[0][1]) and len(segs[0][1]) < 40:
            section = segs[0][1]
            continue
        if len(segs) < 3 or not re.fullmatch(r"\d{1,4}(?:[.,]\d{2})?", segs[-1][1]):
            continue
        wine = segs[0][1]
        producer = segs[1][1] if len(segs) >= 4 else None
        region = segs[-2][1] if len(segs) >= 4 else segs[1][1]
        if producer and k + 1 < len(lines):
            nx = _segments(lines[k + 1])
            if len(nx) == 2 and abs(nx[1][0] - segs[1][0]) <= 3:
                producer += " " + nx[1][1]                              # 'Rocche dei' / 'Manzoni'
        if _sec_skip(section) or re.search(r"(?i)birr|beer|lager|\bipa\b", wine):
            continue
        y = _years(wine)
        rows.append(_mk(venue_id, section, wine, producer, l.strip(), _price(segs[-1][1]), year=y[-1] if y else "-",
                        region=region, fmt=_fmt(wine, section)))
    return rows


def n26n_puntidivista_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Punti di Vista (Omegna): centred 'Wine DOC, Producer (Region) 25' + a description line. Drinks,
    cocktails, beers and the glass list (prices under 15 €) skipped; the producer is the text after the last
    comma, or after the DOC/IGT mark. Repeated labels across sections removed (Paolo)."""
    rows = []
    for l in _pdf_flat(raw):
        st = l.strip()
        m = re.match(r"^(?P<b>.+?)\s+(?P<p>\d{2,3})$", st)
        if not m or int(m.group("p")) < 15 or _skip(st):
            continue
        body = _tidy(re.sub(r"\s*\([^)]*\)\s*$", "", m.group("b")))
        region = (re.findall(r"\(([^)]*)\)\s*$", m.group("b")) or [None])[0]
        if "," in body:
            wine, producer = [_tidy(x) for x in body.rsplit(",", 1)]
        else:
            d = list(re.finditer(r"\b(?:DOCG?|IGT|IGP|DOP|VSQ)\b", body))
            if not d or not body[d[-1].end():].strip():
                continue
            wine, producer = body[:d[-1].end()], _tidy(body[d[-1].end():])
        rows.append(_mk(venue_id, "Vini", wine, producer, st, _price(m.group("p")), region=region,
                        fmt=1500 if re.search(r"(?i)magnum", st) else None))
    return _dedupe(rows)


# ==========================================================================
# Marcelin (Montà): 'Producer' / 'Place (CN)' blocks; items 'Appellation
# Label   2021   37,00' where the appellation cell is centred over the rows
# of its vintages (so it is taken from the nearest appellation line). The
# opening drinks, glass and Coravin pages are skipped.
# ==========================================================================
MARC_ITEM = re.compile(rf"^(?P<pre>.*?)\s+(?P<y>{YEAR}|S\.?A\.?|N\.?V\.?|M\.?A\.?)\s+(?P<p>\d{{1,4}},\d{{2}})$")


def n26n_marcelin_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _pdf_flat(raw)
    v = next(i for i, l in enumerate(lines) if l.strip() == "Vignaioli di Montà")
    start = next(i for i, l in enumerate(lines) if i > v and l.strip() == "Vini Bianchi Italiani")
    lines = lines[start:]
    rows, section = [], "Vini Bianchi Italiani"
    producer, block = None, []

    def flush():
        apps = [(k, t) for k, (kind, t, _) in enumerate(block) if kind == "app"]
        for k, (kind, label, m) in enumerate(block):
            if kind != "item":
                continue
            app = min(apps, key=lambda a: abs(a[0] - k))[1] if apps else ""
            wine = clean_space(f"{app} {label}") if label and label != app else app or label
            y = m.group("y")
            rows.append(_mk(venue_id, section, wine, producer, f"{producer} | {app} | {m.group(0)}", _price(m.group("p")),
                            year=y if y[0].isdigit() else "-", fmt=_fmt(wine, section)))

    for k, l in enumerate(lines):
        st = l.strip()
        if not st or re.fullmatch(r"\d{1,3}", st):
            continue
        nxt_l = lines[k + 1] if k + 1 < len(lines) else ""
        indent = len(l) - len(l.lstrip())
        if indent > 15 and re.fullmatch(r"(?i)(?:vini|spumanti|champagne|grandi|metodo|mezze|magnum)\b.{0,40}", st):
            flush()
            section, block, producer = st, [], None
            continue
        if not l.startswith(" ") and nxt_l.strip() and not nxt_l.startswith(" ") and not MARC_ITEM.match(nxt_l.strip()):
            flush()
            producer, block = st, []
            continue
        if not l.startswith(" ") and not MARC_ITEM.match(st):
            continue                                                  # place line under the producer
        m = MARC_ITEM.match(st)
        if m:
            segs = _segments(l[:len(l) - len(m.group(0)) + len(m.group("pre"))] if m.group("pre") else "")
            app = next((t for x, t in segs if x < 25), None)
            label = " ".join(t for x, t in segs if x >= 25)
            if app:
                block.append(("app", app, None))
            block.append(("item", label, m))
            continue
        if l.startswith(" ") and indent < 25 and len(st) < 60:
            block.append(("app", st, None))
        elif len(l) - len(l.lstrip()) >= 25 and re.fullmatch(r"[A-Z][\w’' ]+", st) and len(st) < 40:
            pass                                                          # region heading
    flush()
    return [r for r in rows if r.producer and not _sec_skip(r.section)]


def n26n_ventuno_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Ventuno.1 (Alba): 'Wine   [2019]   Producer   150' + 'grapes   Place' line, by country/region."""
    rows, section = [], "?"
    for l in _pdf_flat(raw):
        segs = [t for _, t in _segments(l)]
        if len(segs) == 1 and len(segs[0]) < 40 and not re.search(r"\d|%", segs[0]):
            section = segs[0]
            continue
        if len(segs) < 3 or not re.fullmatch(r"\d{1,4}(?:[.,]\d{2})?", segs[-1]) or re.search(r"%", segs[0]):
            continue
        producer = segs[-2]
        if YEAR_CELL.match(segs[-3]):
            year, wine = segs[-3], " ".join(segs[:-3])
        else:
            year, wine = "-", " ".join(segs[:-2])
        if not wine or _sec_skip(section):
            continue
        rows.append(_mk(venue_id, section, wine, producer, l.strip(), _price(segs[-1]),
                        year=year if year[:1].isdigit() else "-", fmt=_fmt(wine, section)))
    return rows


def n26n_marsupino_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Marsupino 1901 (Briaglia): 'Producer, “Wine”, Place   [Magnum]   2018   89' + grapes line, from
    'Spumanti' on. Glass, Coravin, tasting courses and spirits are skipped (Paolo)."""
    rows, section = [], "?"
    lines = _pdf_flat(raw)
    start = next(i for i, l in enumerate(lines) if "SPUMANTI , METODO CLASSICO" in l or l.strip() == "Metodo classico-Alta Langa DOCG-Metodo charmat")
    for l in lines[start:]:
        st = l.strip()
        m = re.match(rf"^(?P<p>[^,“]+),\s*[“\"](?P<w>[^”\"]+)[”\"]\s*,?\s*(?P<pl>.*?)\s{{2,}}(?:(?P<f>Magnum|Jeroboam|Mezza|0,375)\s+)?"
                     rf"(?P<y>(?:{YEAR})(?:-{YEAR})?|N\.?m\.?|S\.?a\.?)?\s*(?P<pr>\d{{1,4}})$", st, re.I)
        if not m:
            if st and len(st) < 60 and not re.search(r"\d", st) and l.startswith(" " * 10):
                section = st
            continue
        if _sec_skip(section):
            continue
        y = m.group("y") or "-"
        rows.append(_mk(venue_id, section, m.group("w"), m.group("p"), st, _price(m.group("pr")),
                        year=y[:4] if y[:1].isdigit() else "-", fmt=_fmt(m.group("f") or "", m.group("w"))))
    return rows


def n26n_enoclub_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Enoclub (Alba): 'Producer. Wine 2021   40' + grapes line (vintages of one label grouped, formats at
    the end)."""
    rows = _line_engine(venue_id, _pdf_flat(raw), "none", section_rx=re.compile(r"^[A-ZÀ-Ý’' ]{4,}$"))
    out = []
    for r in rows:
        m = re.match(r"^(.{2,60}?)\.\s+(.+)$", r.wine)
        if not m:
            continue
        r.producer, r.wine = _tidy(m.group(1)), _tidy(m.group(2))
        r.flags = [f for f in r.flags if f != "producer_missing"]
        out.append(r)
    return out


def n26n_ape_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Ape Vino e Cucina (Alba): 'Wine   2018   Producer   55,00' + grapes / place line."""
    return _year_cols(venue_id, _pdf_flat(raw), "W", "P", re.compile(r"^[A-ZÀ-Ý’' &]{4,}$"))


def n26n_vecchioborgo_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Osteria Vecchio Borgo (Cuneo): table 'Vino  Produttore  [Regione]  [Formato]  [Anno]  €'. Glass
    proposals skipped (Paolo)."""
    rows, section = [], "?"
    for l in _pdf_flat(raw):
        segs = [t for _, t in _segments(l)]
        if not segs:
            continue
        if len(segs) == 1 and len(segs[0]) < 50 and not re.search(r"\d", segs[0]):
            section = segs[0]
            continue
        if len(segs) < 3 or segs[0] == "Vino" or not re.fullmatch(r"\d{1,4},\d{2}", segs[-1]):
            continue
        y = next((t for t in segs[2:-1] if re.fullmatch(YEAR, t)), None)
        fm = next((t for t in segs[1:-1] if re.search(r"(?i)\d[.,]?\d*\s*LT", t)), "")
        producer = re.sub(r"\s*\d[.,]\d\s*LT", "", segs[1], flags=re.I)
        yp = re.search(rf"\s({YEAR})$", producer)
        if yp:
            y, producer = y or yp.group(1), producer[:yp.start()]
        if _sec_skip(section):
            continue
        rows.append(_mk(venue_id, section, segs[0], producer, l.strip(), _price(segs[-1]), year=y or "-",
                        fmt=_fmt(fm.replace(" LT", " l").replace(".", ",") or segs[0], section) or
                        (int(float(re.search(r"\d[.,]?\d*", fm).group(0).replace(",", ".")) * 1000) if fm else None)))
    return rows


def n26n_politano_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Da Politano (Boves): 'PRODUCER   Wine   [1,5 l] 2013   60 €' then 'Place  grapes  [2015  65 €]'
    (more vintages of the same wine) and a tasting note. Sweet wines by the glass, spirits and
    non-alcoholic ferments skipped (Paolo)."""
    rows, section, producer, wine = [], "?", None, None
    for l in _pdf_flat(raw):
        segs = [t for _, t in _segments(l)]
        if not segs:
            continue
        m = re.search(rf"(?:(?P<f>\d[.,]\d+\s*l)\s+)?(?P<y>{YEAR}|S\.?A\.?)?\s*(?P<p>\d{{1,4}})\s*€$", l.strip())
        if not m:
            if len(segs) == 1 and len(segs[0]) < 40 and not re.search(r"\d|;", segs[0]) and not _upper(segs[0]):
                section = segs[0]
            continue
        head = [t for t in segs if not re.search(r"\d\s*€$|^\d[.,]\d+\s*l|^" + YEAR, t)]
        if head and _upper(head[0]) and re.search(r"[A-Z]{3}", head[0]):
            producer = _titled(head[0])
            wine = head[1] if len(head) > 1 else None
        if not producer or not wine or _sec_skip(section) or re.search(r"\bbic\.", l):
            continue
        y = m.group("y")
        rows.append(_mk(venue_id, section, wine, producer, l.strip(), _price(m.group("p")), year=y if y and y[0].isdigit() else "-",
                        fmt=1500 if m.group("f") and m.group("f").startswith("1") else (375 if m.group("f") else None)))
    return rows


def n26n_4ciance_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """4 Ciance (Cuneo): glass page first (skipped), then 'Wine  Producer  2022  € 33,00' (long names wrap).
    Spirits, amari, beers and soft drinks skipped (Paolo)."""
    lines = _pdf_flat(raw)
    start = next(i for i, l in enumerate(lines) if l.strip() == "CREMANT")
    return _wpyp_rows(venue_id, lines[start:], "CREMANT")


CHIOCCIOLA_LINE = re.compile(rf"^(?P<b>.+?)\s+(?P<d>DOCG?|IGT|IGP|DOP|AOC|AOP|VdF|Vin de France|VSQ|DOC\.)?\s*"
                             rf"(?P<y>(?:{YEAR}|s\.a\.)(?:/(?:{YEAR}))*)?\s{{2,}}€\s*(?P<p>\d{{1,4}}(?:[.,]\d{{2}})?)$", re.I)


def n26n_chiocciola_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Osteria della Chiocciola (Cuneo): 'Appellation ’Label’ Producer DOCG 2023   € 29' (vintage list
    '2022/2023/2024' on a wrapped line). Without a label the producer is split off by SuffixSplitter."""
    items, section, buf = [], "?", None
    for l in _pdf_flat(raw):
        st = l.strip()
        if not st:
            continue
        m = CHIOCCIOLA_LINE.match(st)
        if not m:
            if _upper(st) and len(st) < 60:
                section, buf = st, None
            elif not re.search(r"€", st):
                buf = st
            continue
        body = m.group("b")
        if buf and re.fullmatch(rf"(?:{YEAR}/?)+|Magnum", body.strip()):
            body = buf + " " + body
        elif buf and not re.search(r"\b(?:DOCG?|IGT)\b", body) and re.search(r"\b(?:DOCG?|IGT|DOP)\b", buf):
            body = buf + " " + body
        buf = None
        d = re.search(r"\s(?:DOCG?|IGT|IGP|DOP|AOC|VdF|VSQ)\b.*$", body)
        tail = body[d.start():] if d else ""
        core = body[:d.start()] if d else body
        years = _years(tail + " " + (m.group("y") or ""))
        items.append((section, core.strip(), years[0] if years else "-", _price(m.group("p")), st, _fmt(body)))
    sp = SuffixSplitter([c for _, c, _, _, _, _ in items])
    rows = []
    for section, core, y, price, st, fmt in items:
        q = re.match(r"^(?P<a>.*?[’'‘\"“][^’'”\"]+[’'”\"])\s+(?P<p>.+)$", core)
        if q:
            wine, producer, guessed = q.group("a"), q.group("p"), False
        else:
            wine, producer = sp.split(core)
            guessed = True
        if _sec_skip(section):
            continue
        rows.append(_mk(venue_id, section, wine, producer, st, price, year=y, fmt=fmt, guessed=guessed))
    return rows


def n26n_damanuela_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """Da Manuela (listavini subdomain): repeated blocks 'Section' / 'Wine' / 'Producer' / [year] /
    '230.00€'. Beers and alcohol-free drinks skipped."""
    lines = _html_lines(raw)
    rows = []
    for k, l in enumerate(lines):
        m = re.fullmatch(r"([\d.,]+)\s*€", l)
        if not m or k < 3:
            continue
        back = lines[k - 4:k]
        if re.fullmatch(rf"{YEAR}|s\.?a\.?|n\.?v\.?", back[-1], re.I):
            section, wine, producer, year = back[0], back[1], back[2], back[3]
        else:
            section, wine, producer, year = back[1], back[2], back[3], "-"
        if not re.match(r"(?i)vini|champagne|cremant|le mezze|mezze|i grandi|birre|senza", section) or _sec_skip(section):
            continue
        rows.append(_mk(venue_id, section, wine, producer, " | ".join(back + [l]), _price(m.group(1).replace(",", "")),
                        year=year if year[:1].isdigit() else "-", fmt=_fmt(section, wine)))
    return rows


def n26n_accademia_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """Accademia (Casale Monferrato): 'Producer – Village – Area' headers, then 'Wine' / '€ 38' / notes.
    The online shop of the same site is not used (Paolo)."""
    lines = _html_lines(raw)
    rows, section, producer = [], "?", None
    for k, l in enumerate(lines):
        if re.fullmatch(r"[A-ZÀ-Ý’' ]{4,}", l):
            section = l
            continue
        if l.count(" – ") >= 1 and len(l) < 90 and not re.search(r"€|\d{3}", l) and k + 2 < len(lines) and \
                re.fullmatch(r"€\s*[\d.,]+", lines[k + 2]):
            producer = l.split(" – ")[0].strip()
            continue
        m = re.fullmatch(r"€\s*([\d.,]+)", l)
        if m and producer and k >= 1 and len(lines[k - 1]) < 90:
            wine = lines[k - 1]
            if _sec_skip(section):
                continue
            y = _years(wine)
            rows.append(_mk(venue_id, section, wine, producer, f"{producer} | {wine} | {l}", _price(m.group(1)),
                            year=y[-1] if y else "-", fmt=_fmt(wine)))
    return rows


def n26n_orco_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """Antica Locanda dell'Orco (Rivarolo C.se): 'Label |' / 'Appellation 2021' / 'Producer' / 'euro 24,00'
    under 'Vini … dal/dalla …' headings."""
    lines = _html_lines(raw)
    start = next(i for i, l in enumerate(lines) if l == "La Carta Vini")
    rows, section, buf = [], "?", []
    for l in lines[start + 1:]:
        m = re.fullmatch(r"(?i)euro\s*([\d.,]+)", l)
        if not m:
            if re.match(r"(?i)^(?:vini|bollicine|champagne|spumanti|mezze|magnum|grandi)\b", l) and len(l) < 70:
                section, buf = l, []
            else:
                buf.append(l)
            continue
        if len(buf) >= 2 and not _sec_skip(section):
            producer = buf[-1]
            wine = clean_space(" ".join(x.strip(" |") for x in buf[:-1]))
            y = _years(wine)
            wine = _tidy(re.sub(rf"\s*\b{YEAR}\b\s*$", "", wine))
            rows.append(_mk(venue_id, section, wine, producer, " | ".join(buf + [l]), _price(m.group(1)),
                            year=y[-1] if y else "-", fmt=_fmt(wine, section)))
        buf = []
    return rows


def n26n_arco_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """Osteria dell'Arco (Alba): 'Wine' / 'docg '20 - Producer - Place' / '35.00€'."""
    lines = _html_lines(raw)
    start = next(i for i, l in enumerate(lines) if l == "Menu")
    rows, section = [], "?"
    for k in range(start + 1, len(lines)):
        l = lines[k]
        m = re.fullmatch(r"([\d.,]+)\s*€", l)
        if not m:
            if k + 2 < len(lines) and not re.search(r"€", lines[k + 1]) and not re.search(r" - ", l) and \
                    re.search(r" - ", lines[k + 2] if k + 2 < len(lines) else "") and not re.search(r" - ", lines[k + 1]):
                section = l
            continue
        meta, wine = lines[k - 1], lines[k - 2]
        parts = [x.strip() for x in meta.split(" - ")]
        if len(parts) < 2:
            continue
        yy = re.search(r"[’']\s?(\d{2})\b", parts[0])
        year = ("19" if yy and int(yy.group(1)) > 40 else "20") + yy.group(1) if yy else (_years(parts[0]) or ["-"])[0]
        if _sec_skip(section):
            continue
        rows.append(_mk(venue_id, section, wine, parts[1], f"{wine} | {meta} | {l}", _price(m.group(1)), year=year,
                        fmt=_fmt(section, wine)))
    return rows


def n26n_argaj_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """L'Argaj (Castiglione Falletto): two pages (reds; sparkling + whites; fetcher n26n_pages) with items
    'Producer' / 'Wine' / 'Bottiglia 750ml' / '2023' / '19.00 €'."""
    rows = []
    for pg in _blob_pages(raw):
        lines = _html_lines(pg["html"])
        for k, l in enumerate(lines):
            m = re.fullmatch(r"([\d.,]+)\s*€", l)
            if not m or k < 4:
                continue
            y, fmtl, wine, producer = lines[k - 1], lines[k - 2], lines[k - 3], lines[k - 4]
            if not re.match(r"(?i)bottiglia|magnum|mezza|jeroboam|\d", fmtl):
                y, fmtl, wine, producer = "-", lines[k - 1], lines[k - 2], lines[k - 3]
                if not re.match(r"(?i)bottiglia|magnum|mezza|jeroboam", fmtl):
                    continue
            ml = re.search(r"(\d{3,4})\s*ml", fmtl)
            rows.append(_mk(venue_id, "Vini", wine, producer, " | ".join(lines[k - 4:k + 1]), _price(m.group(1)),
                            year=y if re.fullmatch(YEAR, y) else "-",
                            fmt=int(ml.group(1)) if ml and ml.group(1) != "750" else _fmt(fmtl)))
    return rows


def n26n_veglio_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """Osteria Veglio (semplicemente.menu): 'PRODUCER' / 'TYPE' / 'Wine (grapes)' / '2021' / '70 €'; the food
    menu on the same page has no producer/year lines and is ignored."""
    lines = _html_lines(raw)
    rows = []
    for k, l in enumerate(lines):
        m = re.fullmatch(r"([\d.,]+)\s*€", l)
        if not m or k < 4:
            continue
        y, wine, typ, producer = lines[k - 1], lines[k - 2], lines[k - 3], lines[k - 4]
        if not re.fullmatch(rf"{YEAR}|NM|SA|S\.A\.|N\.?V\.?|MA", y) or not _upper(producer):
            continue
        if _sec_skip(typ):
            continue
        g = re.search(r"\(([^)]*)\)\s*$", wine)
        w = _tidy(re.sub(r"\s*\([^)]*\)\s*$", "", wine))
        if _upper(typ) and not re.search(r"(?i)champagne|metodo classico|alta langa", typ) and typ.split()[0].lower() not in w.lower():
            w = f"{typ.title()} {w}"
        rows.append(_mk(venue_id, typ.title() if _upper(typ) else "?", w, _titled(producer),
                        " | ".join(lines[k - 4:k + 1]), _price(m.group(1)), year=y if y[0].isdigit() else "-",
                        grapes=g.group(1) if g else None, fmt=_fmt(wine, typ)))
    return rows


def n26n_letorri_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Ristorante Le Torri (Castiglione Falletto): 'Wine  Producer  [1,5 L]  [2016]  € 80,00' (+ grapes);
    the format column is moved into the wine name. Glass and dessert-by-the-glass lists skipped (Paolo)."""
    lines = [re.sub(r"^(\s*\S.*?)(\s{2,}\S.*?)\s{2,}(\d[,.]\d+)\s*L(\s{2,}.*)$", r"\1 (\3 l)\2\4", l) for l in _pdf_flat(raw)]
    sec = re.compile(r"^(?:Metodo|Champagne|Vini|Bianchi|Rossi|Rosati|Grandi|Mezze|Magnum|Dolci|Passiti|Barolo|Barbaresco|"
                     r"Nebbiolo|Barbera|Dolcetto|Langhe|Roero|Piemonte|Veneto|Toscana|Francia|Borgogna|Bordeaux|Calici|Al calice)\b.{0,60}$")
    return _wpyp_rows(venue_id, lines, sec_rx=sec)


def _wypp_rows(venue_id: str, lines: list[str], section_rx: re.Pattern, skip_rx: re.Pattern | None = None) -> list[WineRow]:
    """Columns 'Wine   [2020]   Producer   42' (+ grapes line below)."""
    rows, section = [], "?"
    for l in lines:
        segs = [t for _, t in _segments(re.sub(r"€\s*", "", l))]
        if not segs:
            continue
        if len(segs) == 1 and section_rx.search(segs[0]):
            section = segs[0]
            continue
        if len(segs) < 3 or not re.fullmatch(r"\d{1,4}(?:[.,]\d{2})?", segs[-1]):
            continue
        producer = segs[-2]
        if YEAR_CELL.match(segs[-3]):
            year, wine = segs[-3], " ".join(segs[:-3])
        else:
            year, wine = "-", " ".join(segs[:-2])
        if not wine or _sec_skip(section) or (skip_rx and skip_rx.search(section + " " + wine)):
            continue
        rows.append(_mk(venue_id, section, wine, producer, l.strip(), _price(segs[-1]),
                        year=year if year[:1].isdigit() else "-", fmt=_fmt(wine, section)))
    return rows


def n26n_greppia_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Ristorante Greppia (Verona): 'Wine   2020   Producer   42' + grapes, by type and region."""
    return _wypp_rows(venue_id, _pdf_flat(raw), re.compile(r"^[A-ZÀ-Ý][\w’' \-–,]{2,50}$"))


def n26n_vescovomoro_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Vescovo Moro (Verona): 'PRODUCER WINE … DOC   € 20,00' (upper case) + 'Vitigno:' line; the producer is
    split off by repeated prefixes (ProducerSplitter, guessed). The glass section 'Gli Svitati' is skipped."""
    rows = _line_engine(venue_id, _pdf_flat(raw), "splitter", skip_rx=re.compile(r"(?i)svitat"),
                        section_rx=re.compile(r"^(?:ZONA .*|[A-ZÀ-Ý ,]{4,40}|SPUMANTI.*|VINI .*)$"))
    for r in rows:
        r.wine = _titled(_tidy(re.sub(r"\s*€\.?\s*$", "", r.wine)))
        r.producer = _titled(r.producer) if r.producer else None
    return rows


def n26n_impero_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Pizzeria Impero (Verona): the wine list is on pages 41-45 of the restaurant's magazine PDF:
    'Wine   DOC …   Producer   € 23,00' under 'Bottiglia 0,375 / 0,750' and 'al bicchiere' (skipped);
    house wine on tap skipped (Paolo)."""
    rows, section, fmt = [], "?", None
    for p in _pdf_pages(raw)[40:45]:
        for l in p:
            st = l.strip()
            if re.match(r"(?i)^bottiglia\s+(0,\d+)", st):
                fmt = {"0,375": 375, "0,500": 500, "0,750": None, "0,75": None}.get(re.search(r"0,\d+", st).group(0), None)
                section = re.sub(r"(?i)^bottiglia.*", section.split(" / ")[0], st)
                continue
            if re.match(r"(?i)^al bicchiere", st):
                fmt = "glass"
                continue
            if re.match(r"(?i)^vini |^bollicine|^spumanti|^champagne|^rosati|^la nostra selezione", st):
                section = st
                continue
            segs = [t for _, t in _segments(re.sub(r"€\s+", "€", l))]
            if len(segs) < 3 or not re.fullmatch(r"€\d{1,4}(?:[.,]\d{2})?", segs[-1]) or fmt == "glass":
                continue
            if re.search(r"\d\s*l\b", st) and "IGT" in st and "Cantina Serena" in st:
                continue
            wine = " ".join(segs[:-2])
            rows.append(_mk(venue_id, section, wine, segs[-2], st, _price(segs[-1][1:]), year="-",
                            fmt=fmt if isinstance(fmt, int) else None))
    return rows


def n26n_cappello_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Locandina Cappello (Verona): 'WINE   € 91' / 'Producer - Area' / grapes."""
    rows = _wine_then_producer(venue_id, _pdf_flat(raw), re.compile(r"^[A-ZÀ-Ý’' ]{4,}$"), sep=r"\s+-\s+")
    for r in rows:
        r.wine = _titled(r.wine)
    return rows


def n26n_nastro_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Nastro Azzurro (Verona): '“Label” Wine - Producer ....... L 0,75   E . 75,00'; glass lines skipped,
    duplicates removed (Paolo)."""
    rows, section = [], "?"
    for l in _pdf_flat(raw):
        st = l.strip()
        m = re.match(r"^(?P<b>.+?)\s*\.{3,}\s*(?:L\s*(?P<l>[\d,]+))?\s*E\s*\.?\s*(?P<p>[\d.,]+)$", st)
        if not m:
            if re.fullmatch(r"[A-ZÀ-Ý][a-zà-ú’' ]{3,40}", st):
                section = st
            continue
        body = m.group("b")
        wine, producer = _last_sep(body, (" - ", " – "))
        litres = m.group("l") or "0,75"
        if _sec_skip(section) or litres in ("0,15", "0,125", "0,1"):
            continue
        y = _years(wine)
        rows.append(_mk(venue_id, section, wine, producer, st, _price(m.group("p")), year=y[-1] if y else "-",
                        fmt=int(float(litres.replace(",", ".")) * 1000) if litres != "0,75" else None))
    return _dedupe(rows)


def n26n_taverna_pdfs(venue_id: str, raw: bytes) -> list[WineRow]:
    """La Taverna di Via Stella (Verona): two PDFs (fetcher pdf_list). Italian list: 'Wine  Producer  2020
    [BIO]  € 50,00' + method/grapes lines; foreign list: upper-case producer headers, 'Wine  2009  € 160,00'."""
    rows = []
    for pdf in _pdf_blobs(raw):
        lines = [re.sub(r"\s{2,}BIO\s{2,}", "   ", l) for l in _pdf_flat(pdf)]
        part = _wpyp_rows(venue_id, lines)
        if len(part) < 20:
            part = _prodhead_engine(venue_id, lines, re.compile(r"^-.*-$|^[A-ZÀ-Ý ]+ DE [A-Z ]+$|^(?:MONTAGNE|VALL[EÉ]E|C[OÔ]TE)\b.*$"),
                                    desc_lines=1)
        rows += part
    return rows


def n26n_panevino_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """Trattoria Pane e Vino (Verona): 'Wine' / '|' / 'Producer' / '45' under 'Vini … - Region' headings;
    aperitifs, carafe wines and the glass list skipped (Paolo)."""
    lines = _html_lines(raw)
    start = next(i for i, l in enumerate(lines) if l == "Aperitivi")
    rows, section = [], "?"
    for k in range(start, len(lines)):
        l = lines[k]
        if re.fullmatch(r"\d{1,4}(?:[.,]\d{1,2})?", l) and k >= 3 and lines[k - 2] == "|":
            wine, producer = lines[k - 3], lines[k - 1]
            if _sec_skip(section) or re.search(r"(?i)aperitiv|caraff", section):
                continue
            y = _years(wine)
            rows.append(_mk(venue_id, section, wine, producer, f"{wine} | {producer} | {l}", _price(l),
                            year=y[-1] if y else "-", fmt=_fmt(wine, section)))
        elif l not in ("|",) and not re.search(r"\d", l) and k + 1 < len(lines) and lines[k + 1] != "|" and len(l) < 70 \
                and (re.match(r"(?i)vini|spumanti|champagne|aperitivi|bollicine", l)):
            section = l
    return rows


def n26n_ginestra_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """Ristorante La Ginestra (Hotel Leopardi): 'Wine' / '€ 26' / 'Producer'; for Champagne 'PRODUCER' /
    '€ 70' / 'Wine' / grapes. Half bottles kept with their format; spirits trolley skipped (Paolo)."""
    lines = _html_lines(raw)
    start = [i for i, l in enumerate(lines) if l == "Carta dei Vini"][-1]
    rows, section = [], "?"
    for k in range(start + 1, len(lines) - 1):
        l = lines[k]
        m = re.fullmatch(r"€\s*([\d.,]+)", l)
        if not m:
            if re.fullmatch(r"[A-ZÀ-Ý’' ]{4,}", l) and k + 2 < len(lines) and not re.fullmatch(r"€.*", lines[k + 1]):
                section = l
            continue
        a, b = lines[k - 1], lines[k + 1]
        if _upper(a) and not _upper(b):
            producer, wine = _titled(a), b
        else:
            wine, producer = a, b
        if _sec_skip(section) or re.fullmatch(r"€.*", wine + producer):
            continue
        y = _years(wine)
        rows.append(_mk(venue_id, section, wine, producer, f"{a} | {l} | {b}", _price(m.group(1)),
                        year=y[-1] if y else "-", fmt=_fmt(wine, section)))
    return _dedupe(rows)


def n26n_ristori_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Locanda Ristori (Verona): drinks first, then 'Wine  2021  Producer  46€' (+ grapes line). Entries at
    5-15 € are glasses and repeated sections exist (Paolo): prices ≤ 15 € skipped, duplicates removed."""
    rows = _wypp_rows(venue_id, _pdf_flat(raw), re.compile(r"^[A-ZÀ-Ý’' ]{4,}$"))
    return _dedupe([r for r in rows if (r.price_bottle or 0) > 15 and not r.wine.startswith("(") and not r.wine.endswith(")")])


def n26n_colonna_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Trattoria Alla Colonna (Verona): wines inside the food menu PDF, 'Wine (Producer)........15,00 €'.
    Food, house wines and glasses skipped (Paolo)."""
    rows, section = [], "?"
    for l in _pdf_flat(raw):
        st = l.strip()
        m = re.match(r"^(?P<w>[^.(]+?)\s*\((?P<p>[^)]+)\)\s*\.{2,}\s*(?P<pr>\d{1,4},\d{2})\s*€$", st)
        if not m:
            if re.fullmatch(r"(?i)(?:vini|bollicine|spumanti|champagne|rossi|bianchi|rosati)[^.\d]{0,40}", st):
                section = st
            continue
        if _sec_skip(section) or re.search(r"(?i)della casa|calice|bicchiere|sfuso", section + st):
            continue
        rows.append(_mk(venue_id, section, m.group("w"), m.group("p"), st, _price(m.group("pr")), fmt=_fmt(m.group("w"))))
    return rows


def n26n_grandhotel_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """L'Osteria Grand Hotel (Milan), 'I vini' page: 'WINE ’19' / '[(grapes)] Producer (Region)'; no prices
    (labels only)."""
    lines = _html_lines(raw)
    start = next(i for i, l in enumerate(lines) if l == "VINI" and i > 0 and lines[i - 1] == "I")
    rows, section = [], "?"
    for k in range(start + 1, len(lines) - 1):
        l, nx = lines[k], lines[k + 1]
        if re.search(r"(?i)newsletter|cookie|p\.\s?iva|©", l):
            break
        m = re.fullmatch(r"(?:\(([^)]*)\)\s*)?(.+?)\s*\(([^)]+)\)", nx) or \
            re.fullmatch(r"(?:\(([^)]*)\)\s*)?(AZ\s?\.\s?.+?)()", nx)
        if m and m.group(2).upper().startswith("AZ"):
            m = type("M", (), {"group": lambda self, i, _m=m: (_titled(re.sub(r"^AZ\s?\.\s?", "", _m.group(2))) if i == 2
                                                               else (_m.group(i) or None))})()
        elif not _upper(l) or not m or _upper(nx):
            if _upper(l) and not m and len(l) < 50 and not re.search(r"[’']\s?\d{2}", l):
                section = l
            continue
        if not _upper(l) or l.startswith(("AZ.", "AZ ")):
            continue
        yy = re.search(r"[’']\s?(\d{2})\b", l)
        year = ("19" if yy and int(yy.group(1)) > 40 else "20") + yy.group(1) if yy else "-"
        wine = _titled(_tidy(re.sub(r"[’']\s?\d{2}\b\.?", "", l)))
        grapes = m.group(1)
        rows.append(_mk(venue_id, section.title(), wine, m.group(2), f"{l} | {nx}", None, year=year, grapes=grapes,
                        region=m.group(3), fmt=1500 if grapes and "magnum" in grapes.lower() else None))
    return rows


def n26n_binari_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Osteria del Binari (Milan), version without prices: 'Wine  [2023]  Producer' by type and country.
    The glass list, beers, spirits and liqueurs are skipped (Paolo). Labels only."""
    lines = _pdf_flat(raw)
    start = next(i for i, l in enumerate(lines) if l.strip() == "pag. 4") - 4
    rows, section = [], "?"
    for l in lines[start:]:
        segs = _segments(l)
        if not segs:
            continue
        if len(segs) == 1 and segs[0][0] >= 15 and len(segs[0][1]) < 50 and not re.search(r"\d", segs[0][1]):
            section = segs[0][1]
            continue
        prod = [t for x, t in segs if x >= 55 and not YEAR_CELL.match(t)]
        year = next((t for x, t in segs if YEAR_CELL.match(t)), None)
        wine = " ".join(t for x, t in segs if x < 55 and not YEAR_CELL.match(t))
        if not prod or not wine or _sec_skip(section) or re.search(r"(?i)pag\.", l):
            continue
        rows.append(_mk(venue_id, section, wine, " ".join(prod), l.strip(), None,
                        year=year if year and year[0].isdigit() else "-", fmt=_fmt(wine, section)))
    return rows


def n26n_radicigallarate_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """Radici Osteria Contemporanea (Gallarate): one page per type (fetcher n26n_pages; the glass page and
    the bar are not read, Paolo). Items '80' / 'Producer – Wine' / 'grapes, 14,5% Vol, 2021'; 'IN RIORDINO'
    (out of stock) instead of a price gives a row without price."""
    rows = []
    for pg in _blob_pages(raw):
        lines = _html_lines(pg["html"])
        section = pg["url"].rstrip("/").rsplit("/", 1)[-1].replace("-", " ").title()
        for k in range(1, len(lines) - 1):
            l = lines[k]
            if " – " not in l or not re.fullmatch(r"\d{1,4}|IN RIORDINO", lines[k - 1]):
                continue
            producer, wine = [x.strip() for x in l.split(" – ", 1)]
            meta = lines[k + 1]
            y = _years(meta) or _years(wine)
            price = _price(lines[k - 1]) if lines[k - 1].isdigit() else None
            rows.append(_mk(venue_id, section, wine, producer, f"{lines[k - 1]} | {l} | {meta}", price,
                            year=y[-1] if y else "-", grapes=meta.split(",")[0], fmt=_fmt(wine)))
    return rows


def n26n_marina_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Ma.Ri.Na. (Olgiate Olona): 'Producer' / 'Wine | 2023 | GRAPES   19' blocks; the glass selection and
    descriptive pages are skipped; impossible vintages (Paolo: a '2042') dropped."""
    rows, section, producer, prev = [], "?", None, None
    for l in _pdf_flat(raw):
        st = l.strip()
        if not st:
            continue
        m = re.match(r"^(?P<b>[^|]+?)\s*\|\s*(?P<y>[^|]*?)\s*\|\s*(?P<g>.*?)\s{2,}(?P<p>\d{1,4}(?:[.,]\d{2})?)$", st)
        if m:
            if prev and not _upper(prev):
                producer = prev
            prev = None
            if _sec_skip(section):
                continue
            y = (_years(m.group("y")) or ["-"])[0]
            if y != "-" and int(y) > 2026:
                y = "-"
            rows.append(_mk(venue_id, section, m.group("b"), producer, f"{producer} | {st}", _price(m.group("p")),
                            year=y, grapes=m.group("g").title() or None, fmt=_fmt(m.group("b"))))
            continue
        if _upper(st) and len(st) < 60:
            section = st
            prev = None
        elif len(st) < 45 and len(st.split()) <= 6 and st[:1].isupper() and not re.search(r"[.,:;]\s|[.:]$", st):
            prev = st
        else:
            prev = None
    return rows


def n26n_confine_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """Confine Pizza e Cantina (Milan): one page per wine type (fetcher n26n_pages; glass, soft drinks,
    drinks, beers, ciders and spirits pages not read, Paolo). Items 'Producer – Wine' / '2019' / grapes / '420'."""
    rows = []
    for pg in _blob_pages(raw):
        lines = _html_lines(pg["html"])
        section = pg["url"].rstrip("/").rsplit("/", 1)[-1].replace("-", " ").title()
        for k in range(len(lines) - 1):
            l = lines[k]
            if " – " not in l or len(l) > 120:
                continue
            nxt = lines[k + 1:k + 4]
            price_i = next((j for j, x in enumerate(nxt) if re.fullmatch(r"\d{1,4}(?:[.,]\d{2})?", x) and not re.fullmatch(YEAR, x)), None)
            if price_i is None:
                continue
            between = nxt[:price_i]
            year = next((x for x in between if re.fullmatch(rf"{YEAR}|S\.?A\.?|N\.?V\.?|MA", x)), None)
            grapes = next((x for x in between if x != year), None)
            producer, wine = [x.strip() for x in l.split(" – ", 1)]
            rows.append(_mk(venue_id, section, wine, producer, " | ".join([l] + nxt[:price_i + 1]), _price(nxt[price_i]),
                            year=year if year and year[0].isdigit() else "-", grapes=grapes, fmt=_fmt(wine)))
    return rows


def n26n_eggs_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Eggs (Milan): 'Wine 2019 – 12,5% - Producer   €90' + grapes line; the opening glass list (€7-12),
    beers, ciders and cocktails are skipped (Paolo). ABV removed from the name."""
    lines = _pdf_flat(raw)
    start = next(i for i, l in enumerate(lines) if re.search(r"–\s*\d{1,2}(?:[.,]\d)?\s?%", l) and re.search(r"€\s*(?:[2-9]\d|\d{3})\b", l))
    rows = _line_engine(venue_id, lines[max(0, start - 3):], "last_dash", min_price=15,
                        section_rx=re.compile(r"^[A-ZÀ-Ý’' –\-]{4,}$"))
    for r in rows:
        r.wine = _tidy(re.sub(r"\s*[–-]?\s*\d{1,2}(?:[.,]\d)?\s?%\s*[–-]?\s*", " ", r.wine))
        if r.producer:
            r.producer = _tidy(re.sub(r"^\d{1,2}(?:[.,]\d)?\s?%\s*", "", r.producer))
    return [r for r in rows if not _skip(r.wine)]


def n26n_veciomacello_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Vecio Macello (Verona): mixed-case producer headers / 'Wine …   € 22' / grapes; glass list skipped
    (Paolo)."""
    sec = re.compile(r"^(?:[A-ZÀ-Ý][a-zà-ú]+(?: [A-Za-zà-ú’']+){0,3}|[A-ZÀ-Ý’' ]{4,})$")
    lines = [l for l in _pdf_flat(raw)]
    regions = re.compile(r"^(?:Veneto|Friuli Venezia Giulia|Trentino Alto Adige|Lombardia|Piemonte|Toscana|Sicilia|Sardegna|"
                         r"Campania|Puglia|Marche|Umbria|Abruzzo|Emilia Romagna|Francia|Champagne|Germania|Austria|"
                         r"Spagna|Bollicine|Vini .*|Rossi|Bianchi|Rosati|Dolci|Magnum|Calici|Al calice)$")
    return _prodhead_engine(venue_id, [l for l in lines], regions, desc_lines=0,
                            prod_fn=lambda l: None if _desc_like(l) else _tidy(l))


REGION_IMPORTERS = {
    "n26n_eggs_pdf": n26n_eggs_pdf,
    "n26n_veciomacello_pdf": n26n_veciomacello_pdf,
    "n26n_confine_html": n26n_confine_html,
    "n26n_radicigallarate_html": n26n_radicigallarate_html,
    "n26n_marina_pdf": n26n_marina_pdf,
    "n26n_grandhotel_html": n26n_grandhotel_html,
    "n26n_binari_pdf": n26n_binari_pdf,
    "n26n_colonna_pdf": n26n_colonna_pdf,
    "n26n_ristori_pdf": n26n_ristori_pdf,
    "n26n_panevino_html": n26n_panevino_html,
    "n26n_ginestra_html": n26n_ginestra_html,
    "n26n_cappello_pdf": n26n_cappello_pdf,
    "n26n_nastro_pdf": n26n_nastro_pdf,
    "n26n_taverna_pdfs": n26n_taverna_pdfs,
    "n26n_impero_pdf": n26n_impero_pdf,
    "n26n_greppia_pdf": n26n_greppia_pdf,
    "n26n_vescovomoro_pdf": n26n_vescovomoro_pdf,
    "n26n_letorri_pdf": n26n_letorri_pdf,
    "n26n_veglio_html": n26n_veglio_html,
    "n26n_argaj_html": n26n_argaj_html,
    "n26n_orco_html": n26n_orco_html,
    "n26n_arco_html": n26n_arco_html,
    "n26n_damanuela_html": n26n_damanuela_html,
    "n26n_accademia_html": n26n_accademia_html,
    "n26n_4ciance_pdf": n26n_4ciance_pdf,
    "n26n_chiocciola_pdf": n26n_chiocciola_pdf,
    "n26n_enoclub_pdf": n26n_enoclub_pdf,
    "n26n_ape_pdf": n26n_ape_pdf,
    "n26n_vecchioborgo_pdf": n26n_vecchioborgo_pdf,
    "n26n_politano_pdf": n26n_politano_pdf,
    "n26n_ventuno_pdf": n26n_ventuno_pdf,
    "n26n_marsupino_pdf": n26n_marsupino_pdf,
    "n26n_marcelin_pdf": n26n_marcelin_pdf,
    "n26n_puntidivista_pdf": n26n_puntidivista_pdf,
    "n26n_giardinetto_pdf": n26n_giardinetto_pdf,
    "n26n_mercato_pdf": n26n_mercato_pdf,
    "n26n_borromeo_pdf": n26n_borromeo_pdf,
    "n26n_acaja_pdf": n26n_acaja_pdf,
    "n26n_5sensi_pdf": n26n_5sensi_pdf,
    "n26n_francesco_pdf": n26n_francesco_pdf,
    "n26n_casacrippa_pdf": n26n_casacrippa_pdf,
    "n26n_verum_pdf": n26n_verum_pdf,
    "n26n_cacciatori_pdfs": n26n_cacciatori_pdfs,
    "n26n_rabezzana_html": n26n_rabezzana_html,
    "n26n_piazza_html": n26n_piazza_html,
    "n26n_menumal_producer": n26n_menumal_producer,
    "n26n_guarini_pdf": n26n_guarini_pdf,
    "n26n_guviol_pdf": n26n_guviol_pdf,
    "n26n_almondo_pdf": n26n_almondo_pdf,
    "n26n_carloecamillo_pdf": n26n_carloecamillo_pdf,
    "n26n_gaudenzio_pdf": n26n_gaudenzio_pdf,
    "n26n_tregalline_pdf": n26n_tregalline_pdf,
    "n26n_santommaso_pdf": n26n_santommaso_pdf,
    "n26n_visconti_html": n26n_visconti_html,
    "n26n_fortuna_html": n26n_fortuna_html,
    "n26n_vinobuono_html": n26n_vinobuono_html,
    "n26n_viola_html": n26n_viola_html,
    "n26n_radici_html": n26n_radici_html,
    "n26n_strecciolo_pdf": n26n_strecciolo_pdf,
    "n26n_roteo_pdf": n26n_roteo_pdf,
    "n26n_cut_pdf": n26n_cut_pdf,
    "n26n_gigianca_pdf": n26n_gigianca_pdf,
    "n26n_poggio_pdf": n26n_poggio_pdf,
    "n26n_sucar_pdf": n26n_sucar_pdf,
    "n26n_numero2_html": n26n_numero2_html,
    "n26n_campanili_html": n26n_campanili_html,
    "n26n_wpyp_pdf": n26n_wpyp_pdf,
    "n26n_collina_pdf": n26n_collina_pdf,
    "n26n_dagiacomo_html": n26n_dagiacomo_html,
    "n26n_coronate_pdf": n26n_coronate_pdf,
    "n26n_annetta_pdf": n26n_annetta_pdf,
    "n26n_caps_producer_pdf": n26n_caps_producer_pdf,
    "n26n_castagni_pdfs": n26n_castagni_pdfs,
    "n26n_passerotto_pdf": n26n_passerotto_pdf,
    "n26n_frangente_pdf": n26n_frangente_pdf,
    "n26n_ratana_pdf": n26n_ratana_pdf,
    "n26n_az_blocks_pdf": n26n_az_blocks_pdf,
    "n26n_foodwriters_pdf": n26n_foodwriters_pdf,
    "n26n_qromo": n26n_qromo,
    "n26n_giulio_html": n26n_giulio_html,
    "n26n_acquabella_html": n26n_acquabella_html,
    "n26n_remulass_pdf": n26n_remulass_pdf,
    "n26n_alfresco_html": n26n_alfresco_html,
    "n26n_bele_pdf": n26n_bele_pdf,
}
REGION_FETCHERS = {
    "n26n_cacciatori": n26n_cacciatori_fetch,
    "n26n_pages": n26n_pages_fetch,
    "n26n_castagni": n26n_castagni_fetch,
}
