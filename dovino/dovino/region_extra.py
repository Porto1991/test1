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
    if re.fullmatch(r"\d{1,7}", t):
        return float(t)
    return parse_price(t)


def _vintage_field(y: str | None) -> tuple[int | None, list[str]]:
    if not y:
        return None, []
    y = y.strip()
    v = find_vintage(y)
    if v and re.fullmatch(rf"{YEAR}", y):
        return v, []
    if re.fullmatch(r"(?i)s\.?\s?a\.?|n\.?\s?[vm]\.?|nv|mv|ikke årgang|-|", y):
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
        r.vintage = None if year == "-" else (v or find_vintage(DEG_RX.sub(" ", wine)))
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


def _wine_side_score(s: str) -> int:
    from .roma import _is_wine_word
    return sum(1 for t in s.split() if _is_wine_word(t) or _k1(t) in GRAPE_WORDS)


DELFRATE_CODES = {"SB": "Spumanti", "SR": "Spumanti Rosè", "SP": "Prosecco", "CH": "Champagne", "CR": "Champagne Rosè",
                  "BL": "Bianchi Leggeri", "BM": "Bianchi Media Struttura", "BS": "Bianchi Strutturati",
                  "RO": "Rosati", "RL": "Rossi Leggeri", "RM": "Rossi Media Struttura", "RS": "Rossi Strutturati"}
DELFRATE_SPARKLING = {"Spumanti", "Spumanti Rosè", "Prosecco", "Champagne", "Champagne Rosè"}
DELFRATE_GRAPES = re.compile(r"%|-\s*(?:DOCG?|IGT|IGP|AOC|AOP|DOP|VdF|VDT)\s*-|\bVol\.", re.I)


def x_delfrate_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Ristorante Del Frate: blocks 'Producer - Wine' (sparkling) or
    'Wine - Producer' (still wines) at the left margin; vintage, region and
    price on the same line or on the lines below (right columns); the block
    ends with the grapes line '… 100% -DOCG- Vol. 12,5%'. The side of the
    dash holding fewer wine/grape words is taken as the producer."""
    blocks, cur, section = [], None, "?"
    for line in _pdf_lines(raw):
        s = line.strip()
        if re.fullmatch(r"[A-Z]{2}", s) and s in DELFRATE_CODES:
            section = DELFRATE_CODES[s]
            continue
        if not s or s.startswith("Del Frate Ristorante") or re.fullmatch(r"[A-Z]{2,4}", s):
            continue
        if DELFRATE_GRAPES.search(s) and cur:
            cur["grapes"] = s
            blocks.append(cur)
            cur = None
            continue
        indent = len(line) - len(line.lstrip())
        parts = re.split(r"\s{2,}", s)
        if indent == 0 and " - " in parts[0]:
            if cur:
                blocks.append(cur)
            cur = {"head": parts[0], "right": parts[1:], "section": section, "raw": s}
        elif cur:
            cur["right"] += parts
            cur["raw"] += " | " + s
    from collections import Counter
    seen = Counter(_k1(x) for b in blocks for x in b["head"].split(" - ", 1))
    rows = []
    for b in blocks:
        right = " ".join(b["right"])
        pm = re.search(r"(\d{1,4}(?:[.,]\d{2})?)\s*$", right)
        if not pm:
            continue
        year = YEAR_RX.search(right)
        a, c = [x.strip() for x in b["head"].split(" - ", 1)]
        fmt = None
        fm = re.search(r"(?i)\s*-?\s*cl\.?\s*(37,5|50|150)\b", c)
        if fm:
            fmt, c = {"37,5": 375, "50": 500, "150": 1500}[fm.group(1)], c[:fm.start()].strip()
        producer_first = b["section"] in DELFRATE_SPARKLING
        sa, sc = _wine_side_score(a), _wine_side_score(c)
        if sa == 0 and sc > 0:
            producer_first = True
        elif sc == 0 and sa > 0:
            producer_first = False
        elif seen[_k1(a)] > 1 and seen[_k1(c)] <= 1 and sa == 0:
            producer_first = True
        elif seen[_k1(c)] > 1 and seen[_k1(a)] <= 1 and sc == 0:
            producer_first = False
        wine, producer = (c, a) if producer_first else (a, c)
        region = clean_space(YEAR_RX.sub(" ", right[:pm.start()])) or None
        grapes = re.split(r"\s*-\s*(?:DOCG?|IGT|IGP|AOC|AOP|DOP)\b|\s+Vol\.", b.get("grapes") or "")[0] or None
        rows.append(_mk(venue_id, b["section"], wine, producer, b["raw"] + " | " + (b.get("grapes") or ""),
                        _price(pm.group(1)), year=year.group(0) if year else "", region=region,
                        grapes=grapes, fmt=fmt))
    return rows


# ==========================================================================
# Milan
# ==========================================================================
RADRIZZANI_LINE = re.compile(r"^(?P<region>\S.*?)\s{2,}(?P<prod>\S.*?)\s{2,}(?P<wine>\S.*?)\s*-\s*(?P<fmt>\d+(?:,\d+)?)\s*l\b", re.I)


def x_radrizzani_pdfs(venue_id: str, raw: bytes) -> list[WineRow]:
    """Drogheria Radrizzani: one PDF per type linked from enoteca.html
    (fetcher linked_pdfs): 'Francia - Champagne   BOLLINGER   ROSÉ - 0,75 l'.
    No prices and no vintages are published (source is labels_only)."""
    import base64
    try:
        pdfs = json.loads(raw)["pdfs"]
    except (ValueError, KeyError, TypeError):
        pdfs = [{"url": "", "b64": base64.b64encode(raw).decode()}]
    newest: dict[str, dict] = {}                 # one file per type: the latest upload wins
    for p in pdfs:
        m = re.search(r"vini-([a-z]+)-(\d{4}-\d{2})", p["url"])
        kind, date = (m.group(1), m.group(2)) if m else (p["url"], "")
        if kind not in newest or date > newest[kind]["date"]:
            newest[kind] = dict(p, date=date, kind=kind)
    rows = []
    for p in newest.values():
        section = {"bollicine": "Bollicine", "bianchi": "Bianchi", "rossi": "Rossi", "rosati": "Rosati",
                   "dessert": "Dessert"}.get(p["kind"], "?")
        for line in _pdf_text(base64.b64decode(p["b64"])).splitlines():
            m = RADRIZZANI_LINE.match(line.strip())
            if not m:
                continue
            region = clean_space(m.group("region"))
            ml = int(round(float(m.group("fmt").replace(",", ".")) * 1000))
            wine = clean_space(m.group("wine"))
            wine = wine.title() if _upper(wine) else wine
            prod = clean_space(m.group("prod"))
            prod = prod.title() if _upper(prod) else prod
            rows.append(_mk(venue_id, section, wine, prod, clean_space(line), None, region=region, fmt=ml))
    return _dedupe(rows)


# ==========================================================================
# Tuscany / Florence
# ==========================================================================
PRODFIRST_LINE = re.compile(rf"^(?P<prod>\S.*?)\s{{2,}}(?P<wine>\S.*?)\s+(?P<year>{YEAR}|s\.\s?a\.?|n\.\s?v\.?|NV)\s+"
                            r"(?:€\s*)?(?P<price>\d{2,5}(?:[.,]\d{2})?)\s*€?$", re.I)




def x_monteverdi_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Monteverdi Tuscany (Zita, Oreade): 'PRODUCER   Wine - Cuvée   2017   190'
    then, under it, the rest of a long producer name (upper case, first
    column), the appellation (first column) and the grapes (second column,
    'Magnum1,5L.' there marks a magnum). Region pages open with a heading
    followed by two paragraphs. The list ends with 'Sake' and
    'LOW / ZERO Alcohol' (skipped, as Paolo asks)."""
    lines = _pdf_lines(raw)
    rows, section, cur = [], "?", None
    for i, line in enumerate(lines):
        s = clean_space(line)
        if not s:
            cur = None
            continue
        m = PRODFIRST_LINE.match(line.strip())
        if m:
            prod = clean_space(m.group("prod"))
            cur = _mk(venue_id, section, m.group("wine"), prod, s, _price(m.group("price")), year=m.group("year"))
            cur.producer = prod
            rows.append(cur)
            continue
        if cur is not None:
            parts = re.split(r"\s{2,}", line.rstrip())
            indent = len(line) - len(line.lstrip())
            first = parts[0].strip() if indent < 5 else ""
            rest = " ".join(p.strip() for p in (parts[1:] if indent < 5 else parts) if p.strip())
            if first and _upper(first) and not re.search(r"\b(?:AOC|DOCG?|IGT)\b", first):
                cur.producer = clean_space(f"{cur.producer} {first}")
            elif first:
                cur.region = first
            if rest:
                fm = re.search(r"(?i)magnum|jeroboam|(\d(?:,\d)?)\s*L\.?$", rest)
                if fm:
                    cur.format_ml = 1500 if fm.group(0).lower().startswith("magnum") else (
                        3000 if "jero" in fm.group(0).lower() else int(float(fm.group(1).replace(",", ".")) * 1000))
                    rest = clean_space(rest[:fm.start()])
                if rest:
                    if re.match(r"^(?:1er|grand|“|\"|cru\b)", rest, re.I) and not cur.grapes:
                        cur.wine = clean_space(f"{cur.wine} {rest}")
                    else:
                        cur.grapes = clean_space(f"{cur.grapes or ''} {rest}")
            cur.raw = clean_space(cur.raw + " | " + s)[:400]
            continue
        if len(s) < 45 and not re.search(r"\d", s) and not s.endswith((".", ",")) and s[0].isupper():
            if re.search(r"(?i)\bsake\b|alcohol|analcol", s):
                break
            nxt = next((clean_space(x) for x in lines[i + 1:i + 4] if clean_space(x)), "")
            if len(nxt) > 70:
                section = s
    for r in rows:
        r.producer = r.producer.title() if _upper(r.producer) else r.producer
    return rows


BSP_LINE = re.compile(rf"^(?P<c0>\S.*?)?\s{{2,}}(?P<wine>\S.*?)\s{{2,}}(?:(?P<year>{YEAR}|N\.?\s?V\.?|s\.\s?a\.?)\s+)?"
                      r"(?P<price>\d{1,5}(?:\.\d{3})*[,.]\d{2})\s*$")


def _grapes_like(s: str) -> bool:
    toks = [t for t in re.split(r"[\s,/]+", s) if t and not re.fullmatch(r"\d+%?|e|and", t, re.I)]
    return bool(toks) and sum(_k1(t).strip(".()") in GRAPE_WORDS for t in toks) >= 0.6 * len(toks)


BSP_EXTRA = re.compile(rf"^\s+(?:(?P<fmt>Magnum|Jeroboam|1,5\s?l)\s+)?(?P<year>{YEAR})?\s*(?P<price>\d{{1,5}}(?:\.\d{{3}})*[,.]\d{{2}})\s*$",
                       re.I)


def x_borgo_sp_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Borgo Santo Pietro (Trattoria sull'Albero): 'Producer   Wine   2014   490,00'
    with the producer only on its first wine; the line below holds the
    producer's village and the grapes, and sometimes another vintage and
    price (also on lines with only 'year  price'). Right-aligned headings
    are sections: 'Proposta al calice', '… Coravin' and 'Percorsi
    degustazione' are skipped (Paolo)."""
    lines = _pdf_lines(raw)
    rows, section, producer, last = [], "?", None, None
    for line in lines:
        s = line.strip()
        if not s:
            continue
        indent = len(line) - len(line.lstrip())
        skip = _is_glass(section) or bool(re.search(r"(?i)percors|degustaz|indice|pairing", section))
        x = BSP_EXTRA.match(line)
        if x and last is not None:
            if not skip:
                fmt = 1500 if x.group("fmt") else None
                rows.append(_mk(venue_id, section, last.wine, last.producer, s, _price(x.group("price")),
                                year=x.group("year") or "", fmt=fmt))
            continue
        if x or re.search(r"\d[,.]\d{2}$", s) and indent >= 30:
            continue
        m = BSP_LINE.match(line) if indent < 30 else None
        if not m:
            if indent >= 40 and len(s) < 60 and not re.fullmatch(r"\d+", s):
                if not re.search(r"(?i)wines?\b|white|red|sparkling|sweet|table of", s) or re.search(
                        r"(?i)by the glass|coravin|pairing", s):
                    section, producer, last = s, None, None
            continue
        if skip:
            continue
        c0 = _tidy(m.group("c0"))
        if _grapes_like(m.group("wine")) and last is not None:
            rows.append(_mk(venue_id, section, last.wine, last.producer, s, _price(m.group("price")),
                            year=m.group("year") or ""))
            continue
        if c0:
            producer = c0
        last = _mk(venue_id, section, m.group("wine"), producer, s, _price(m.group("price")), year=m.group("year") or "")
        rows.append(last)
    return rows


def x_belmond_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Belmond Villa San Michele: 'Producer - Appellation - Label   2019   120'
    under centred upper-case headings. 'Vini al calice' (with the dessert
    wines by the glass) is skipped up to 'Mezze bottiglie'; an asterisk marks
    bottles also poured with Coravin (kept, asterisk removed)."""
    rows, section, glass, head = [], "?", False, None
    for line in _pdf_lines(raw):
        s = line.strip()
        if not s:
            continue
        indent = len(line) - len(line.lstrip())
        m = re.match(rf"^(?P<body>\S.*?)\s{{2,}}(?:(?P<year>{YEAR}|N\.?V\.?|s\.a\.)\s+)?(?P<price>\d{{2,5}})$", s)
        if not m or indent > 10:
            if indent > 10 and _upper(s) and len(s) < 50 and not re.search(r"\d", s):
                if "CALICE" in s:
                    glass = True
                elif re.search(r"MEZZE|MAGNUM|BOTTIGLIE|FORMATI", s):
                    glass = False
                section = s.title()
                head = section if section in ("Gaja",) else None       # producer pages
            elif indent <= 10 and len(s) < 45 and not re.search(r"\d", s) and " - " not in s and section != "Gaja":
                head = s                                                # 'Luciano Sandrone' above its wines
            continue
        if glass:
            continue
        body = m.group("body").replace("*", "")
        producer, wine = _first_sep(body, (" - ", " – ", " –", "– "))
        if head and (producer is None or _wine_side_score(producer) > 0
                     or re.search(r"\b(?:IGT|DOCG?|AOC)\b|grand cru|^\w+ \w+ grand", producer, re.I)):
            producer, wine = head, body
        elif producer:
            head = None
        fmt = 375 if "mezze" in section.lower() else (1500 if "magnum" in section.lower() else None)
        rows.append(_mk(venue_id, section, wine, producer, s, _price(m.group("price")),
                        year=m.group("year") or "", fmt=fmt))
    return rows


def x_mosto_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Mosto&Carnazza (Como): three-line blocks, left column 'Region' /
    'Area' / 'Producer', right column 'WINE NAME appellation 2021' / grapes
    and notes, price (or 'Magnum' + price) at the right. The producer is the
    last left-column entry of the block. Calvados is skipped (Paolo); Port
    stays with the dessert wines."""
    blocks, cur, section = [], None, "?"
    for line in _pdf_lines(raw):
        if not line.strip() or "I vini di Mosto" in line:
            continue
        indent = len(line) - len(line.lstrip())
        if indent > 10 and _upper(line.strip()) and len(line.strip()) < 60 and not re.search(r"\d{2}", line):
            section, cur = clean_space(line).split(" – ")[0].title(), None
            continue
        parts = re.split(r"\s{2,}", line.strip())
        c0 = parts[0] if indent < 4 else ""
        rest = parts[1:] if indent < 4 else parts
        price = None
        if rest and re.fullmatch(r"\d{1,4},\d{2}", rest[-1]):
            price = rest.pop()
        magnum = bool(rest and rest[-1].lower() == "magnum" and rest.pop())
        text = clean_space(" ".join(rest))
        starts = bool(c0 and text and not re.match(r"^\d|^[a-zà-ü]", text)
                      and (re.search(r"\b[A-ZÀ-Ü’']{3,}\b", text) or re.search(r"(?i)\b(?:docg?|igt|igp|aoc)\b", text))
                      and not re.match(r"(?i)formato", text))
        if starts:
            cur = {"wine": text, "lefts": [c0], "price": price, "magnum": magnum, "section": section,
                   "raw": clean_space(line), "grapes": None}
            blocks.append(cur)
            continue
        if cur is None:
            continue
        if c0:
            cur["lefts"].append(c0)
        if text and cur["grapes"] is None:
            cur["grapes"] = text
        cur["price"] = cur["price"] or price
        cur["magnum"] = cur["magnum"] or magnum
        cur["raw"] += " | " + clean_space(line)
    rows = []
    for b in blocks:
        if not b["price"] or re.search(r"(?i)calvados|grappa|whisk|\brum\b|gin\b", b["wine"] + b["raw"]):
            continue
        producer = b["lefts"][-1] if len(b["lefts"]) > 1 else None
        rows.append(_mk(venue_id, b["section"], b["wine"], producer, b["raw"], _price(b["price"]),
                        region=b["lefts"][0], grapes=b["grapes"], fmt=1500 if b["magnum"] else None))
    return rows


# ==========================================================================
# Bologna, Bari, Pescara
# ==========================================================================
def x_carracci_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """I Carracci (Grand Hotel Majestic, Bologna): 'APPELLATION Label   Producer
    2017   € 100' with grapes on the next line; the producer column is left
    empty for further wines of the same producer, and further vintages sit
    on the grapes line. Prices may be printed with spaces ('€ 1 0 00').
    Page 1 (glasses, tasting menus) is skipped as Paolo asks; '€ N.D.'
    prices are kept as missing."""
    rows, section, last = [], "?", None
    for line in _pdf_lines(raw, first=2):
        s = line.rstrip()
        if not s.strip():
            continue
        parts = [(m.start(), m.group()) for m in re.finditer(r"\S(?:.*?\S)?(?=\s{2,}|$)", s)]
        if not parts or not parts[-1][1].startswith("€"):
            t = s.strip()
            if not re.search(r"\d", t) and len(t) < 60 and (_upper(re.sub(r"[/–-].*", "", t))
                                                          or len(s) - len(s.lstrip()) > 15):
                section = clean_space(re.sub(r"(?<=\b[A-ZÀ-Ü]) (?=[A-ZÀ-Ü]{2,})", "", t.split("/")[0])).title() or section
                last = None
            continue
        price_txt = parts[-1][1][1:].replace(" ", "")
        price = None if re.match(r"(?i)n\.?d", price_txt) else _price(price_txt)
        parts = parts[:-1]
        year, year_pos = "", parts[-1][0] if parts else len(s)
        if parts and re.fullmatch(rf"{YEAR}|n\.m\.?|s\.a\.?|N\.?V\.?", parts[-1][1], re.I):
            year, year_pos = parts[-1][1], parts[-1][0]
            parts = parts[:-1]
        if not parts:
            continue
        prod = None
        fmt = None
        if parts and re.fullmatch(rf"(?i)({YEAR})\s+magnum", parts[-1][1]):
            year, fmt, year_pos = parts[-1][1][:4], 1500, parts[-1][0]
            parts = parts[:-1]
        if len(parts) > 1 and parts[-1][0] >= year_pos - 26:
            prod = parts[-1][1]
            parts = parts[:-1]
        wine = clean_space(" ".join(p for _, p in parts))
        if _skip(section) or _is_glass(section):
            continue
        if last is not None and _grapes_like(wine) and prod is None:
            rows.append(_mk(venue_id, section, last.wine, last.producer, s.strip(), price, year=year))
            continue
        if prod is None and last is not None:
            prod = last.producer
        last = _mk(venue_id, section, wine, prod, s.strip(), price, year=year, fmt=fmt)
        rows.append(last)
    return rows


def x_biancofiore_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Biancofiore (Bari), pdftotext -raw: 'Wine....Grapes....Producer 45'
    (dot leaders), regions in upper case, colours ('Bianchi', 'Rosati',
    'Rossi') as sub-headings. The cocktail section is skipped (Paolo)."""
    rows, section, colour = [], "?", None
    for line in _pdf_text(raw, "raw").splitlines():
        s = clean_space(ZW_RX.sub("", line))
        if not s:
            continue
        m = re.match(r"^(?P<body>.*\.{3,}.*?)\s*(?P<price>\d{2,4})$", s)
        if not m:
            if _upper(s) and len(s) < 50 and not re.search(r"\d", s):
                section, colour = s.title(), None
            elif re.fullmatch(r"(?i)bianchi|rosati|ros[ée]|rossi|orange|macerati|dolci", s):
                colour = s
            continue
        if _skip(section, colour) or _is_glass(section):
            continue
        parts = [p.strip() for p in re.split(r"\s*\.{3,}\s*", m.group("body")) if p.strip()]
        if len(parts) < 2:
            continue
        wine, grapes, producer = (parts[0], parts[1], parts[2]) if len(parts) >= 3 else (parts[0], None, parts[1])
        rows.append(_mk(venue_id, f"{section} {colour}" if colour else section, wine, producer, s,
                        _price(m.group("price")), grapes=grapes, region=section.title()))
    return rows


def x_taverna58_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Taverna 58 (Pescara): 'PRODUCER, Village' lines, then the producer's
    wines 'WINE NAME   14%   2017   300' (abv and vintage optional). The four
    'Vini al calice' at the start are skipped (Paolo)."""
    rows, section, producer, place = [], "?", None, None
    for line in _pdf_lines(raw):
        s = clean_space(line)
        if not s:
            continue
        indent = len(line) - len(line.lstrip())
        m = re.match(rf"^(?P<wine>.+?)(?:\s+(?P<abv>\d{{1,2}}(?:,\d)?%))?(?:\s+(?P<year>{YEAR}))?\s+(?P<price>\d{{1,4}})$", s)
        if m and indent < 10 and not re.fullmatch(r"\d+", s):
            if _is_glass(section) or _skip(section):
                continue
            wine = m.group("wine")
            rows.append(_mk(venue_id, section, wine.title() if _upper(wine) else wine, producer, s,
                            _price(m.group("price")), year=m.group("year") or "", region=place))
            continue
        if indent >= 10 and _upper(s) and not re.search(r"\d", s):
            if re.match(r"(?i)provincia|regione", s):
                place = s.title()
            else:
                section, producer = s.title(), None
            continue
        if indent < 10 and not re.search(r"\d{2,}", s):
            name, _, village = s.partition(",")
            producer = name.strip().title() if _upper(name) else name.strip()
            place = village.strip() or place
    return rows


# ==========================================================================
# Multi-page HTML lists
# ==========================================================================
def _pages_blob(pages: list[dict]) -> bytes:
    return json.dumps({"pages": pages}, ensure_ascii=False).encode()


def _blob_pages(raw: bytes) -> list[dict]:
    try:
        return json.loads(raw)["pages"]
    except (ValueError, KeyError, TypeError):
        return [{"url": "", "html": raw.decode("utf-8", errors="replace")}]


def x_link_pages_fetch(list_url: str) -> bytes:
    """An index page plus every page it links whose URL matches a pattern.

    list_url = 'index_url | regex' (default regex: '/categoria/\\d+')."""
    from urllib.parse import urljoin
    parts = [p.strip() for p in list_url.split(" | ")]
    index, pattern = parts[0], (parts[1] if len(parts) > 1 else r"/categoria/\d+")
    s = requests.Session()
    html = _pget(index, s).text
    rx = re.compile(pattern)
    urls = []
    for href in re.findall(r'href="([^"]+)"', html):
        u = urljoin(index, href.replace("&amp;", "&"))
        if rx.search(u) and u not in urls and u != index:
            urls.append(u)
    pages = [{"url": index, "html": html}]
    for u in urls[:120]:
        pages.append({"url": u, "html": _pget(u, s).text})
    return _pages_blob(pages)


def x_carne_spirito(venue_id: str, raw: bytes) -> list[WineRow]:
    """Carne & Spirito (Brescia): one page per category (65), each a table
    'Vino (name 'YY + grapes) | Produttore | Prezzo'. The 'Vini al bicchiere'
    category is skipped (Paolo); 'MG' in the name marks a magnum."""
    rows = []
    for page in _blob_pages(raw):
        s = _soup(page["html"])
        h = s.select_one("h1.art-postheader")
        section = clean_space(h.get_text()) if h else "?"
        if _is_glass(section) or _skip(section):
            continue
        for tr in s.select("table.art-carta-vini tr"):
            td = tr.find_all("td")
            if len(td) < 3:
                continue
            name_el = td[0].select_one(".nome-vino")
            name = clean_space(name_el.get_text()) if name_el else clean_space(td[0].get_text())
            desc = td[0].select_one(".vino-descrizione")
            grapes = clean_space(desc.get_text()) if desc else None
            producer = clean_space(td[1].get_text())
            price = _price(td[2].get_text())
            fmt = 1500 if re.search(r"\bMG\b|magnum", name + section, re.I) else (
                3000 if re.search(r"doppio magnum|\bDM\b", name + section, re.I) else None)
            ym = re.search(r"'\s?(\d{2})(?:\s?/\s?'?\s?(\d{2}))?", name)
            year = None
            if ym and not ym.group(2):
                y = int(ym.group(1))
                year = str(2000 + y if y <= 30 else 1900 + y)
            wine = clean_space(re.sub(r"'\s?\d{2}(?:\s?/\s?'?\s?\d{2})?", " ", name))
            r = _mk(venue_id, section, wine, producer, f"{name} | {grapes} | {producer} | {td[2].get_text(strip=True)}",
                    price, year=year or "", grapes=grapes, fmt=fmt)
            if ym and ym.group(2):
                r.flags.append(f"vintage_text:{ym.group(0).strip()}")
            rows.append(r)
    return rows


# ==========================================================================
# HTML lists read as text lines: 'name' line(s) followed by a price line
# ==========================================================================
def _html_lines(raw: bytes | str) -> list[str]:
    from .region_centro_sud import _lines
    return [clean_space(ZW_RX.sub("", l.replace(" ", " "))) for l in _lines(raw)]


def _name_price_items(lines: list[str], price_rx: re.Pattern, start_rx: re.Pattern | None = None,
                      stop_rx: re.Pattern | None = None, heading_rx: re.Pattern | None = None,
                      name_lines: int = 1) -> list[dict]:
    """Items = the `name_lines` lines before each line matching price_rx.
    Lines that are neither part of an item nor a price are headings when
    they match heading_rx (or, without it, when they are short)."""
    items, section, started = [], "?", start_rx is None
    pending: list[str] = []
    for l in lines:
        if not started:
            started = bool(start_rx.search(l))
            continue
        if stop_rx and stop_rx.search(l):
            break
        if l in ("€", "Etichetta", "Prezzo", "Vino", "Produttore", "Annata"):
            continue
        m = price_rx.fullmatch(l)
        if m:
            if pending:
                items.append({"name": pending[-name_lines:], "price": m, "section": section})
            pending = []
            continue
        if heading_rx is not None and heading_rx.fullmatch(l):
            section, pending = l, []
            continue
        if heading_rx is None and pending and len(pending[-1]) < 40 and not re.search(r"\d", pending[-1]) \
                and len(pending) >= name_lines:
            section = pending[-1]
        pending.append(l)
    return items


def _split_by(mode: str, names: list[str]):
    """Returns fn(name) -> (wine, producer, guessed)."""
    if mode == "head":
        sp = ProducerSplitter(names)
        return lambda n: sp.split(n)
    if mode == "tail":
        from .region_centro_sud import _tail_producer
        return lambda n: (*_tail_producer(n), True)
    if mode == "last_comma":
        return lambda n: ((*[x.strip() for x in n.rsplit(",", 1)], False) if "," in n else (n, None, False))
    if mode == "last_dash":
        return lambda n: (*_last_sep(n, (" – ", " — ", " - ", "–", ",")), False)
    raise ValueError(mode)


def _rows_from_items(venue_id: str, items: list[dict], mode: str, price_group: str = "price",
                     skip_rx: re.Pattern | None = None) -> list[WineRow]:
    names = [it["name"][-1] for it in items]
    split = _split_by(mode, [_grapes_paren(n)[0] for n in names])
    rows = []
    for it in items:
        if _skip(it["section"]) or _is_glass(it["section"]) or (skip_rx and skip_rx.search(it["section"])):
            continue
        name = it["name"][-1]
        base, grapes = _grapes_paren(name)
        wine, producer, guessed = split(base)
        price = _price(it["price"].group(price_group))
        fmt = 1500 if re.search(r"(?i)\bmagnum\b", name) else None
        rows.append(_mk(venue_id, it["section"], wine, producer, " | ".join(it["name"]) + " | " + it["price"].group(0),
                        price, grapes=grapes, fmt=fmt, guessed=guessed))
    return rows


def x_ostaria_torre(venue_id: str, raw: bytes) -> list[WineRow]:
    """Ostaria alla Torre (Giussano): 'Wine Appellation Producer' / '€ 28',
    regions as headings; no vintages. Producer = words after the
    appellation (DOC/DOCG/IGT) or the tail of the name (flag producer_guess)."""
    lines = _html_lines(raw)
    items = _name_price_items(lines, re.compile(r"€\s*(?P<price>\d{1,4}(?:[.,]\d{2})?)"))
    rows = []
    for r in _rows_from_items(venue_id, items, "tail"):
        if (r.price_bottle or 0) < 10 or re.search(r"\([A-Z ]{4,}\)", r.raw):
            continue                                       # the by-the-glass list ('Prosecco Prapian (VENETO) € 6')
        m = re.match(r"^(?P<w>.*\b(?:DOCG?|IGT|IGP|DOP))\s+(?P<p>\S.*)$", r.raw.split(" | ")[0])
        if m:
            r.wine, r.producer = m.group("w"), m.group("p")
            r.flags = [f for f in r.flags if f not in ("producer_guess", "producer_missing")]
        rows.append(r)
    return rows


def x_centrale_pescara(venue_id: str, raw: bytes) -> list[WineRow]:
    """Enoteca Centrale (Pescara): 'Producer Wine 2018 (grapes)' / '47' under
    type headings; producer = repeated name prefix (ProducerSplitter)."""
    lines = _html_lines(raw)
    items = _name_price_items(lines, re.compile(r"(?P<price>\d{2,4}(?:[.,]\d{2})?)\s*€?"),
                              start_rx=re.compile(r"^VAI AL MENU$"),
                              stop_rx=re.compile(r"(?i)^(?:distillati|gin|rum|whisk\w*|amari|grappe|cocktail\w*|birr\w*)$"))
    return _rows_from_items(venue_id, items, "head")


def x_terra_scanno(venue_id: str, raw: bytes) -> list[WineRow]:
    """Ristorante Terra (Scanno): 'Wine …, Producer' or 'Wine – Producer' /
    '€ 50'. 'Vini alla Mescita' and 'Il Nostro Infernotto' are skipped (Paolo)."""
    lines = _html_lines(raw)
    items = _name_price_items(lines, re.compile(r"€\s*(?P<price>\d{1,4}(?:[.,]\d{2})?)"),
                              stop_rx=re.compile(r"(?i)^mescita$|^vini alla mescita$|infernotto"))
    return _rows_from_items(venue_id, items, "last_dash")


def x_ortensie_champagne(venue_id: str, raw: bytes) -> list[WineRow]:
    """Le Ortensie (Roccaraso), champagne & sparkling page (Italian version
    only): 'Name … Producer €130,00' (price inline or on the next line),
    'Cantina X' lines name the producer of the wines below. The repeated
    Bruno Paillard magnum line is kept once (Paolo)."""
    lines = _html_lines(raw)
    try:
        lines = lines[:lines.index("Riserva un tavolo")]
    except ValueError:
        pass
    entries, section, house, pending = [], "?", None, []
    price_rx = re.compile(r"^(?P<name>.*?)\s*€\s*(?P<price>\d{1,5}(?:[.,]\d{2})?)$")
    for l in lines:
        m = price_rx.match(l)
        if not m:
            if l.startswith("Cantina "):
                house, pending = l[8:].strip(), []
            elif re.fullmatch(r"(?i)franciacorta|trento doc|champagne|selezione|bollicine.*|spumanti.*", l):
                section, house, pending = l.title(), None, []
            else:
                pending.append(l)
            continue
        name = m.group("name") or " ".join(pending[-2:])
        pending = []
        if name:
            entries.append((section, house, name, m.group("price"), l))
    names = [re.sub(r"‘([^’]+)’", r"“\1”", re.sub(r"(?i)^champagne\s+", "", n)) for _, _, n, _, _ in entries]
    sp = ProducerSplitter(names)
    from .region_centro_sud import _tail_producer
    rows = []
    for (section, house, name, price, raw_line), core in zip(entries, names):
        fmt = 1500 if re.search(r"1,5\s*l", core) else None
        core = clean_space(re.sub(r"\(1,5\s*l\)", "", core))
        if house:
            wine, producer, guessed = core, house, False
        else:
            wine, producer, guessed = sp.split(core)
            if not producer:
                wine, producer = _tail_producer(core)
                guessed = True
        rows.append(_mk(venue_id, section, wine, producer, raw_line, _price(price), fmt=fmt, guessed=guessed))
    return _dedupe(rows)


ITALIAN_REGIONS = {"abruzzo", "marche", "molise", "puglia", "campania", "toscana", "piemonte", "veneto", "lombardia",
                   "sicilia", "sardegna", "umbria", "lazio", "calabria", "basilicata", "liguria", "friuli",
                   "friuli venezia giulia", "trentino", "alto adige", "trentino alto adige", "emilia romagna",
                   "valle d'aosta", "francia", "champagne", "estero", "italia", "germania", "austria", "spagna"}


def x_manetta(venue_id: str, raw: bytes) -> list[WineRow]:
    """Ristorante Manetta (Roseto degli Abruzzi): producer line, then its wines
    'Wine' / '€' / '25,00' ('60,00 / 30,00' = bottle / half bottle). Region
    and type headings in between. The 'Liquori' section (gin tonic, whisky,
    amari, grappe, passiti, Sauternes) is skipped as Paolo asks."""
    lines = _html_lines(raw)
    rows, section, producer, since = [], "?", None, []
    started = False
    for i, l in enumerate(lines):
        if not started:
            started = l.lower() in ("bollicine", "spumanti", "champagne", "vini bianchi", "bianchi") or (
                i + 2 < len(lines) and lines[i + 1] == "€" and re.fullmatch(r"[\d.,/ ]+", lines[i + 2]))
            if not started:
                continue
        if re.search(r"(?i)^liquori", l):
            section = "Liquori"
        if l == "€":
            continue
        if re.fullmatch(r"\d{1,4},\d{2}(?:\s*/\s*\d{1,4},\d{2})?", l):
            if since:
                wine = since[-1]
                extra = since[:-1]
                for x in extra:
                    if _k1(x) in ITALIAN_REGIONS or re.search(r"(?i)^(?:vini|bollicine|spumanti|rossi|bianchi|"
                                                                r"rosati|champagne|estero|liquori|dolci)", x):
                        section = x
                    else:
                        producer = x
                if not re.search(r"(?i)liquori", section):
                    prices = [_price(p) for p in l.split("/")]
                    rows.append(_mk(venue_id, section, wine, producer, " | ".join(since + [l]), prices[0]))
            since = []
            continue
        since.append(l)
    return rows


def x_ebrezza(venue_id: str, raw: bytes) -> list[WineRow]:
    """Ebrezza Bistrot (San Vito Chietino): 'Producer · Wine “Label”' /
    'Village · Appellation' / '€ 20'. The house wines (no '·') have no
    producer."""
    lines = _html_lines(raw)
    rows, section, block = [], "?", []
    for l in lines:
        m = re.fullmatch(r"€\s*(\d{1,4}(?:[.,]\d{2})?)", l)
        if not m:
            block.append(l)
            continue
        named = [x for x in block if " · " in x]
        heads = [x for x in block if " · " not in x]
        if named:
            first = named[0] if len(named) == 1 or block.index(named[0]) >= len(block) - 2 else named[-2]
            idx = block.index(first)
            for h in block[:idx]:
                if len(h) < 40:
                    section = h
            producer, _, wine = first.partition(" · ")
            place = block[idx + 1] if idx + 1 < len(block) else None
            rows.append(_mk(venue_id, section, wine, producer, " | ".join(block[idx:] + [l]), _price(m.group(1)),
                            region=place))
        elif heads and (_price(m.group(1)) or 0) >= 10:
            rows.append(_mk(venue_id, section, heads[-2] if len(heads) > 1 else heads[-1], None,
                            " | ".join(block + [l]), _price(m.group(1))))
        block = []
    return rows


def x_essenza(venue_id: str, raw: bytes) -> list[WineRow]:
    """Essenza Cucina di Mare (San Vito Chietino): '[Producer]' / '[Village ·
    Area]' / 'Wine 2024' / ['Novità'] / description / '25 €'; producer and
    village are printed once for several wines. Glasses, cocktails and
    non-alcoholic drinks ('Prima di iniziare') are skipped; wines suggested
    twice ('I vini consigliati da Filippo') are kept once."""
    lines = _html_lines(raw)
    rows, block, producer, region, section = [], [], None, None, "?"
    for l in lines:
        m = re.fullmatch(r"(\d{1,4}(?:[.,]\d{2})?)\s*€", l)
        if not m:
            if l != "Novità":
                block.append(l)
            continue
        b, block = block, []
        if len(b) < 2 or any(re.search(r"(?i)al calice|cocktail|analcolic", x) for x in b):
            continue
        rest = b[:-1]
        j = max((k for k, x in enumerate(rest[:-1]) if " · " in x or re.search(r"\([A-Z]{2}\)", x)), default=None)
        if j is not None:
            region = rest[j]
            if j >= 1:
                producer = rest[j - 1].split(" · ")[0]
                if j >= 2:
                    section = rest[j - 2]
            wine = rest[j + 1] if j + 1 < len(rest) else rest[-1]
        elif len(rest) >= 3:
            producer, region, wine = rest[-3], rest[-2], rest[-1]
            if len(rest) >= 4:
                section = rest[-4]
        else:
            wine = rest[-1]
            if len(rest) >= 2:
                section = rest[-2]
        if " · " in wine and producer is None:
            producer, _, wine = wine.partition(" · ")
        rows.append(_mk(venue_id, section, wine, producer, " | ".join(b + [l]), _price(m.group(1)), region=region))
    return _dedupe_wine(rows)


def _dedupe_wine(rows: list[WineRow]) -> list[WineRow]:
    seen, out = set(), []
    for r in rows:
        k = (r.wine.lower(), (r.producer or "").lower(), r.vintage, r.format_ml)
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


GENERIC_CAPS = {"CHAMPAGNE", "CREMANT", "TRENTO", "DOC", "DOCG", "ALTA", "LANGA", "ROSE’", "ROSE'", "ROSÉ", "BRUT",
                "FRANCIACORTA", "DE", "DI", "IGT", "SAGACITE'", "PURETE'SILEX", "ALTO", "ADIGE", "VENT", "BLANC",
                "NOIR", "PREMIER", "CRU", "EXTRA", "NATURE", "ZERO", "RISERVA", "MET.", "CLASS."}


def _caps_producer(name: str) -> tuple[str, str | None]:
    """'BELLAVISTA Franciacorta La Scala' -> ('Franciacorta La Scala', 'Bellavista'):
    the producer is the run of upper-case words that are not wine terms."""
    toks = name.split()
    runs, cur = [], []
    for i, t in enumerate(toks):
        if t.isupper() and len(t.strip(".’'")) > 1 and t not in GENERIC_CAPS:
            cur.append(i)
        else:
            if cur:
                runs.append(cur)
            cur = []
    if cur:
        runs.append(cur)
    if not runs:
        return name, None
    run = max(runs, key=len)
    prod = " ".join(toks[i] for i in run)
    wine = clean_space(" ".join(t for i, t in enumerate(toks) if i not in run).strip(" -"))
    return wine or name, prod.title()


def x_lanave(venue_id: str, raw: bytes) -> list[WineRow]:
    """La Nave 1950 (Francavilla al Mare), 'Enoteca' page: 'Wine' /
    'Lista € 18,00 - Enoteca € 15,00' in the first block (list price kept as
    the bottle price, the enoteca price as take-away: flag takeaway:<price>),
    then 'PRODUCER Wine' / '€ 50' under type headings."""
    lines = _html_lines(raw)
    price_rx = re.compile(r"(?:Lista\s*)?€\s*(?P<price>\d{1,4}(?:,\d{2})?)(?:\s*-\s*Enoteca\s*€\s*(?P<take>\d{1,4}(?:,\d{2})?))?")
    items = _name_price_items(lines, price_rx, start_rx=re.compile(r"^I nostri vini$"),
                              stop_rx=re.compile(r"^Contattaci$"), heading_rx=re.compile(r"[A-Z’' ]{4,}"))
    rows = []
    for it in items:
        name = it["name"][-1]
        wine, producer = _caps_producer(name)
        guessed = True
        if producer is None and " - " in name:
            wine, producer = _last_sep(name)
        m = it["price"]
        rows.append(_mk(venue_id, it["section"].title() if it["section"] != "?" else "Enoteca", wine, producer,
                        name + " | " + m.group(0), _price(m.group("price")), takeaway=_price(m.group("take")),
                        guessed=guessed))
    return rows


def x_ozvwines_fetch(list_url: str) -> bytes:
    """ozvwines WordPress plugin (Cottabo): the wine page fills itself from
    /wp-json/ozvwines/v1/wines?page=N&per_page=140 (public, no login)."""
    from urllib.parse import urlparse
    p = urlparse(list_url)
    api = f"{p.scheme}://{p.netloc}/wp-json/ozvwines/v1/wines"
    s = requests.Session()
    items, page, pages = [], 1, 1
    while page <= min(pages, 40):
        d = _pget(f"{api}?page={page}&per_page=140", s).json()
        items += d.get("items") or []
        pages = int(d.get("total_pages") or 1)
        page += 1
    return json.dumps({"items": items}, ensure_ascii=False).encode()


def x_ozvwines(venue_id: str, raw: bytes) -> list[WineRow]:
    """Cottabo (Lanciano): structured items (produttore, nome, annata, vitigno,
    origin path, type). The public feed carries no price (price_html is
    empty), so the source is labels_only."""
    rows = []
    for it in json.loads(raw).get("items", []):
        price = _price(re.sub(r"<[^>]+>", " ", it.get("price_html") or "")) if it.get("price_html") else None
        name = clean_space(it.get("nome") or it.get("title") or "")
        year = str(it.get("annata") or "")
        rows.append(_mk(venue_id, it.get("tipo_name") or "?", name, clean_space(it.get("produttore") or "") or None,
                        f'{it.get("produttore")} | {name} | {year} | {it.get("origin_path")} | {it.get("vitigno")}',
                        price, year=year, region=" / ".join(it.get("origin_levels") or []) or None,
                        grapes=it.get("vitigno") or None))
    return rows


def x_fontescura(venue_id: str, raw: bytes) -> list[WineRow]:
    """Borgo Fonte Scura (Silvi), wine part of the menu page: 'PRODUCER' /
    '(Village – Province)' / 'Wine' / 'appellation - grapes - 12.5 % vol.' /
    '24'; further wines of the same producer follow without the header."""
    lines = _html_lines(raw)
    try:
        lines = lines[max(i for i, l in enumerate(lines) if l.lower() == "carta vini") + 1:]
    except ValueError:
        return []
    rows, section, producer, block = [], "?", None, []
    for l in lines:
        if re.fullmatch(r"\d{1,4}", l):
            b, block = block, []
            if not b:
                continue
            k = max((i for i, x in enumerate(b) if re.fullmatch(r"\(.*\)", x)), default=None)
            if k is not None:
                if k >= 1:
                    producer = b[k - 1]
                    if k >= 2 and _upper(b[k - 2]):
                        section = b[k - 2]
                body = b[k + 1:]
            else:
                body = b
                if len(body) > 2 and _upper(body[0]):
                    section, body = body[0], body[1:]
            if not body:
                continue
            wine = body[0]
            desc = body[1] if len(body) > 1 else None
            if _skip(section, wine) or _is_glass(section):
                continue
            prod = producer.title() if producer and _upper(producer) else producer
            rows.append(_mk(venue_id, section.title() if _upper(section) else section, wine, prod,
                            " | ".join(b + [l]), _price(l), grapes=desc, year=None))
            continue
        block.append(l)
    return rows


def x_banco_torino(venue_id: str, raw: bytes) -> list[WineRow]:
    """Banco vini e alimenti (Turin), 'Carta dei vini' page: 'Producer Wine'
    / grapes / [vintage] / price. The opening 'Vini alla mescita' block (and
    its draught beer) is skipped; producer = repeated name prefix
    (ProducerSplitter, 'Champagne' prefix ignored)."""
    lines = _html_lines(raw)
    try:
        start = max(i for i, l in enumerate(lines) if re.search(r"(?i)birra alla spina", l))
        lines = lines[start + 3:]
    except ValueError:
        pass
    items, section, block = [], "?", []
    for l in lines:
        if re.fullmatch(r"(?i)cocktails?|food|cucina|spilucco|taglieri", l) and items:
            break
        if re.fullmatch(r"\d{1,4}", l) and not re.fullmatch(rf"{YEAR}", l):
            b, block = block, []
            if not b:
                continue
            year = next((x for x in b if re.fullmatch(rf"{YEAR}", x)), "")
            core = [x for x in b if x != year]
            if len(core) >= 3:
                section = core[-3]
            if len(core) >= 2:
                items.append((section, core[-2], core[-1], year, l, b))
            elif core:
                items.append((section, core[-1], None, year, l, b))
            continue
        if re.fullmatch(r"(?i)contatti|seguici.*|newsletter.*", l) and items:
            break
        block.append(l)
    names = [re.sub(r"(?i)^champagne\s*", "", n) for _, n, _, _, _, _ in items]
    sp = ProducerSplitter(names)
    rows = []
    for (section, name, grapes, year, price, b), core in zip(items, names):
        wine, producer, guessed = sp.split(core)
        if re.match(r"(?i)champagne", name):
            wine = "Champagne " + wine
        rows.append(_mk(venue_id, section.title(), wine, producer, " | ".join(b + [price]), _price(price),
                        year=year, grapes=grapes, guessed=guessed))
    return rows


# ==========================================================================
# Copenhagen (prices in DKK as printed; sources carry "currency": "DKK")
# ==========================================================================
DK_PRICE = r"(?:kr\.?\s*)?(?P<price>\d{1,3}(?:\.\d{3})+|\d{2,6})(?:,-|,00)?(?:\s*kr\.?)?"
DK_FMT = r"(?P<fmt>MAGNUM|MAG\.?|DB\.?\s?MG\.?|JEROBOAM|JERO\.?|HALV(?:\s?FL\.?)?|½\s?fl\.?|\d{3,4}\s?ml|\d{2}(?:,\d)?\s?cl|\d(?:[.,]\d)?\s?l(?:tr)?\.?)"
DK_LINE = re.compile(rf"^(?P<year>{YEAR}|NV|N\.V\.|MV)?\s*(?P<body>\S.*?)\s{{2,}}(?:{DK_FMT}\s+)?(?:(?P<glass>\d{{2,4}})\s{{2,}})?"
                     rf"{DK_PRICE}\s*(?:֎|\*)?$", re.I)
DK_SKIP = re.compile(r"(?i)glas\b|glass|by the glass|på glas|øl\b|beer|cider|cidre|mjød|mead|cocktail|sake|"
                     r"alkoholfri|non.?alc|alcohol.?free|low.?/?.?no|spirit|spiritus|brændevin|snaps|whisk|rom\b|gin\b|"
                     r"cognac|armagnac|calvados|grappa|drinks|juice|saft|sodavand|vand\b|water|kaffe|coffee|te\b|tea\b|"
                     r"wine pairing|vinmenu|pairing")
FORMATS_DK = {"magnum": 1500, "mag": 1500, "db": 3000, "jeroboam": 3000, "jero": 3000, "halv": 375, "½": 375}


def _dk_fmt(s: str | None) -> int | None:
    if not s:
        return None
    t = s.lower().replace(" ", "")
    for k, v in FORMATS_DK.items():
        if t.startswith(k):
            return v
    m = re.match(r"(\d{3,4})ml", t)
    if m:
        return int(m.group(1))
    m = re.match(r"(\d{2}(?:,\d)?)cl", t)
    if m:
        return int(float(m.group(1).replace(",", ".")) * 10)
    m = re.match(r"(\d(?:[.,]\d)?)l", t)
    if m:
        return int(float(m.group(1).replace(",", ".")) * 1000)
    return None


def _dk_split(body: str, roles: str) -> tuple[str, str | None, str | None, bool]:
    """-> (wine, producer, region, guessed) for one list line body."""
    cols = [c.strip() for c in re.split(r"\s{2,}", body) if c.strip()]
    if roles == "wine|producer|region":
        if len(cols) >= 3:
            return " ".join(cols[:-2]), cols[-2], cols[-1], False
        if len(cols) == 2:
            return cols[0], cols[1], None, False
    elif roles == "producer|wine|style":
        if len(cols) >= 3:
            return f"{' '.join(cols[1:-1])} {cols[-1]}", cols[0], None, False
        if len(cols) == 2:
            return cols[1], cols[0], None, False
    elif roles == "wine|producer":
        if len(cols) >= 2:
            return " ".join(cols[:-1]), cols[-1], None, False
    elif roles == "dash":
        region = cols[-1] if len(cols) >= 2 else None
        main = " ".join(cols[:-1]) if len(cols) >= 2 else cols[0]
        wine, producer = _last_sep(main, (" — ", "— ", " – ", " - "))
        return wine, producer, region, False
    # 'comma': 'Producer "Label", Wine, Region' (or 'Appellation, Domaine X')
    text = " ".join(cols)
    parts = [p.strip() for p in re.split(r",\s+(?![^\"“”]*[\"”])", text) if p.strip()]
    house = re.compile(r"(?i)^(?:domaine|dom\.|château|chateau|ch\.|weingut|bodegas?|cantina|tenuta|maison|clos|"
                       r"azienda|podere|fattoria|castello|quinta|cave|famille|champagne)\b")
    if len(parts) >= 2 and not house.match(parts[0]) and (house.match(parts[1]) or (
            _wine_side_score(parts[0]) > 0 and _wine_side_score(re.split(r"[\"“]", parts[1])[0]) == 0
            and not re.search(r"[\"“]", parts[0]))):
        parts[0], parts[1] = parts[1], parts[0]
    head = parts[0]
    q = re.search(r"[\"“][^\"”]+[\"”]", head)
    producer = _tidy(head[:q.start()]) if q and q.start() > 0 else head
    label = head[q.start():] if q and q.start() > 0 else ""
    middle = parts[1:-1] if len(parts) > 2 else parts[1:]
    region = parts[-1] if len(parts) > 2 else None
    wine = clean_space(" ".join([label] + middle)) or (parts[1] if len(parts) > 1 else head)
    if len(parts) == 2 and not label and _wine_side_score(parts[1]) == 0 and len(parts[1].split()) <= 3:
        region = None
    return wine, producer, region, False


def _dk_engine(venue_id: str, raw: bytes, roles: str, first: int | None = None, skip_rx: re.Pattern = DK_SKIP,
               layout=True, stop_rx: re.Pattern | None = None) -> list[WineRow]:
    rows, section = [], "?"
    for line in _pdf_lines(raw, first, layout=layout):
        s = line.strip()
        if not s or re.fullmatch(r"\d{1,3}|Page \d+|p\. ?\d+(-\d+)?", s):
            continue
        if stop_rx and stop_rx.search(s):
            break
        m = DK_LINE.match(s)
        if not m or re.search(r"\bp\.\s?\d+(?:-\d+)?$", s) or len(m.group("body")) < 3:
            if len(s) < 60 and not re.search(r"\d{3}", s) and (_upper(s) or len(line) - len(line.lstrip()) > 8):
                section = clean_space(s)
            continue
        if skip_rx.search(section):
            continue
        wine, producer, region, guessed = _dk_split(m.group("body"), roles)
        fmt = _dk_fmt(m.group("fmt"))
        fm = re.search(r"\((\d(?:[.,]\d)?)\s*l\.?\)|\bmagnum\b", wine, re.I)
        if fm and not fmt:
            fmt = 1500 if fm.group(0).lower() == "magnum" else int(float(fm.group(1).replace(",", ".")) * 1000)
            wine = clean_space(wine[:fm.start()] + wine[fm.end():])
        price = _price(m.group("price"))
        y = m.group("year")
        rows.append(_mk(venue_id, section.title() if _upper(section) else section, wine, producer, s, price,
                        year=y if y and re.fullmatch(rf"{YEAR}", y) else "", region=region,
                        glass=_price(m.group("glass")) if m.group("glass") else None, fmt=fmt, guessed=guessed))
    return rows


def x_dk_frank(venue_id: str, raw: bytes) -> list[WineRow]:
    """Restaurant Frank: '2018 Wine (1,5 l.)   Producer   Appellation   1425'.
    The by-the-glass page (with beers, cocktails, non-alcoholic) is skipped."""
    return _dk_engine(venue_id, raw, "wine|producer|region")


def x_dk_salon(venue_id: str, raw: bytes) -> list[WineRow]:
    """Salon: 'NV Producer   "Cuvée"   Brut   1.250' (style column; 'MG' after
    the cuvée = magnum); glasses skipped."""
    rows = _dk_engine(venue_id, raw, "producer|wine|style")
    for r in rows:
        if re.search(r"\bMG\b", r.wine):
            r.wine, r.format_ml = clean_space(re.sub(r"\bMG\b", "", r.wine)), 1500
        if r.producer is None and r.wine and not r.wine.startswith(('"', "“")):
            r.producer, r.wine = r.wine, "?"
            r.flags = [f for f in r.flags if f != "producer_missing"]
    return rows


def x_dk_wine_producer(venue_id: str, raw: bytes) -> list[WineRow]:
    """'2022 Wine, Appellation   Producer   1895' (Bistro Boheme, Kanalen)."""
    return _dk_engine(venue_id, raw, "wine|producer")


def x_dk_boheme(venue_id: str, raw: bytes) -> list[WineRow]:
    """Bistro Boheme: page 1 'Vin på glas' is skipped (Paolo), then 'year
    Wine   Producer   price'."""
    return _dk_engine(venue_id, raw, "wine|producer", first=2)


def x_dk_barr(venue_id: str, raw: bytes) -> list[WineRow]:
    """Barr: '2024  Wine — Producer   Region   650' with grapes below; beers,
    ciders and mead are skipped (Paolo)."""
    return _dk_engine(venue_id, raw, "dash")


def x_dk_comma(venue_id: str, raw: bytes) -> list[WineRow]:
    """'2023  Producer, Wine "Label", Region   [glass]   price' (MASH, Levi,
    Fiskebar, LAGO...): glasses, sake, spirits, beer, non-alcoholic skipped;
    with two prices the last (bottle) one is kept."""
    return _dk_engine(venue_id, raw, "comma")


def x_dk_fiskebar(venue_id: str, raw: bytes) -> list[WineRow]:
    """Kødbyens Fiskebar: 'Producer // Village, Region' headers, then
    '2019 Wine   1000 ֎' lines (grapes below); single wines are
    '2019 Wine, Producer   1100'. ֎ = no added sulphites (kept)."""
    rows, section, producer = [], "?", None
    for line in _pdf_lines(raw):
        s = line.strip()
        if not s:
            continue
        if " // " in s and not re.search(r"\s\d{3,}\s*(?:֎)?$", s):
            producer = s.split(" // ")[0].strip()
            continue
        m = DK_LINE.match(s)
        if not m or not m.group("year") and not re.match(r"(?i)nv\b", s):
            if len(s) < 60 and _upper(s) and not re.search(r"\d{3}", s):
                section, producer = s.title(), None
            continue
        if DK_SKIP.search(section):
            continue
        body = m.group("body")
        wine, prod = body, producer
        if ", " in body:
            wine, prod = [x.strip() for x in body.rsplit(", ", 1)]
        y = m.group("year")
        rows.append(_mk(venue_id, section, wine, prod, s, _price(m.group("price")),
                        year=y if y and re.fullmatch(rf"{YEAR}", y) else "", fmt=_dk_fmt(m.group("fmt"))))
    return rows


RVIN_LINE = re.compile(rf"^(?P<prod>\S.*?)?\s{{2,}}(?P<year>{YEAR}|NV)\s+(?P<wine>\S.*?)\s{{2,}}(?:(?P<fmt>\d(?:[.,]\d)?\s?L|MAGNUM)\s+)?"
                       r"(?:(?P<glass>\d{2,3})\s{2,})?(?P<price>\d{1,2}\s\d{3}|\d{2,4})$")


def x_dk_rvinbar(venue_id: str, raw: bytes) -> list[WineRow]:
    """R Vinbar: 'Producer   2023   Wine   [glass]   1 095' with the producer
    only on its first wine; 'Country · Region' headings. The by-the-glass
    pages are skipped (Paolo); wines also poured by the glass keep their
    bottle price."""
    rows, section, producer = [], "?", None
    for line in _pdf_lines(raw):
        s = line.rstrip()
        if not s.strip():
            continue
        m = RVIN_LINE.match(s if s[:1] != " " else "x" + s[1:]) if False else RVIN_LINE.match(s)
        if not m:
            t = s.strip()
            if " · " in t and not re.search(r"\s\d{1,3}$", t):
                section = t
            elif re.search(r"(?i)by the glass|glas\b|glass", t) and len(t) < 40:
                section = t
            elif re.fullmatch(r"\(.*\)", t) and producer:
                producer = f"{producer} {t}"
            continue
        if m.group("prod") and m.group("prod").strip():
            producer = m.group("prod").strip()
        if _is_glass(section) or DK_SKIP.search(section):
            continue
        rows.append(_mk(venue_id, section, m.group("wine"), producer, clean_space(s),
                        _price(m.group("price").replace(" ", "")), year=m.group("year"),
                        fmt=_dk_fmt(m.group("fmt")), region=section.split(" · ")[-1] if " · " in section else None))
    return rows


LAGO_LINE = re.compile(rf"^(?P<year>{YEAR}|NV)?\s*(?P<body>\S.*?)\s{{2,}}(?P<area>\S.*?)\s{{2,}}(?P<country>\S.*?)\s{{2,}}"
                       r"(?P<price>\d{3,5})(?:\s+(?P<glass>\d{2,3}))?$")


def x_dk_lago(venue_id: str, raw: bytes) -> list[WineRow]:
    """LAGO (Norrlyst): 'year  Producer "Label" Grape   area   country   bottle  [glass]'.
    Alcohol-free wines and the orange wine without a producer are skipped
    (Paolo). Producer = text before the quoted label or the comma."""
    lines = _pdf_lines(raw)
    rows, section = [], "?"
    for i, line in enumerate(lines):
        s = line.strip()
        if not s:
            continue
        m = LAGO_LINE.match(s)
        if m and not m.group("body").strip() and i:
            pass
        if not m:
            if re.fullmatch(r"(?i)bobler|orange|rosé|hvid|rød|dessert|sød|.*vin\w*", s) and len(s) < 30:
                section = s
            continue
        body = m.group("body")
        if re.fullmatch(rf"{YEAR}", body) or len(body) < 3:
            continue
        if re.search(r"(?i)alkoholfri|alcohol.?free", body):
            continue
        q = re.search(r"[\"“”][^\"“”]+[\"“”]", body)
        if "," in body.split("“")[0].split('"')[0]:
            producer, wine = [x.strip() for x in body.split(",", 1)]
        elif q and q.start() > 0:
            producer, wine = body[:q.start()].strip(), body[q.start():].strip()
        elif q:
            continue                                   # no producer ('“Oh my orange” …')
        else:
            producer, wine = body, body
        y = m.group("year")
        rows.append(_mk(venue_id, section.title(), wine, producer, s, _price(m.group("price")),
                        year=y if y and y != "NV" else "", glass=_price(m.group("glass")),
                        region=f'{m.group("area")}, {m.group("country")}', guessed=not q and "," not in body))
    return rows


def x_dk_pirlo(venue_id: str, raw: bytes) -> list[WineRow]:
    """Pirlo, pdftotext -raw: 'YEAR WINE PRODUCER [ØKO] REGION 1450,-' in upper
    case with no separators. The region is the last word(s) (known list),
    the producer is the longest word run repeated at the end of several
    lines, else the last two words (flag producer_guess). Glasses and the
    'Drinks & Grappa' page are skipped (Paolo)."""
    regions = sorted({"PIEMONTE", "VENETO", "TOSCANA", "UMBRIA", "PUGLIA", "SICILIA", "MARCHE", "LAZIO", "CAMPANIA",
                      "SARDEGNA", "ABRUZZO", "FRIULI", "LOMBARDIA", "TRENTINO", "ALTO ADIGE", "EMILIA-ROMAGNA",
                      "EMILIA ROMAGNA", "LIGURIA", "CALABRIA", "BASILICATA", "VALLE D'AOSTA", "MOLISE"}, key=len, reverse=True)
    items, section, sub, stop = [], "?", None, False
    for line in _pdf_text(raw, "raw").splitlines():
        s = clean_space(line)
        if not s:
            continue
        if re.search(r"(?i)drinks|grappa|glas\b|by the glass", s) and not re.search(r"\d{3}", s):
            stop = True
            continue
        m = re.match(rf"^(?P<year>{YEAR}|NV)\s+(?P<body>.+?)\s+(?P<price>\d{{3,5}}),-$", s)
        if not m:
            if _upper(s) and len(s) < 40 and not re.search(r"\d", s):
                if " - " in s:
                    section, stop = s.title(), False
                else:
                    sub = s.title()
            continue
        if stop:
            continue
        body = re.sub(r"\s+(?:ØKO|NATUR|BIO)\b", "", m.group("body"))
        region = next((r for r in regions if body.endswith(" " + r)), None)
        if region:
            body = body[:-len(region)].strip()
        items.append((section, sub, m.group("year"), body, region, m.group("price"), s))
    from collections import Counter
    suf = Counter()
    for *_, body, _, _, _ in items:
        t = body.split()
        for n in (1, 2, 3, 4):
            if len(t) > n:
                suf[" ".join(t[-n:])] += 1
    rows = []
    for section, sub, year, body, region, price, raw_line in items:
        t = body.split()
        prod, guessed = None, True
        for n in (4, 3, 2, 1):
            if len(t) > n and suf[" ".join(t[-n:])] >= 2 and not _wine_side_score(" ".join(t[-n:])):
                prod, guessed = " ".join(t[-n:]), False
                break
        if prod is None:
            prod = " ".join(t[-2:]) if len(t) > 3 else t[-1]
        wine = " ".join(t[:len(t) - len(prod.split())]) or body
        rows.append(_mk(venue_id, section, wine.title(), prod.title(), raw_line, _price(price), year=year,
                        region=(region or sub or "").title() or None,
                        fmt=1500 if "magnum" in section.lower() else None, guessed=guessed))
    return rows


def x_dk_montergade(venue_id: str, raw: bytes) -> list[WineRow]:
    """Møntergade: per wine 'vintage' / 'Producer - "Cuvée" Style [MG|6L]' /
    'Village, Region' / 'DKK 1,350'. Disgorgement dates in brackets are
    ignored (Paolo). Names without ' - ' get the producer from the repeated
    name prefix (ProducerSplitter)."""
    lines = _html_lines(raw)
    items, section = [], "?"
    for i, l in enumerate(lines):
        m = re.fullmatch(r"DKK\s*(?P<price>[\d.,]+)", l)
        if not m or i < 2:
            continue
        name, place = lines[i - 2], lines[i - 1]
        year = lines[i - 3] if i >= 3 and re.fullmatch(rf"{YEAR}|NV|MV", lines[i - 3]) else ""
        if re.fullmatch(rf"{YEAR}|NV|MV", name):                 # no place line
            name, place, year = place, None, name
        items.append((name, place, year, m.group("price"), " | ".join(lines[max(0, i - 3):i + 1])))
    sp = ProducerSplitter([n for n, *_ in items if " - " not in n])
    del section
    rows = []
    for name, place, year, price, raw_line in items:
        section = "Champagne" if re.search(r"(?i)champagne|montagne de reims|côte des blancs|vallée de la marne|"
                                           r"\bMdR\b|\bCdB\b|\bVdM\b|aube|côte des bar", place or "") else "?"
        name = clean_space(re.sub(r"\((?:[^()]*\d{4}[^()]*|d[ée]g[^()]*)\)", " ", name))
        fmt = None
        fm = re.search(r"\s(MG|MAGNUM|(\d(?:[.,]\d)?)\s?L)\b", name, re.I)
        if fm:
            fmt = 1500 if fm.group(1).upper() in ("MG", "MAGNUM") else int(float(fm.group(2).replace(",", ".")) * 1000)
            name = clean_space(name[:fm.start()] + name[fm.end():])
        if " - " in name:
            producer, wine = _first_sep(name, (" - ",))
            guessed = False
        else:
            wine, producer, guessed = sp.split(name)
            if not producer or _wine_side_score(wine) == 0:
                wine, producer, guessed = name, name, True      # 'Hacienda Monasterio', 'Comte Armand'
        rows.append(_mk(venue_id, section, wine, producer, raw_line, _price(price.replace(",", "")),
                        year=year if re.fullmatch(rf"{YEAR}", year or "") else "", region=place, fmt=fmt,
                        guessed=guessed))
    return rows


def x_dk_pluto(venue_id: str, raw: bytes) -> list[WineRow]:
    """Restaurant Pluto: 'Year Wine - [Cuvée -] Producer - Region' / 'price',
    bottle list from the 'BOTTLES' heading on ('By the Glass' and 'Wine
    Pairing' before it are skipped, as Paolo asks)."""
    lines = _html_lines(raw)
    items = _name_price_items(lines, re.compile(r"(?P<price>\d{2,5})"), start_rx=re.compile(r"^BOTTLES$"),
                              heading_rx=re.compile(r"(?i)bubbles|white|orange|ros[ée]|red|sweet|fortified|"
                                                    r"magnum.*|large formats?|champagne|dessert"))
    rows = []
    for it in items:
        name = it["name"][-1]
        ym = re.match(rf"^(?P<y>{YEAR}|N\.?V\.?)\s+(?P<rest>.*)$", name)
        year, rest = (ym.group("y"), ym.group("rest")) if ym else ("", name)
        parts = [p.strip() for p in rest.split(" - ") if p.strip()]
        if len(parts) >= 3:
            wine, producer, region = " - ".join(parts[:-2]), parts[-2], parts[-1]
        elif len(parts) == 2:
            wine, producer, region = parts[0], parts[1], None
        else:
            wine, producer, region = rest, None, None
        if _skip(it["section"]) or _is_glass(it["section"]):
            continue
        rows.append(_mk(venue_id, it["section"], wine, producer, name + " | " + it["price"].group(0),
                        _price(it["price"].group("price")), year=year if YEAR_RX.fullmatch(year or "") else "",
                        region=region))
    return rows


def x_dk_troiscochons(venue_id: str, raw: bytes) -> list[WineRow]:
    """Les Trois Cochons (Cofoco): 'Wine & Beverages' part of the restaurant
    page, '2023 Appellation, Cuvée, Producer' / '135/650,-' (glass/bottle:
    the bottle price is kept, Paolo). Beer and cocktails at the end are
    skipped. The producer is the last comma part (flag producer_guess)."""
    lines = _html_lines(raw)
    items = _name_price_items(lines, re.compile(r"(?:(?P<glass>\d{2,3})/)?(?P<price>\d{3,5}),-"),
                              start_rx=re.compile(r"^Wine & Beverages$"),
                              stop_rx=re.compile(r"(?i)^(?:beer|øl|cocktails?|drinks|spirits|soft drinks)$"),
                              heading_rx=re.compile(r"(?i)bottle|cr[ée]mant.*|blanc|rose.*|red wine|white wine|"
                                                    r"dessert wine|[A-ZÀ-Ü][\w/ -]{2,25}"))
    regions = {"californie", "california", "orange", "rosé", "brut", "blanc de blancs"}
    rows = []
    for it in items:
        name = it["name"][-1]
        ym = re.match(rf"^(?P<y>{YEAR}|NV)\s+(?P<rest>.*)$", name)
        year, rest = (ym.group("y"), ym.group("rest")) if ym else ("", name)
        parts = [p.strip() for p in rest.strip(", ").split(",") if p.strip()]
        fmt = None
        if any(p.lower() == "magnum" for p in parts):
            fmt, parts = 1500, [p for p in parts if p.lower() != "magnum"]
        producer = None
        if len(parts) >= 2:
            k = len(parts) - 1
            while k > 0 and (_k1(parts[k]) in regions or _wine_side_score(parts[k]) > 0 and len(parts[k].split()) <= 2):
                k -= 1
            producer = parts[k] if k > 0 else None
            wine = ", ".join(p for i, p in enumerate(parts) if i != k) if producer else rest
        else:
            wine = rest
        rows.append(_mk(venue_id, it["section"], wine, producer, name + " | " + it["price"].group(0),
                        _price(it["price"].group("price")), glass=_price(it["price"].group("glass")),
                        year=year if YEAR_RX.fullmatch(year or "") else "", fmt=fmt, guessed=True))
    return rows


def x_loegismose_fetch(list_url: str) -> bytes:
    """Løgismose web shop (Next.js): every page of the wine category,
    keeping only the product list embedded in __NEXT_DATA__."""
    from urllib.parse import urlencode
    s = requests.Session()
    products, page, pages = [], 1, 1
    while page <= min(pages, 150):
        url = f"{list_url.split('?')[0]}?{urlencode({'page': page})}"
        html = _pget(url, s).text
        m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
        if not m:
            raise Blocked(f"no product data at {url}")
        ip = json.loads(m.group(1))["props"]["pageProps"]["initialProducts"][0]
        pages = int(ip.get("TotalProductPages") or 1)
        products += ip.get("Products") or []
        page += 1
    return json.dumps({"products": products}, ensure_ascii=False).encode()


def x_loegismose(venue_id: str, raw: bytes) -> list[WineRow]:
    """Løgismose: structured product data (brand = producer, name, vintage,
    country/region, grapes, list price 'CurrentPrice' = the price for
    non-members, Paolo). Tasting boxes, bag-in-box, gift boxes and spirits
    are skipped."""
    rows = []
    for p in json.loads(raw).get("products", []):
        dl = p.get("DatalayerViewItem") or {}
        name = clean_space(p.get("Name") or dl.get("item_name") or "")
        short = p.get("ShortDescription") or ""
        cat = f'{dl.get("item_category")} {dl.get("item_category2")}'
        if (dl.get("item_category") or "Vin") != "Vin" or re.search(
                r"(?i)smagekas|kasse|bag.?in.?box|\bbib\b|gave|æske|pakke|spiritus|likør|smagning|event", cat + " " + name + " " + short):
            continue
        price = _price((p.get("Pricing") or {}).get("CurrentPrice") or "") or dl.get("price")
        fm = re.search(r"(\d(?:,\d+)?)\s*l\b", short)
        fmt = int(round(float(fm.group(1).replace(",", ".")) * 1000)) if fm else None
        if fmt and fmt >= 2250 and re.search(r"(?i)box", name + short):
            continue
        year = str(dl.get("vintage") or "")
        rows.append(_mk(venue_id, dl.get("item_category2") or "?", name, dl.get("item_brand"),
                        f'{name} | {short} | {dl.get("item_brand")} | {(p.get("Pricing") or {}).get("CurrentPrice")}',
                        float(price) if price else None, year=year,
                        region=", ".join(x for x in (dl.get("land"), dl.get("region")) if x) or None,
                        grapes=", ".join(dl.get("drue") or []) or None, fmt=fmt if fmt and 180 <= fmt <= 18000 else None))
    return rows


def x_champagnekaelderen(venue_id: str, raw: bytes) -> list[WineRow]:
    """Champagnekælderen (WooCommerce Store API, fetcher woo_store): bottles in
    'Alle champagner' / 'Flasker' only; tastings, events, gifts, calendars,
    subscriptions and multi-packs are skipped (Paolo). Titles are
    'Maison, Cuvée, Base 2022[, Magnum]': the maison is the producer and a
    'Base' year is not a vintage."""
    rows = []
    for p in json.loads(raw).get("products", []):
        cats = " | ".join(p.get("categories") or [])
        name = clean_space(p.get("name") or "")
        if not re.search(r"Alle champagner|Flasker", cats) or re.search(
                r"(?i)smagning|event|gave|kalender|abonnement|\b\d+\s*stk\.|middag|kursus|billet", name + " " + cats):
            continue
        parts = [x.strip() for x in name.split(",") if x.strip()]
        producer = parts[0] if len(parts) > 1 else None
        rest = parts[1:] if len(parts) > 1 else parts
        fmt = None
        keep = []
        for x in rest:
            if re.fullmatch(r"(?i)magnum", x):
                fmt = 1500
            elif re.fullmatch(r"(?i)(\d{2})\s*cl", x):
                fmt = int(re.match(r"(\d{2})", x).group(1)) * 10
            elif re.fullmatch(r"(?i)jeroboam", x):
                fmt = 3000
            else:
                keep.append(x)
        wine = ", ".join(keep) or name
        base = re.search(rf"(?i)base\s*({YEAR})", wine)
        year = "-" if base else (YEAR_RX.search(wine).group(0) if YEAR_RX.search(wine) else "")
        price = int(p["price"]) / 10 ** int(p.get("minor") or 2) if p.get("price") else None
        r = _mk(venue_id, "Champagne", wine, producer, f'{name} | {cats[:120]} | {price}', price, year=year, fmt=fmt)
        if not p.get("in_stock"):
            r.flags.append("sold_out")
        rows.append(r)
    return rows


SYD_WINE_TYPES = re.compile(r"(?i)rødvin|hvidvin|mousserende|orangevin|rosé|rosevin|portvin|dessertvin|champagne|"
                            r"sødvin|hedvin|sherry|natur")


def x_sydhavnen(venue_id: str, raw: bytes) -> list[WineRow]:
    """Sydhavnens Vinbar & Vinbutik (Shopify, fetcher shopify): wine product
    types only; gift cards, tastings, beer, soft drinks, food and titles
    without a producer (vendor = the shop itself) are skipped (Paolo).
    vendor = producer; the title repeats it, so it is removed from the name."""
    from .shops import _shopify_products
    rows = []
    for p in _shopify_products(raw):
        typ = p.get("type") or ""
        title = clean_space(p.get("title") or "")
        vendor = clean_space(p.get("vendor") or "")
        if not SYD_WINE_TYPES.search(typ) or re.search(r"(?i)alkoholfri|non.?alc|gavekort|smagning|event", typ + title):
            continue
        if not vendor or re.search(r"(?i)sydhavnens", vendor):
            continue
        prices = [float(v["price"]) for v in p.get("variants") or [] if v.get("price")]
        wine = clean_space(re.sub(re.escape(vendor), " ", title, flags=re.I)).strip(" ,–-")
        r = _mk(venue_id, typ, wine or title, vendor, f"{title} | {vendor} | {typ} | {prices[:1]}",
                min(prices) if prices else None, year=(YEAR_RX.search(title).group(0) if YEAR_RX.search(title) else ""))
        if not any(v.get("available") for v in p.get("variants") or []):
            r.flags.append("sold_out")
        rows.append(r)
    return rows


# ==========================================================================
# Corrected entry for an existing source (sources_extra_updates.json)
# ==========================================================================
def x_verso_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Enoteca Verso (Rome), 'Carta dei vini' PDF: 'Wine 2018 [MAGNUM 1,5 LITRO]
    € 165' then '(grapes) – Producer' on the next line (sometimes the wine
    name wraps first). Section titles are letter-spaced ('Vi ni bi anc hi')."""
    lines = _pdf_lines(raw)
    rows, section, region, pending = [], "?", None, None
    for i, line in enumerate(lines):
        s = clean_space(line)
        if not s or re.fullmatch(r"pag\. \d+", s):
            continue
        m = re.match(r"^(?P<wine>.*?)\s*€\s*(?P<price>\d{1,5}(?:[.,]\d{2})?)$", s)
        if m:
            wine = clean_space(((pending + " ") if pending else "") + m.group("wine"))
            pending = None
            producer, grapes = None, None
            for nxt in lines[i + 1:i + 3]:
                n = clean_space(nxt)
                if not n:
                    continue
                pm = re.match(r"^(?:\((?P<g>[^)]*)\))?\s*[–-]\s*(?P<p>.+)$", n) or re.match(
                    r"^\((?P<g>[^)]*)\)\s*[–-]?\s*(?P<p>.*)$", n)
                if pm:
                    producer, grapes = pm.group("p").strip() or None, pm.group("g")
                break
            fmt = None
            fm = re.search(r"(?i)(DOPPIA\s+)?MAGNUM\s*(?:\d(?:,\d)?\s*LITR[OI])?|\b(\d(?:,\d)?)\s*LITR[OI]\b", wine)
            if fm:
                fmt = 3000 if fm.group(1) else (1500 if "MAGNUM" in fm.group(0).upper() else
                                                int(float(fm.group(2).replace(",", ".")) * 1000))
                wine = clean_space(wine[:fm.start()] + wine[fm.end():])
            if _skip(section) or _is_glass(section):
                continue
            rows.append(_mk(venue_id, section, wine, producer, s, _price(m.group("price")), region=region,
                            grapes=grapes, fmt=fmt))
            continue
        if re.match(r"^\(.*\)\s*[–-]", s) or re.match(r"^[–-]\s*\S", s):
            continue                                          # producer line (already used)
        if re.fullmatch(r"(?:\S{1,3} )+\S{1,3}", s) and len(s) < 40:
            section = s.replace(" ", "").title()               # letter-spaced title
            continue
        if re.fullmatch(r"(?i)vini (?:rossi|bianchi|rosati|orange|macerati|dolci.*)|bollicine|champagne|grandi formati", s):
            section = s.title()
            continue
        if i + 1 < len(lines) and re.search(r"€\s*\d", lines[i + 1]) and not re.search(r"\d{2}\s*$", s) and len(s) < 70 \
                and not s.startswith("•"):
            pending = s                                       # wine name wrapped above its price line
            continue
        if len(s) < 80 and not re.search(r"\d", s):
            region = s.lstrip("• ")
    return rows


# ==========================================================================
# Producer-heading PDFs (Grand Hotel Tremezzo, QC Terme Bagni Nuovi)
# ==========================================================================
def _producer_heading_pdf(venue_id: str, raw: bytes, item_rx: re.Pattern) -> list[WineRow]:
    """'PRODUCER' (upper case, alone) then its wines; an upper-case line that
    is not followed by a wine is a section (type, region or zone)."""
    lines = [l for l in _pdf_lines(raw)]
    nonblank = [l for l in lines if l.strip()]
    rows, section, sub, producer = [], "?", None, None
    for i, line in enumerate(nonblank):
        s = line.strip()
        m = item_rx.match(s)
        if m:
            if _skip(section, sub) or _is_glass(section) or re.search(r"(?i)calice|glass", sub or ""):
                continue
            g = m.groupdict()
            fmt = 375 if re.search(r"(?i)mezz|half", section + " " + (sub or "")) else (
                1500 if re.search(r"(?i)magnum", section + " " + (sub or "") + s) else None)
            wine, prod = g["wine"], producer
            if prod is None and "," in wine:                 # 'Meo Camuzet, Morey St Denis'
                prod, wine = [x.strip() for x in wine.split(",", 1)]
            rows.append(_mk(venue_id, section, wine, prod, s, _price(g["price"]),
                            year=g.get("year") or "", grapes=g.get("grape"), region=sub, fmt=fmt))
            continue
        if _upper(s) and len(s) < 60 and not re.search(r"\d{2}", s):
            nxt = nonblank[i + 1].strip() if i + 1 < len(nonblank) else ""
            if item_rx.match(nxt):
                producer = s.title() if len(s) > 3 else s
            else:
                head = re.split(r"\s+-\s+", s)[0]
                if re.search(r"(?i)spumant|champagne|bianch|ross|rosat|dolc|passit|mezz|magnum|birr|calic|bollic|"
                             r"vini|white|red|sparkling|sweet|beer|orange", s):
                    section, sub = head.title(), None
                else:
                    sub = head.title()
                producer = None
    return rows


TREMEZZO_ITEM = re.compile(rf"^(?P<wine>\S.*?)\s{{2,}}(?P<year>{YEAR}|n\.\s?v\.?|s\.\s?a\.?)\s+€\s*(?P<price>\d{{2,5}})$", re.I)
QC_ITEM = re.compile(r"^(?P<wine>\S.*?)\s{2,}(?P<grape>\S.*?)\s{2,}(?P<price>\d{2,4})\s*€$")


def x_tremezzo_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """La Terrazza Gualtiero Marchesi (Grand Hotel Tremezzo): 'PRODUCER' then
    'Wine  2016  €  450' with grapes below; regions as 'LOMBARDIA - Lombardy'.
    Glass pages skipped (Paolo)."""
    return _producer_heading_pdf(venue_id, raw, TREMEZZO_ITEM)


def x_qcterme_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Salone dei Balli (QC Terme Bagni Nuovi): 'PRODUCER' then 'Wine  Grape  60 €'
    (no vintages); zone pages open with a paragraph. Beers skipped."""
    return _producer_heading_pdf(venue_id, raw, QC_ITEM)


# ==========================================================================
# Registries (keys are prefixed x_ so they never clash with other modules)
# ==========================================================================
REGION_IMPORTERS = {
    # Rome
    "x_rinaldi_pdfs": x_rinaldi_pdfs,
    "x_retrobottega_pdf": x_retrobottega_pdf,
    "x_mirabelle_html": x_mirabelle_html,
    "x_anima_pdf": x_anima_pdf,
    "x_roscioli_pdf": x_roscioli_pdf,
    "x_delfrate_pdf": x_delfrate_pdf,
    "x_pierluigi_pdf": x_pierluigi_pdf,
    "x_verso_pdf": x_verso_pdf,
    # Milan / Giacomo group
    "x_radrizzani_pdfs": x_radrizzani_pdfs,
    "x_giacomo_pdf": x_giacomo_pdf,
    # Lombardy
    "x_pioda_pdf": x_pioda_pdf,
    "x_crotasc_pdf": x_crotasc_pdf,
    "x_valtellina_pdf": x_valtellina_pdf,
    "x_carne_spirito": x_carne_spirito,
    "x_ostaria_torre": x_ostaria_torre,
    "x_mosto_pdf": x_mosto_pdf,
    "x_tremezzo_pdf": x_tremezzo_pdf,
    "x_qcterme_pdf": x_qcterme_pdf,
    # Turin
    "x_banco_torino": x_banco_torino,
    # Tuscany, Florence
    "x_monteverdi_pdf": x_monteverdi_pdf,
    "x_borgo_sp_pdf": x_borgo_sp_pdf,
    "x_belmond_pdf": x_belmond_pdf,
    # Bologna, Bari, Pescara, Abruzzo
    "x_carracci_pdf": x_carracci_pdf,
    "x_biancofiore_pdf": x_biancofiore_pdf,
    "x_taverna58_pdf": x_taverna58_pdf,
    "x_centrale_pescara": x_centrale_pescara,
    "x_lanave": x_lanave,
    "x_manetta": x_manetta,
    "x_terra_scanno": x_terra_scanno,
    "x_ortensie_champagne": x_ortensie_champagne,
    "x_ebrezza": x_ebrezza,
    "x_essenza": x_essenza,
    "x_ozvwines": x_ozvwines,
    "x_fontescura": x_fontescura,
    # Copenhagen
    "x_dk_frank": x_dk_frank,
    "x_dk_montergade": x_dk_montergade,
    "x_dk_comma": x_dk_comma,
    "x_dk_salon": x_dk_salon,
    "x_dk_boheme": x_dk_boheme,
    "x_dk_wine_producer": x_dk_wine_producer,
    "x_dk_barr": x_dk_barr,
    "x_dk_rvinbar": x_dk_rvinbar,
    "x_dk_pirlo": x_dk_pirlo,
    "x_dk_fiskebar": x_dk_fiskebar,
    "x_dk_lago": x_dk_lago,
    "x_dk_pluto": x_dk_pluto,
    "x_dk_troiscochons": x_dk_troiscochons,
    "x_loegismose": x_loegismose,
    "x_champagnekaelderen": x_champagnekaelderen,
    "x_sydhavnen": x_sydhavnen,
}

# Sources that need more than one request (key = "fetcher" in sources_extra.json).
# Also used there: "pdf_list" (region_centro_sud), "linked_pdfs" (roma),
# "woo_store" and "shopify" (shops).
REGION_FETCHERS = {
    "x_link_pages": x_link_pages_fetch,
    "x_ozvwines": x_ozvwines_fetch,
    "x_loegismose": x_loegismose_fetch,
}
