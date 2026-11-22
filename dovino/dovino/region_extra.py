"""Importers for Paolo's list of 22/11/2026 (59 new venues: Milan, Rome,
Lombardy, Turin, Tuscany, Florence, Bologna, Bari, Pescara/Abruzzo and
Copenhagen). Sources are in sources_extra.json (ids prefixed ``x_``).

Every importer has the usual signature ``fn(venue_id, raw) -> list[WineRow]``
and is registered in ``REGION_IMPORTERS`` under an ``x_`` name, so nothing
clashes with the other region modules. Sources that need more than one HTTP
request have a fetcher in ``REGION_FETCHERS`` (``fn(list_url) -> bytes``):
every request goes through ``shops._get`` (same UA, robots.txt checked for
each URL, 401/403/429 -> Blocked) and ``roma._sleep_for`` (>= 1.5 s between
requests, or the site's Crawl-delay when it asks for more).

Paolo's per-venue instructions (skip glasses, beer, cocktails, sake,
non-alcoholic, named sections; keep the bottle price) are applied in each
importer; pipeline.keep_row removes the rest. Copenhagen prices stay in DKK
as printed (the source carries "currency": "DKK").

Take-away prices: when a list shows both an in-room and a take-away price,
price_bottle keeps the in-room bottle price and the take-away price goes into
the flag ``takeaway:<amount>``, which pipeline.with_takeaway turns into
``price_takeaway`` (also set directly when the row model has that field).
"""
from __future__ import annotations

import json
import re
from dataclasses import fields as _dc_fields

import requests

from .model import WineRow
from .roma import ProducerSplitter, ZW_RX, _guess_row, _sleep_for
from .shops import Blocked, _get, _is_not_wine, _pdf_text, _row, _soup, _split_urls
from .textutil import clean_space, find_vintage, parse_price

YEAR = r"(?:19[4-9]\d|20[0-3]\d)"
YEAR_RX = re.compile(rf"(?<!\d){YEAR}(?!\d)")
GLASS_RX = re.compile(r"calice|calici|al bicchiere|by the glass|mescita|\bglas\b|på glas|vin på glas|coravin", re.I)
SKIP_RX = re.compile(r"birr|beer|\bøl\b|cocktail|distillat|spirit|liquor|liquori|amar[io]\b|grapp|whisk|\brum\b|\bgin\b|"
                     r"vodka|cognac|armagnac|calvados|analcol|alcohol.?free|non.?alcohol|low.?/?.?zero|zero alcol|"
                     r"alkoholfri|sake|sidr|cider|cidre|mjød|mead|idromele|soft drink|acqua|water|caff[eè]|coffee|"
                     r"\bt[eè]\b|\btea\b|juice|succhi|wine pairing|percorso|degustazion|menu degust", re.I)
DEG_RX = re.compile(r"(?i)\b(?:d[eé]g\.?|sbocc\w*\.?|disgorg\w*|d[ée]gorg\w*)\s*:?\s*(?:19|20)\d{2}")
HAS_TAKEAWAY = "price_takeaway" in {f.name for f in _dc_fields(WineRow)}


# ==========================================================================
# Shared helpers
# ==========================================================================
def _pget(url: str, s: requests.Session) -> requests.Response:
    """Polite GET: robots.txt (shops._get), then >= 1.5 s / Crawl-delay."""
    _sleep_for(url)
    r = _get(url, s)
    r.raise_for_status()
    return r


def _tidy(s: str | None) -> str:
    return clean_space(re.sub(r"^[\s,;:–—\-|·•*]+|[\s,;:–—\-|·•*]+$", "", s or ""))


def _no_year(s: str) -> str:
    return _tidy(YEAR_RX.sub(" ", s))


def _price(s: str | None) -> float | None:
    """'1.200,00' / '1200.00' / '85' / '85,-' / 'kr. 850' -> float."""
    if not s:
        return None
    t = re.sub(r"(?i)kr\.?|dkk|€|eur", "", s).strip().rstrip(",-").strip()
    if re.fullmatch(r"\d{1,3}(?:[.\s]\d{3})+(?:,\d{1,2})?", t):
        return float(re.sub(r"[.\s]", "", t.split(",")[0]) + "." + (t.split(",")[1] if "," in t else "0"))
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?", t):        # 1,200.00
        return float(t.replace(",", ""))
    return parse_price(t)


def _vintage_field(y: str | None) -> tuple[int | None, list[str]]:
    if not y:
        return None, []
    y = y.strip()
    v = find_vintage(y)
    if v and re.fullmatch(rf"{YEAR}", y):
        return v, []
    if re.fullmatch(r"(?i)s\.?\s?a\.?|n\.?\s?v\.?|nv|mv|ikke årgang|-", y):
        return None, []
    return v, ([f"vintage_text:{y}"] if v is None or not re.fullmatch(rf"'?{YEAR}", y) else [])


def _mk(venue_id: str, section: str, wine: str, producer: str | None, raw: str, price: float | None,
        year: str | None = None, glass: float | None = None, region: str | None = None,
        grapes: str | None = None, fmt: int | None = None, takeaway: float | None = None,
        guessed: bool = False) -> WineRow:
    """Build a row. The vintage comes from `year` when given, else from the name."""
    wine = _tidy(wine)
    r = _row(venue_id, _tidy(section) or "?", wine, _tidy(producer) or None, raw, price=price, glass=glass,
             vintage_src=year if year is not None else DEG_RX.sub(" ", wine), fmt_src=wine + " " + (raw or ""),
             region=region, grapes=grapes, fmt=fmt)
    if year is not None:
        v, fl = _vintage_field(year)
        r.vintage = v or find_vintage(wine)
        r.flags += fl
    if takeaway:
        r.flags.append(f"takeaway:{takeaway:g}")
        if HAS_TAKEAWAY:
            setattr(r, "price_takeaway", float(takeaway))
    return _guess_row(r, guessed)


def _skip(*texts: str | None) -> bool:
    t = " ".join(x for x in texts if x)
    return bool(SKIP_RX.search(t))


def _is_glass(*texts: str | None) -> bool:
    return bool(GLASS_RX.search(" ".join(x for x in texts if x)))


def _upper(s: str) -> bool:
    letters = [c for c in s if c.isalpha()]
    return bool(letters) and sum(c.isupper() for c in letters) >= 0.85 * len(letters)


def _grapes_paren(s: str) -> tuple[str, str | None]:
    """'Barolo 2020 (Nebbiolo)' -> ('Barolo 2020', 'Nebbiolo')."""
    m = re.search(r"\(([^()]*)\)\s*$", s) or re.search(r"\(([^()]*)\)", s)
    if not m:
        return s, None
    return clean_space(s[:m.start()] + " " + s[m.end():]), clean_space(m.group(1)) or None


def _last_sep(body: str, seps=(" – ", " — ", " - ", "–")) -> tuple[str, str | None]:
    """'Wine … – Producer' -> ('Wine …', 'Producer') at the last separator."""
    best = -1
    sep_len = 0
    for sep in seps:
        i = body.rfind(sep)
        if i > best:
            best, sep_len = i, len(sep)
    if best <= 0:
        return body, None
    return _tidy(body[:best]), _tidy(body[best + sep_len:]) or None


def _first_sep(body: str, seps=(" – ", " — ", " - ")) -> tuple[str | None, str]:
    """'Producer - Wine …' -> ('Producer', 'Wine …') at the first separator."""
    idx = [(body.find(s), s) for s in seps if body.find(s) > 0]
    if not idx:
        return None, body
    i, sep = min(idx)
    return _tidy(body[:i]), _tidy(body[i + len(sep):])


def _pdf_lines(raw: bytes, first: int | None = None, last: int | None = None, layout=True) -> list[str]:
    return [ZW_RX.sub("", l).replace(" ", " ").rstrip() for l in _pdf_text(raw, layout, first, last).splitlines()]


def _pages(raw: bytes, layout=True) -> list[list[str]]:
    text = _pdf_text(raw, layout)
    return [[ZW_RX.sub("", l).replace(" ", " ").rstrip() for l in p.splitlines()] for p in text.split("\f")]


def _split_columns(lines: list[str], at: int | None = None, min_gap: int = 3) -> list[str]:
    """Two-column page -> left column lines then right column lines.

    The cut is the character position `at` (or the most common start of a
    right-hand block); a line is only cut on a run of spaces near it."""
    if at is None:
        starts = {}
        for l in lines:
            for m in re.finditer(r"\s{%d,}(?=\S)" % min_gap, l):
                p = m.end()
                if 40 <= p <= 140:
                    starts[p] = starts.get(p, 0) + 1
        if not starts:
            return lines
        at = max(starts, key=starts.get)
    left, right = [], []
    for l in lines:
        if len(l) <= at - 2:
            left.append(l)
            continue
        cut = None
        for m in re.finditer(r"\s{%d,}" % min_gap, l):
            if m.start() <= at + 2 and m.end() >= at - 6:
                cut = m
        if cut is None and l[:at].strip() == "":
            left.append("")
            right.append(l.strip())
            continue
        if cut is None:
            left.append(l)
            continue
        left.append(l[:cut.start()])
        right.append(l[cut.end():])
    return left + [""] + right


# ==========================================================================
# Rome
# ==========================================================================
RETRO_LINE = re.compile(r"^(?P<body>\S.*?)\s+(?:(?P<glass>\d{1,3})|-)?\s+(?P<bottle>\d{2,4})$")


def x_retrobottega_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Retrobottega: 'Wine 2022 (grapes) – Producer   [glass|-]   bottle'.
    Upper-case centred headings are sections, 'Italia'/'Mondo'/... regions.
    The opening 'Today By the glass' page repeats wines of the list: skipped."""
    rows, section, region = [], None, None
    for line in _pdf_lines(raw):
        s = line.strip()
        if not s or re.fullmatch(r"Glass\s+Bottle", s):
            continue
        if "by the glass" in s.lower():
            section = "glass"
            continue
        m = RETRO_LINE.match(s)
        if not m or " – " not in s and "–" not in s:
            if _upper(s) and len(s) < 70:
                section, region = s.title(), None
            elif len(s) < 25 and not re.search(r"\d", s):
                region = s
            continue
        if section in (None, "glass"):
            continue
        body, producer = _last_sep(m.group("body"))
        wine, grapes = _grapes_paren(body)
        rows.append(_mk(venue_id, section, wine, producer, s, _price(m.group("bottle")),
                        glass=_price(m.group("glass")), region=region, grapes=grapes))
    return rows


RINALDI_RIGHT = re.compile(r"\s{2,}(?:(?P<fmt>\d(?:[,.]\d+)?\s*L\.?)\s*)?(?P<year>(?:19|20)\d{2}|\d{3}|S\.?\s?A\.?|N\.?V\.?)?"
                           r"\s+(?P<price>\d{1,5}(?:[.,]\d{2}))\s*$")
RINALDI_ANCHOR = re.compile(r"-\s*(?:DOCG?|AOC|AOP|IGT|IGP|DOP|VdT|VDF|VSQ|Vin de France|DO|DOCa|AVA|QbA|Pr[äa]dikat\w*|"
                            r"Grand Cru|[A-Z]{2,5})\s*$", re.I)
PCT_RX = re.compile(r"\d+\s*%|%\s*\d+")


def x_anchor_block_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Rinaldi al Quirinale: blocks of 'Name' / 'grapes - DOC' / 'Producer'
    on the left, with a column of 'vintage  price' lines (optionally
    '1,5 L.') beside the block, vertically centred on it. Each price line is
    given to the block it sits in, else to the nearest block on the page."""
    rows = []
    title = ""
    for page in _pages(raw):
        region = None
        left: list[tuple[int, str]] = []
        rights: list[tuple[int, re.Match, str]] = []
        for i, line in enumerate(page):
            if not line.strip() or re.search(r"Pagina \d+ di \d+|INDICE|Pag\. \d", line):
                continue
            if line.startswith("Rinaldi al Quirinale"):
                title = clean_space(line.replace("Rinaldi al Quirinale", ""))
                continue
            m = RINALDI_RIGHT.search(line)
            text = line[:m.start()] if m else line
            if m:
                rights.append((i, m, clean_space(line)))
            if text.strip():
                indent = len(text) - len(text.lstrip())
                if indent >= 18 and not m and len(text.strip()) < 40:
                    region = text.strip()
                    continue
                left.append((i, clean_space(text)))
        left = [(i, t) for i, t in left if not re.fullmatch(r"(?i)ris\.?|riserva", t)]
        anchors = [k for k, (_, t) in enumerate(left) if RINALDI_ANCHOR.search(t)
                   or (PCT_RX.search(t) and not (k + 1 < len(left) and (PCT_RX.search(left[k + 1][1])
                                                                       or RINALDI_ANCHOR.search(left[k + 1][1]))))]
        blocks = []
        prev_end = -1
        for n, a in enumerate(anchors):
            start = prev_end + 1
            prod_k = a + 1 if a + 1 < len(left) and (n + 1 >= len(anchors) or a + 1 < anchors[n + 1]) else None
            names = [t for _, t in left[start:a]]
            if not names:
                continue
            name = names[0]
            grapes = clean_space(" ".join(names[1:] + [left[a][1]]))
            producer = left[prod_k][1] if prod_k is not None else None
            top = left[start][0]
            bottom = left[prod_k][0] if prod_k is not None else left[a][0]
            blocks.append({"name": name, "grapes": grapes, "producer": producer, "top": top, "bottom": bottom,
                           "region": region})
            prev_end = prod_k if prod_k is not None else a
        if not blocks:
            continue
        for i, m, raw_line in rights:
            inside = [b for b in blocks if b["top"] <= i <= b["bottom"]]
            b = inside[0] if inside else min(blocks, key=lambda b: min(abs(i - b["top"]), abs(i - b["bottom"])))
            fmt = None
            if m.group("fmt"):
                fmt = int(float(m.group("fmt").rstrip("L. ").replace(",", ".")) * 1000)
            y = m.group("year")
            grapes = re.sub(r"\s*-\s*(?:DOCG?|AOC|IGT|IGP|DOP|AOP)\s*$", "", b["grapes"])
            rows.append(_mk(venue_id, title, b["name"], b["producer"],
                            f'{b["name"]} | {b["grapes"]} | {b["producer"]} | {raw_line}', _price(m.group("price")),
                            year=y if y and re.fullmatch(r"(?:19|20)\d{2}", y) else (y or ""),
                            region=b["region"], grapes=grapes or None, fmt=fmt))
    return rows


def x_rinaldi_pdfs(venue_id: str, raw: bytes) -> list[WineRow]:
    """Rinaldi al Quirinale: one PDF per section (fetcher pdf_list)."""
    from .region_centro_sud import _pdf_raws
    rows = []
    for pdf in _pdf_raws(raw):
        rows += x_anchor_block_pdf(venue_id, pdf)
    return rows


def _dedupe(rows: list[WineRow]) -> list[WineRow]:
    seen, out = set(), []
    for r in rows:
        k = (r.wine.lower(), (r.producer or "").lower(), r.vintage, r.format_ml, r.price_bottle)
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


ANIMA_ITEM = re.compile(r"^(?P<head>.+?)\s+(?P<price>\d{2,5})\s*$")


def _spaced_heading(s: str) -> str | None:
    """'V I N I B I A N C H I I T A L I A …' -> 'Vini Bianchi Italia' (known words only)."""
    toks = s.split()
    if len(toks) < 4 or sum(len(t) == 1 for t in toks) < 0.7 * len(toks):
        return None
    flat = "".join(toks).upper()
    words = [w for w in ("VINI", "SPUMANTI", "CHAMPAGNE", "ROSÈ", "BIANCHI", "ROSATI", "ROSSI", "DOLCI", "ITALIA",
                         "FRANCIA", "NUOVO MONDO", "MONDO", "KOSHER", "GERMANY") if w.replace(" ", "") in flat]
    if "NUOVO MONDO" in words and "MONDO" in words:
        words.remove("MONDO")
    if "ROSÈ" in words and "ROSATI" in words:
        words.remove("ROSÈ")
    return " ".join(w.title() for w in words) or flat.title()


def x_anima_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Anima (The Rome EDITION), pdftotext -raw. Bottle pages only (pages
    marked 'Mescita by the glass' and the illustrated intro are skipped, and
    wines repeated across sections are kept once). Items are
    'Label, Producer 2021 | grapes   95' or 'Cuvée, Maison NV |   154' with
    'grapes - place' on the next line."""
    rows, section = [], "?"
    for page in _pdf_text(raw, "raw").split("\f"):
        flat = page.replace(" ", "")
        if "BOTTIGLIA" not in flat or "MESCITA" in flat:
            continue
        lines = [clean_space(l.replace("\x08", " ")) for l in page.splitlines()]
        for i, s in enumerate(lines):
            if not s:
                continue
            h = _spaced_heading(s)
            if h:
                if not re.search(r"(?i)bottiglia|bythebottle|animawines", h):
                    section = h
                continue
            m = ANIMA_ITEM.match(s)
            if not m or not ("|" in s or "," in s):
                continue
            left, _, right = m.group("head").partition("|")
            left, right = _tidy(left), _tidy(right)
            grapes = right or None
            if not right and i + 1 < len(lines) and " - " in lines[i + 1]:
                grapes = _tidy(lines[i + 1].split(" - ")[0])
            ym = re.search(rf"(?<!\d)({YEAR})(?!\d)|\bNV\b", left)
            year = ym.group(1) if ym and ym.group(1) else ""
            core = _tidy(re.sub(rf"(?<!\d){YEAR}(?!\d)|\bNV\b", " ", left)).replace('" "', "").strip()
            guessed = False
            if "," in core:
                wine, producer = [_tidy(x) for x in core.rsplit(",", 1)]
            elif right:
                wine, producer, guessed = right, core, True
            else:
                wine, producer = core, None
            rows.append(_mk(venue_id, section, wine, producer, s, _price(m.group("price")), year=year,
                            grapes=grapes, guessed=guessed))
    return _dedupe(rows)


# ==========================================================================
# Lombardy (outside Milan)
# ==========================================================================
CROTASC_LINE = re.compile(rf"^(?P<c0>\S.*?)?\s{{2,}}(?P<year>{YEAR}(?:\s*\.\s*{YEAR})*|s\.\s?a\.?)\s+(?P<label>\S.*?)\s{{2,}}"
                          r"(?P<price>\d{2,5})\s*$")
HOUSE_DENOM = re.compile(r"(?i)\b(?:DOCG?|IGT|IGP|metodo classico|vino passito|vino rosso|vino bianco)\b")


def x_crotasc_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Ristorante Crotasc: 'Producer   2019   Label . Cuvée   85' with the
    producer only on its first line, grapes on the next line, region and
    type headings alone on a line. The house wines (first pages) carry the
    appellation in the first column instead of a producer: no producer."""
    rows, section, region, producer, house = [], "?", None, None, False
    for line in _pdf_lines(raw):
        s = line.strip()
        if not s:
            continue
        m = CROTASC_LINE.match(line)
        if not m:
            if len(line) - len(line.lstrip()) < 15 and len(s) < 40 and not re.search(r"\d{2}", s):
                if re.fullmatch(r"(?i)vini \w+|bollicine.*|champagne|magnum|vecchie annate|mezze.*|dolci.*|passiti.*", s):
                    section, region = s, None
                else:
                    region = s
            continue
        c0 = _tidy(m.group("c0"))
        if c0:
            house = bool(HOUSE_DENOM.search(c0))
            producer = None if house else c0
            denom = c0 if house else None
        label = _tidy(m.group("label").replace(" . ", " "))
        year = m.group("year")
        years = YEAR_RX.findall(year)
        fmt = 1500 if section.lower() == "magnum" else (375 if re.search(r"0,375|mezz", label + section, re.I) else None)
        wine = f"{denom} {label}" if house and denom else label
        rows.append(_mk(venue_id, section, wine, producer, s, _price(m.group("price")),
                        year=years[0] if len(years) == 1 else ("" if not years else year), region=region, fmt=fmt))
    return rows


VALT_LINE = re.compile(r"^(?P<wine>\S.*?)\s{2,}(?:(?P<prod>\S.*?)\s{2,})?€\s*(?P<price>\d[\d.,]*)\s*$")


def x_valtellina_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Hotel Valtellina: 'WINE NAME D.O.C.   Producer   € 30,00', grapes on
    the next line (sometimes with the rest of the producer name in the
    producer column); '@' marks wines 'in arrivo'. Section headings
    'Vini rossi - Red wine - Rotweine [0,375]'."""
    lines = _pdf_lines(raw)
    rows, section = [], "?"
    for i, line in enumerate(lines):
        s = line.strip()
        if not s:
            continue
        m = VALT_LINE.match(s)
        if not m:
            if re.fullmatch(r"(?i)(?:vini|bollicine|champagne|spumanti|dessert|passiti|dolci)\b.{0,60}", s):
                section = s
            continue
        wine, prod = m.group("wine"), m.group("prod")
        if not prod:                      # column gap lost: producer = trailing mixed-case words
            toks = wine.split()
            k = len(toks)
            while k > 1 and not _upper(toks[k - 1]) and not YEAR_RX.fullmatch(toks[k - 1]):
                k -= 1
            if k < len(toks):
                wine, prod = " ".join(toks[:k]), " ".join(toks[k:])
        if _skip(wine, section) or _is_glass(section):
            continue
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        grapes = None
        if nxt.strip() and "€" not in nxt:
            parts = re.split(r"\s{3,}", nxt.strip())
            grapes = parts[0].replace("@", "").strip() or None
            if prod and len(parts) > 1 and m.start("prod") >= 0:
                prod = prod + " " + parts[1]                      # 'Madonne' / 'delle Vittorie'
        flags_arrivo = "@" in s or "@" in nxt[:60]
        fmt = 375 if re.search(r"0,375|\b375\s*ml", wine + " " + section, re.I) else None
        name = _tidy(wine.replace("@", ""))
        name = name.title() if _upper(name) else name
        r = _mk(venue_id, section.split(" - ")[0], name, prod, s, _price(m.group("price")), grapes=grapes, fmt=fmt)
        if flags_arrivo:
            r.flags.append("in_arrivo")
        rows.append(r)
    return rows


TABLE_LINE = re.compile(rf"^(?P<wine>\S.*?)\s{{2,}}(?P<prod>\S.*?)\s{{2,}}(?:(?P<year>{YEAR}|s\.\s?a\.?|N\.?V\.?|S\.A\.)\s+)?"
                        r"(?:€\s*)?(?P<price>\d{1,5}(?:[.,]\d{1,2})?)\s*€?\s*$")
TABLE_CONT = re.compile(rf"^(?P<pre>.*?)\s{{2,}}(?P<year>{YEAR}|s\.\s?a\.?)\s+(?:€\s*)?(?P<price>\d{{1,5}}(?:[.,]\d{{1,2}})?)\s*€?\s*$")


HOUSE_PREFIX = {"tenuta", "castello", "cantina", "cantine", "fattoria", "podere", "marchesi", "domaine", "château",
                "chateau", "azienda", "agricola", "villa", "tenute", "poderi", "conti", "famiglia", "fratelli", "f.lli"}


def _k1(s: str | None) -> str:
    return (s or "").strip().lower()


def _extend_producer(rows: list[WineRow], last: tuple, more: str) -> None:
    """A producer wrapped onto the grapes line ('Tenuta' / 'San Guido'): fix the rows of `last`."""
    for r in reversed(rows):
        if r.wine != _tidy(last[0]) or r.producer != (_tidy(last[1]) or None):
            break
        r.producer = clean_space(f"{r.producer} {more}")


def _table_pdf(venue_id: str, raw: bytes, heading_rx: re.Pattern, skip_rx: re.Pattern = SKIP_RX,
               min_indent_heading: int = 10, first_page: int | None = None) -> list[WineRow]:
    """Column lists 'Wine   Producer   [Year]   Price' (grapes on the next
    line); extra vintages of the same wine on lines with only 'Year Price'.
    Centred lines matching heading_rx are sections; sections matching
    skip_rx or GLASS_RX (and 'cl' glass measures) are skipped."""
    rows, section, last, head_prod, prev_item = [], "?", None, None, False
    for line in _pdf_lines(raw, first_page):
        s = line.strip()
        was_item, prev_item = prev_item, False
        if not s:
            continue
        hm = re.fullmatch(r"(?P<p>.*?)\s{2,}Annata\s+€?", s)
        if hm:
            head_prod = None if re.fullmatch(r"(?i)cantina|", hm.group("p").strip()) else hm.group("p").strip()
            continue
        if not s or re.fullmatch(r"(?i)pag\.?\s*\d+|\d+|cantina\s+(annata\s+)?€?", s):
            continue
        indent = len(line) - len(line.lstrip())
        m = TABLE_LINE.match(s)
        if m and indent < min_indent_heading and not re.search(r"\b\d{1,2}\s*cl\b", s):
            if _skip(section) or _is_glass(section):
                last = None
                continue
            wine, prod, year = m.group("wine"), m.group("prod"), m.group("year") or ""
            fmt = None
            hf = re.search(r"\s+(375|1,5\s*L|magnum)$", prod, re.I)
            if hf:
                prod, fmt = prod[:hf.start()], 375 if hf.group(1) == "375" else 1500
            if last and was_item and _k1(last[1]) in HOUSE_PREFIX and not YEAR_RX.fullmatch(prod):
                _extend_producer(rows, last, prod)                 # 'Tenuta' / 'San Guido'
                last = (last[0], last[1] + " " + prod)
                rows.append(_mk(venue_id, section, last[0], last[1], s, _price(m.group("price")), year=year))
                prev_item = False
                continue
            if head_prod and YEAR_RX.fullmatch(prod) and not re.search(r"%|\bvol\b|;", wine, re.I) and not was_item:
                last = (wine, head_prod)
                rows.append(_mk(venue_id, section, wine, head_prod, s, _price(m.group("price")), year=prod, fmt=fmt))
                prev_item = True
                continue
            ym = re.search(rf"\s({YEAR})$", prod)
            if ym and not year:
                prod, year = prod[:ym.start()], ym.group(1)
            if last and (YEAR_RX.fullmatch(prod) or re.search(r"%|\bvol\b|;$", wine, re.I) or not prod.strip()):
                if not YEAR_RX.fullmatch(prod) and prod.strip():
                    _extend_producer(rows, last, prod)
                    last = (last[0], last[1] + " " + prod)
                    year = year or ""
                else:
                    year = year or prod
                rows.append(_mk(venue_id, section, last[0], last[1], s, _price(m.group("price")), year=year))
                continue
            if YEAR_RX.fullmatch(prod):
                prod, year = head_prod or "", year or prod
            last = (wine, prod)
            rows.append(_mk(venue_id, section, wine, prod, s, _price(m.group("price")), year=year, fmt=fmt))
            prev_item = True
            continue
        if m and last and not (_skip(section) or _is_glass(section)) and re.search(r"%|\bvol\b", m.group("wine"), re.I):
            pass
        c = TABLE_CONT.match(line)
        if c and last and indent >= 0 and (not c.group("pre").strip() or len(c.group("pre")) - len(c.group("pre").lstrip()) < 20):
            if not (_skip(section) or _is_glass(section)):
                rows.append(_mk(venue_id, section, last[0], last[1], s, _price(c.group("price")), year=c.group("year")))
            continue
        if indent >= min_indent_heading and heading_rx.search(s) and len(s) < 70:
            section, last, head_prod = s, None, None
        elif re.fullmatch(r"(?i)birre:?|acqua.*|bibite.*|amari.*|distillati.*|grappe.*", s):
            section, last = s, None
    return rows


PIODA_HEADING = re.compile(r"(?i)\b(?:vini|vino|bollicine|champagne|spumanti|rosé|bianchi|rossi|dolci|passiti|calice|"
                           r"glass|magnum|mezze|birre|distillati|grappe|amari)\b")


def x_pioda_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """La Pioda (Livigno): drinks list first (water, beer: skipped), then
    'I vini al Calice' (skipped), then the bottle list in columns."""
    return _table_pdf(venue_id, raw, PIODA_HEADING)


def x_mirabelle_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """Mirabelle (Hotel Splendide Royal): accordion sections; each wine is
    '“Label” ’14 - Producer' / place / grape code, wines separated by an empty
    line. No prices are published online (source is labels_only)."""
    s = _soup(raw)
    rows, section = [], "?"
    for item in s.select(".dropdown-item"):
        hh = item.select_one(".dropdown-item__title-header")
        if hh:
            section = clean_space(hh.get_text())
            continue
        sub = item.select_one(".dropdown-item__title")
        region = clean_space(sub.get_text()) if sub else None
        box = item.select_one(".dropdown-content__text")
        if not box:
            continue
        html = re.sub(r"(?i)<br\s*/?>", "\n", str(box))
        for line in _soup(html).get_text().split("\n"):
            line = clean_space(line)
            if not re.search(r"\s[-–]\s", line):
                continue                                   # place / grape code lines
            body, producer = _last_sep(line, (" - ", " – "))
            wine, grapes = _grapes_paren(body)
            fmt = 1500 if "magnum" in section.lower() or re.search(r"(?i)magnum", line) else None
            rows.append(_mk(venue_id, section.title() if _upper(section) else section, wine, producer,
                            line, None, region=(region or "").title() or None, grapes=grapes, fmt=fmt))
    return rows


# ==========================================================================
# Giacomo group (Milan, Pietrasanta): same PDF layout for every restaurant
# ==========================================================================
GIACOMO_LINE = re.compile(rf"^(?P<wine>\S.*?)\s{{2,}}(?:(?P<fmt>\d(?:[,.]\d+)?\s*l)\s+)?(?:(?P<year>{YEAR}|s\.\s?a\.?)\s+)?"
                          r"(?P<prod>\S.*?)\s{2,}(?P<price>\d{2,5}(?:[.,]\d{2})?)$")


def _collapse_heading(s: str) -> str | None:
    """'  V INI ROSSI ITA LIA NI' (centred, letter-spaced upper case) -> 'VINIROSSIITALIANI'."""
    t = s.strip()
    if len(s) - len(s.lstrip()) < 15 or not _upper(t) or re.search(r"\d", t) or len(t) > 70:
        return None
    return t.replace(" ", "")


def x_giacomo_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Giacomo restaurants: 'Wine   [1,5 l]   [2019]   Producer   120' with
    grapes on the next line (a producer name too long for its column wraps
    onto that line). The opening 'Vini al calice' pages are skipped up to the
    first 'Grandi formati' heading; English subtitle lines are ignored."""
    lines = _pdf_lines(raw)
    rows, section, region, glass, last = [], "?", None, False, None
    for i, line in enumerate(lines):
        s = line.strip()
        if not s:
            continue
        if re.fullmatch(r"(?i)wines by the glass|.*\bglass\b.*", s) and i and _collapse_heading(lines[i - 1]):
            continue
        h = _collapse_heading(line)
        if h:
            if "CALICE" in h:
                glass = True
            elif h.startswith("GRANDIFORMATI"):
                glass = False
            nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
            if nxt and not _upper(nxt) and len(nxt) < 50 and not GIACOMO_LINE.match(nxt):
                section, region = nxt, None                      # English subtitle: 'Red Wines'
            else:
                region = h.title()
            last = None
            continue
        m = GIACOMO_LINE.match(s)
        if m and YEAR_RX.fullmatch(m.group("prod")) and last is not None:
            # another vintage on the grapes line: 'Pinot nero, Chardonnay   2013   800'
            if not glass:
                rows.append(_mk(venue_id, section, last.wine, last.producer, s, _price(m.group("price")),
                                year=m.group("prod"), region=last.region, fmt=last.format_ml))
            continue
        if not m:
            # producer wrapped under its column ('Château La Tour de' / "l'Evêque")
            if last and len(line) - len(line.lstrip()) > 40 and len(s) < 30 and rows and rows[-1] is last:
                last.producer = clean_space(f"{last.producer} {s}")
            elif last and re.search(r"\s{5,}\S", line) and rows and rows[-1] is last:
                tail = re.split(r"\s{5,}", s)
                if len(tail) == 2 and len(tail[1]) < 30:
                    last.producer = clean_space(f"{last.producer} {tail[1]}")
                if not last.grapes:
                    last.grapes = tail[0]
                last = None
            elif last and rows and rows[-1] is last and not last.grapes and len(s) < 120:
                last.grapes = s
                last = None
            continue
        if glass or _skip(section):
            continue
        fmt = None
        if m.group("fmt"):
            fmt = int(round(float(m.group("fmt")[:-1].strip().replace(",", ".")) * 1000))
        elif "GRANDIFORMATI" in section.replace(" ", "").upper():
            fmt = 1500
        last = _mk(venue_id, section, m.group("wine"), m.group("prod"), s, _price(m.group("price")),
                   year=m.group("year") or "", fmt=fmt, region=region)
        rows.append(last)
    return rows


GRAPE_WORDS = set("""
nebbiolo barbera dolcetto freisa grignolino ruche pelaverga arneis cortese timorasso erbaluce favorita moscato brachetto
sangiovese canaiolo colorino ciliegiolo mammolo foglia tonda pugnitello malvasia trebbiano procanico ansonica vermentino
vernaccia albana ortrugo pignoletto lambrusco montepulciano pecorino passerina cococciola verdicchio bianchello lacrima
cesanese bellone grechetto sagrantino aglianico fiano greco falanghina piedirosso coda volpe pallagrello casavecchia
asprinio primitivo negroamaro susumaniello bombino nero di troia magliocco gaglioppo guarnaccino greco nerello
mascalese cappuccio frappato nocera perricone grillo catarratto carricante inzolia zibibbo insolia minnella cannonau
bovale monica carignano nuragus semidano vermentino torbato cagnulari garnacha grenache syrah shiraz merlot cabernet
franc sauvignon chardonnay pinot nero noir bianco blanc grigio gris meunier riesling gewurztraminer gewürztraminer
traminer kerner sylvaner silvaner müller muller thurgau lagrein schiava vernatsch teroldego nosiola marzemino refosco
schioppettino pignolo ribolla friulano tocai vitovska malvazija glera garganega turbiana corvina corvinone rondinella
molinara oseleta durella gamay trousseau poulsard savagnin chenin melon mourvèdre mourvedre cinsault carignan
viognier marsanne roussanne semillon sémillon muscadelle petit manseng gros tannat tempranillo albariño albarino
godello mencia mencía xarel-lo macabeo parellada assyrtiko xinomavro agiorgitiko zweigelt blaufränkisch
blaufrankisch grüner veltliner furmint chardon-nay nay e and altri vitigni autoctoni uve varie
""".split())


def _strip_grapes(producer: str) -> tuple[str, str | None]:
    """'Gaja Nebbiolo' -> ('Gaja', 'Nebbiolo'); 'Etnella Nerello Mascalese, Nerello Cappuccio' -> ('Etnella', …)."""
    toks = producer.replace(",", " , ").split()
    k = len(toks)
    while k > 1 and (_k1(toks[k - 1]).strip(".") in GRAPE_WORDS or toks[k - 1] in (",", "%") or
                     re.fullmatch(r"\d+%?", toks[k - 1])):
        k -= 1
    while k > 1 and toks[k - 1] == ",":
        k -= 1
    if k == 1 and _k1(toks[0]) in HOUSE_PREFIX and len(toks) > 1:
        k = 2                                            # 'Cascina Grillo' is a name, not 'Cascina' + grape
    head = " ".join(toks[:k]).replace(" , ", ", ")
    tail = " ".join(toks[k:]).replace(" , ", ", ").strip(" ,") or None
    return head, tail


ROSCIOLI_PRICE = re.compile(r"^(?P<text>\S.*?)\s{2,}(?P<price>\d{2,5})\s*$")


def x_roscioli_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Rimessa Roscioli: 'Wine 2019 [Magnum], Producer Grapes (Region) ■   65',
    often wrapped over two lines (before or after the price). Producer stories
    at the start are skipped (the list starts at 'GRANDI FORMATI'); 'SIDRO'
    and 'NO ALCHOL' at the end are skipped (Paolo: no beer, no alcohol-free)."""
    items, cur, section, started = [], None, "?", False
    for line in _pdf_lines(raw):
        s = line.strip()
        if not s or re.fullmatch(r"\d{1,3}", s):
            continue
        indent = len(line) - len(line.lstrip())
        if indent >= 15 and _upper(s) and not re.search(r"\d", s) and len(s) < 40:
            if s.startswith("GRANDI FORMATI"):
                started = True
            if started:
                section, cur = s.title(), None
            continue
        if not started or re.search(r"(?i)sidro|alchol|alcohol|analcol|birr", section):
            continue
        if indent >= 15 and not ROSCIOLI_PRICE.match(s) and len(s) < 40:
            continue                                      # sub-zone headings ('Montagne de Reims')
        m = ROSCIOLI_PRICE.match(s)
        if m:
            if cur and cur["price"] is None:
                cur["text"] += " " + m.group("text")
                cur["price"] = m.group("price")
                cur["raw"] += " | " + s
            else:
                cur = {"text": m.group("text"), "price": m.group("price"), "section": section, "raw": s}
                items.append(cur)
        else:
            if cur and cur["price"] is not None and ("," not in cur["text"] or "," not in s
                                                       or re.match(r"^[a-zà-ü(]", s)):
                cur["text"] += " " + s                    # wrapped tail: producer rest, grapes, region
                cur["raw"] += " | " + s
            else:
                cur = {"text": s, "price": None, "section": section, "raw": s}
                items.append(cur)
    rows = []
    for it in items:
        if it["price"] is None:
            continue
        t = clean_space(it["text"].replace("■", " "))
        region = None
        rm = re.search(r"\(([^()]*)\)\s*$", t)
        if rm:
            region, t = rm.group(1), t[:rm.start()].strip()
        if "," in t:
            wine, producer = [x.strip() for x in t.split(",", 1)]
        else:
            wine, producer = t, None
        grapes = None
        guessed = False
        if producer:
            producer, grapes = _strip_grapes(producer)
            guessed = grapes is not None
        fmt = None
        if re.search(r"(?i)\bmagnum\b", wine):
            fmt, wine = 1500, clean_space(re.sub(r"(?i)\bmagnum\b", "", wine))
        lm = re.search(r"(?i)\b(\d(?:[.,]\d)?)\s*l\b", wine)
        if lm:
            fmt, wine = int(float(lm.group(1).replace(",", ".")) * 1000), clean_space(wine[:lm.start()] + wine[lm.end():])
        if re.search(r"(?i)\bmagnum\b", it["section"]) and fmt is None:
            fmt = 1500
        rows.append(_mk(venue_id, it["section"], wine, producer, it["raw"], _price(it["price"]), region=region,
                        grapes=grapes, fmt=fmt, guessed=guessed))
    return rows


PIERLUIGI_LINE = re.compile(rf"^(?P<wine>\S.*?)\s{{2,}}(?P<prod>\S.*?)\s{{2,}}(?:(?P<fmt>Magnum|Jeroboam|Mathusalem|Rehoboam|"
                            rf"Doppio Magnum|Imperiale|Salmanazar|Balthazar|Nabuchodonosor|3\s?l|1,5\s?l)\s+)?"
                            rf"(?P<year>{YEAR}|n\.\s?v\.?|s\.\s?a\.?)\s+€\s*(?P<price>[\d.,]+)(?:\s+€\s*(?P<price2>[\d.,]+))?\s*$", re.I)
BIG_FORMATS = {"magnum": 1500, "doppio magnum": 3000, "jeroboam": 3000, "3l": 3000, "3 l": 3000, "1,5l": 1500,
               "1,5 l": 1500, "rehoboam": 4500, "mathusalem": 6000, "imperiale": 6000, "salmanazar": 9000,
               "balthazar": 12000, "nabuchodonosor": 15000}


def x_pierluigi_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Pierluigi: 'Wine   Producer (Region)   [Magnum] 2016   € 320,00'.
    'Vini al calice' / 'Vini al bicchiere (Coravin)' blocks (headings ending
    in '10 cl' / '12,5 cl') and 'Vini analcolici' are skipped; 'Mezze
    bottiglie' are 375 ml. When a line has glass and bottle prices the bottle
    price is kept."""
    rows, section, region, mode = [], "?", None, "bottle"
    for line in _pdf_lines(raw):
        s = line.strip().replace("\t", " ")
        if not s or re.fullmatch(r"\d{1,3}", s):
            continue
        m = PIERLUIGI_LINE.match(clean_space(s) if "\t" in line else s)
        if not m:
            if "€" in s or re.search(r"\s{2,}\d{1,3}(?:-\d{1,3})?$", s):
                continue                                  # index lines
            flat = s.replace(" ", "").lower()
            if re.search(r"inbottiglia|bythebottle", flat):
                continue                                  # 'Al bicchiere  In bottiglia' column header
            if re.search(r"calice|bicchiere|bytheglass|coravin", flat) or re.search(r"\d+(?:,\d+)?\s*cl$", s):
                mode = "glass"
            elif re.search(r"analcolic|alcoholfree|dealcol", flat):
                mode = "skip"
            elif "/" in s:
                mode = "half" if re.search(r"mezzebottiglie|halfbottle", flat) else "bottle"
                section, region = clean_space(s.split("/")[0]), None
                if re.search(r"(?i)\s{2}[ia-z]\s[a-z]", s):            # letter-spaced: 'M e z z e …'
                    section = re.sub(r"(?<=\w) (?=\w\b)|(?<=\b\w) (?=\w)", "", section)
            elif len(s) < 60:
                region = s
            continue
        if mode in ("glass", "skip"):
            continue
        prod, reg = m.group("prod"), region
        rm = re.search(r"\(([^()]*)\)\s*$", prod)
        if rm:
            prod, reg = prod[:rm.start()].strip(), rm.group(1)
        fmt = BIG_FORMATS.get((m.group("fmt") or "").lower().replace("  ", " ")) or (375 if mode == "half" else None)
        price = _price(m.group("price2") or m.group("price"))
        glass = _price(m.group("price")) if m.group("price2") else None
        rows.append(_mk(venue_id, section, m.group("wine"), prod, s, price, year=m.group("year"),
                        glass=glass, region=reg, fmt=fmt))
    return rows
