"""Importers for Paolo's list of 26/11/2026, centre batch (Rome, Florence,
Tuscany outside Florence, Bologna). Sources are in sources_n26_centre.json
(ids prefixed ``n26c_``).

Every importer has the usual signature ``fn(venue_id, raw) -> list[WineRow]``
and is registered in ``REGION_IMPORTERS`` under an ``n26c_`` name, so nothing
clashes with the other region modules. Sources that need more than one HTTP
request have a fetcher in ``REGION_FETCHERS`` (``fn(list_url) -> bytes``):
every request goes through ``shops._get`` (same UA, robots.txt checked for
each URL, 401/403/429 -> Blocked) and ``roma._sleep_for`` (>= 1.5 s between
requests, or the site's Crawl-delay when it asks for more).

Paolo's per-venue notes (skip glasses, beer, spirits, cocktails, alcohol-free
drinks, named sections; keep the bottle price) are applied in each importer;
pipeline.keep_row removes the rest. When the producer has to be guessed from
a line without separators (ProducerSplitter or a positional rule), the row
carries the flag ``producer_guess``.
"""
from __future__ import annotations

import json
import re

import requests

from .model import WineRow
from .region_centro_sud import _despace_caps, _titlecase
from .region_extra import (GLASS_RX, SKIP_RX, YEAR_RX, _first_sep, _grapes_paren, _is_glass, _last_sep, _mk,
                           _pdf_lines, _pget, _price, _skip, _tidy, _upper)
from .roma import ProducerSplitter, ZW_RX
from .shops import _is_not_wine, _is_region, _soup
from .textutil import clean_space

YEAR = r"(?:19[4-9]\d|20[0-3]\d)"
SHORT_YEAR = re.compile(r"(?<![\w\d])[’'‘](\d{2})(?!\d)")
PRICE_TAIL = re.compile(r"^(?P<body>.*?\S)\s{2,}(?:€\s*)?(?P<price>\d{1,4}(?:[.,]\d{1,2})?)\s*(?:€|euro)?\s*$", re.I)
PRICE_ONLY = re.compile(r"^\s*(?:€\s*)?(?P<price>\d{1,4}(?:[.,]\d{1,2})?)\s*(?:€|euro)?\s*$", re.I)
PAGE_NO = re.compile(r"^\s*(?:pag(?:ina|e)?\.?\s*)?\d{1,3}\s*$", re.I)
MAGNUM_RX = re.compile(r"(?i)\bmagnum\b|\b1[.,]5\s*l")
HALF_RX = re.compile(r"(?i)\b(?:mezza|mezze|half)\b|\b0?[.,]375\b|\b375\s*ml|\b37[.,]5\s*cl")


def _year4(y: str | None) -> str | None:
    """'’18' / '18' -> '2018'; '’98' -> '1998'."""
    if not y:
        return None
    y = y.strip("’'‘ ")
    if re.fullmatch(r"\d{2}", y):
        return ("19" if int(y) > 30 else "20") + y
    return y if re.fullmatch(YEAR, y) else None


def _short_years(s: str) -> str:
    """'Barolo ’16 Cogno' -> 'Barolo 2016 Cogno'."""
    return SHORT_YEAR.sub(lambda m: _year4(m.group(1)), s)


def _heading_text(s: str) -> str:
    """'C H A M PA G N E' -> 'CHAMPAGNE'; normal headings unchanged."""
    toks = s.split()
    if toks and sum(len(t) <= 2 for t in toks) >= 0.6 * len(toks) and len(toks) >= 4:
        return "".join(toks)
    return clean_space(s)


def _is_caps_heading(s: str, maxlen: int = 60) -> bool:
    t = s.strip()
    return bool(t) and len(t) <= maxlen and _upper(t) and not re.search(r"\d", t)


def _fmt_of(*texts: str) -> int | None:
    t = " ".join(x for x in texts if x)
    if re.search(r"(?i)\bjeroboam\b|\b3\s*l(?:t|itri)?\b", t):
        return 3000
    if MAGNUM_RX.search(t):
        return 1500
    if HALF_RX.search(t):
        return 375
    return None


class TailSplitter:
    """Split 'Wine … Producer' lines: producers learnt as word runs that end
    several lines of the same list ('… Feudi di San Gregorio'), else
    region_centro_sud._tail_producer (positional guess)."""

    def __init__(self, texts: list[str]):
        from collections import Counter
        from .region_centro_sud import _is_denom_word
        self._denom = _is_denom_word
        c: Counter = Counter()
        for t in texts:
            toks = YEAR_RX.sub(" ", t).split()
            for n in range(1, min(5, len(toks))):
                c[" ".join(toks[-n:]).lower()] += 1
        self.counts = c
        self.known = {k for k, v in c.items() if v >= 2 and not all(self._denom(w) for w in k.split())}

    def split(self, text: str) -> tuple[str, str | None, bool]:
        from .region_centro_sud import _tail_producer
        t = clean_space(text)
        yr = YEAR_RX.search(t)
        core = clean_space(YEAR_RX.sub(" ", t))
        toks = core.split()
        key = lambda n: " ".join(toks[-n:]).lower()
        n = 1
        # extend the learnt run while the longer run is as frequent ('San Gregorio' -> 'Feudi di San Gregorio')
        while n + 1 < len(toks) and n < 4 and self.counts[key(n + 1)] == self.counts[key(n)]:
            n += 1
        if len(toks) > 1 and self.counts[key(1)] >= 2 and key(n) in self.known:
            return clean_space(" ".join(toks[:-n]) + (f" {yr.group(0)}" if yr else "")), " ".join(toks[-n:]), False
        w, p = _tail_producer(t)
        return w, p, bool(p)


def _price_line_items(lines: list[str], price_rx: re.Pattern, start_rx: re.Pattern | None = None,
                      stop_rx: re.Pattern | None = None, skip_sec_rx: re.Pattern = SKIP_RX) -> list[dict]:
    """One wine per line 'Name … € 25.00'; other short lines are sections."""
    items, section, started, skip = [], "?", start_rx is None, False
    prev = ""
    for l in lines:
        if not started:
            started = bool(start_rx.search(l))
            continue
        if stop_rx and stop_rx.search(l):
            break
        m = price_rx.match(l)
        if m:
            if not skip:
                items.append({"name": clean_space(m.group("body")), "price": m.group("price"), "section": section,
                              "raw": l})
            prev = ""
            continue
        if len(l) <= 40 and not re.search(r"\d", l):
            h = (prev + l) if len(prev) == 1 else l          # 'B' + 'ianchi'
            if len(l) > 1 and not _is_region(h.lower()):
                section = h
                skip = bool(skip_sec_rx.search(h) or GLASS_RX.search(h))
            prev = l
    return items


YEAR_PRICE_TAIL = re.compile(rf"^(?P<body>.*?\S)\s+(?P<year>{YEAR}|s\.?\s?a\.?|n\.?\s?v\.?|NV)?\s*(?:€\s*)?"
                             r"(?P<price>\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?|\d{1,5}(?:[.,]\d{1,2})?)\s*(?:€)?$", re.I)


def _letterspaced(s: str) -> bool:
    toks = s.split()
    return len(toks) >= 4 and sum(len(t) <= 2 for t in toks) >= 0.6 * len(toks)


# ==========================================================================
# Rome
# ==========================================================================
def n26c_nakai(venue_id: str, raw: bytes) -> list[WineRow]:
    """Nakai: 'Place - Producer - Wine 2022 - Grapes', a description, then the
    price at the end of the last description line. Centred letter-spaced
    headings are the sections, upper-case lines the regions. 'BEVANDE' (beer,
    sake, soft drinks) ends the wine part."""
    rows, section, region, block = [], "", None, []
    for line in _pdf_lines(raw):
        s = line.strip()
        if not s or PAGE_NO.match(s):
            continue
        indent = len(line) - len(line.lstrip())
        if _is_caps_heading(s) and not PRICE_TAIL.match(s):
            h = _heading_text(s).replace(" ", "")
            if indent >= 15:
                if re.search(r"BEVANDE|BIRR|SAKE|ANALCOL", h):
                    break
                section, block = _heading_text(s).title(), []
            else:
                region, block = s.title(), []
            continue
        m = PRICE_TAIL.match(line) or PRICE_ONLY.match(line)
        block.append(m.group("body").strip() if m and "body" in m.groupdict() else s if not m else "")
        if not m:
            continue
        title = next((b for b in block if b), "")
        block = []
        if not title or _skip(title, section):
            continue
        parts = [p.strip() for p in re.split(r"\s*-\s+|\s+-\s*(?=\S)", title) if p.strip()]
        guessed = False
        grapes = parts.pop() if len(parts) >= 2 and not re.search(YEAR, parts[-1]) and len(parts[-1].split()) <= 6 \
            and not re.search(r"(?i)\b(?:tenuta|marchese|cantina|domaine|antinori)\b", parts[-1]) else None
        if len(parts) >= 3:
            producer, wine = parts[1], " ".join(parts[2:])
        elif len(parts) == 2 and re.search(r"(?i)\b(?:tenuta|marchese|cantina|domaine|antinori)\b", parts[1]):
            wine, producer = parts                               # 'Franciacorta … - Marchese Antinori …'
        elif len(parts) == 2:
            # 'Place - Producer Label 2023': the producer ends before the quoted label, else guessed
            body = parts[1]
            mm = re.search(r"\s(?=[“\"«])", body)
            if mm and mm.start() > 2:
                producer, wine = body[:mm.start()], body[mm.start():]
            else:
                wine, producer, guessed = ProducerSplitter([]).split(body)
        else:
            producer, wine = None, parts[0] if parts else title
        if producer and re.search(rf"\s{YEAR}\b", producer) and len(parts) >= 3:
            # 'Producer 2023 Bio' in the producer slot: label words after the year belong to the wine
            mm = re.search(rf"\s(?={YEAR}\b)", producer)
            producer, wine = producer[:mm.start()], producer[mm.start():] + " " + wine
        if re.fullmatch(YEAR, wine.strip()) and producer and len(producer.split()) >= 2:
            producer, wine = producer.rsplit(" ", 1)[0], producer.rsplit(" ", 1)[1] + " " + wine.strip()
        if wine and grapes and not re.search(r"\w", wine.replace(producer or "", "")):
            wine = grapes
        if not wine:
            wine, grapes = grapes or title, None
        rows.append(_mk(venue_id, section or "?", wine, producer, title + " | " + m.group("price"),
                        _price(m.group("price")), grapes=grapes, region=region, fmt=_fmt_of(title), guessed=guessed))
    return rows


NECCI_REGIONS = re.compile(r"(?i)^(?:forestieri|francia|italia|germania|austria|spagna|portogallo|slovenia|"
                           r"lazio|abruzzo|veneto|piemonte|toscana|sicilia|sardegna|campania|puglia|umbria|marche|"
                           r"friuli(?: venezia giulia)?|trentino(?: alto adige)?|alto adige|lombardia|liguria|"
                           r"emilia(?:[- ]romagna)?|calabria|basilicata|molise|valle d.aosta|borgogna|champagne|"
                           r"loira|alsazia|rodano|jura|georgia)$")


NECCI_REGIONS_NOSPACE = {"trentinoaltoadige", "friuliveneziagiulia", "emiliaromagna", "valledaosta", "valled’aosta"}


def n26c_necci(venue_id: str, raw: bytes) -> list[WineRow]:
    """Necci dal 1924, all-day menu: wine pages from the second 'BOLLICINE'
    (the first block is the glass list) to 'DOPO CENA' (sweet wines by the
    glass, grappa, liqueurs: skipped, Paolo). Lines 'APPELLATION Label ’16
    Producer, Region, Grapes PRICE' with the price glued to the text."""
    lines = [l.replace("\x08", "") for l in _pdf_lines(raw) if l.strip()]
    start = next((i for i, l in enumerate(lines) if re.search(r"altri vini alla mescita", l, re.I)), 0)
    rows, section, region = [], "", None
    for line in lines[start + 1:]:
        s = clean_space(line)
        if re.search(r"(?i)dopo cena|after dinner", s):
            break
        if re.search(r"(?i)solfiti|sulphites|riposano|these wines|ancient romans|anni fa", s):
            continue
        if _is_caps_heading(s):
            h = _heading_text(s)
            if NECCI_REGIONS.match(h.lower()) or re.sub(r"\s", "", h.lower()) in NECCI_REGIONS_NOSPACE:
                region = h.title()
            else:
                section = h.title()
            continue
        m = re.match(r"^(?P<body>.*?\D)\s*(?P<price>\d{2,4})$", s)
        if not m or re.fullmatch(r"[a-z ]+", s):
            continue
        body = _short_years(m.group("body").strip())
        mc = re.match(r"^(?P<app>(?:[A-ZÀ-Ý0-9’'.\-]+\s)*?[A-ZÀ-Ý’'.\-]{2,}(?:\s(?:\d+\s)?[A-ZÀ-Ý’'.\-]{2,})*)\s+(?P<rest>.*)$", body)
        app, rest = (mc.group("app"), mc.group("rest")) if mc else ("", body)
        parts = [p.strip() for p in rest.split(",")]
        head = parts[0]
        my = re.search(rf"\b({YEAR}|S\.A\.)\s+(?=\S)", head)
        if my:
            label, producer = head[:my.start()].strip(), head[my.end():].strip()
            year = my.group(1)
        elif len(parts) >= 2 and not NECCI_REGIONS.match(parts[1]) and len(parts) >= 3:
            label, producer, year = head, parts[1], None
        else:
            label, producer, year = "", head, None
        if producer and NECCI_REGIONS.match(producer):
            producer = None
        wine = clean_space(f"{app.title() if app.isupper() else app} {label} {year if year and year[0].isdigit() else ''}")
        rows.append(_mk(venue_id, section, wine, producer, line.strip(), float(m.group("price")),
                        region=region, fmt=_fmt_of(body)))
    return rows


NAPULE_PRICE = re.compile(r"^(?P<body>.+?)\s*€\s*\.?(?P<price>\d{1,4}(?:[.,]\d{1,2})?)$")


def n26c_napule(venue_id: str, raw: bytes) -> list[WineRow]:
    """Napul'è: HTML lines 'Wine Label Producer € 25.00', the region on the
    next line; liqueurs, grappa, drinks, glasses and carafes come after the
    wines and are skipped (Paolo)."""
    from .region_extra import _html_lines
    items = _price_line_items(_html_lines(raw), NAPULE_PRICE, re.compile(r"^CARTA DEI VINI$"),
                              re.compile(r"^iquori$|^Liquori$"))
    sp = TailSplitter([it["name"] for it in items])
    rows = []
    for it in items:
        name = it["name"].strip('"')
        wine, producer, guessed = sp.split(name)
        rows.append(_mk(venue_id, it["section"], wine, producer, it["raw"], _price(it["price"]), guessed=guessed))
    return rows


LEADER_RX = re.compile(r"(?:\s*\.){2,}\s*")


def n26c_emma(venue_id: str, raw: bytes) -> list[WineRow]:
    """Emma: dot-leader lines 'Wine “Label” - Producer (Region) ..... 2018 ..... 88'
    (pdftotext -raw keeps the prices that -layout cuts off). Page 1 is the
    glass list (skipped, Paolo); index lines ('pag. 5') are skipped.
    Champagne lines have no dash: the producer opens the line (guessed)."""
    from .shops import _pdf_text
    text = _pdf_text(raw, "raw", 2)
    items, section = [], "?"
    for l in text.splitlines():
        s = clean_space(ZW_RX.sub("", l))
        if not s or re.search(r"\bpag\.?\s*\d*$", s) or PAGE_NO.match(s):
            continue
        if not LEADER_RX.search(s):
            if len(s) < 60 and not s.startswith("(") and not re.search(r"\d", s):
                section = s
            continue
        parts = [p for p in LEADER_RX.split(s) if p.strip()]
        body, year, price = parts[0], None, None
        for p in parts[1:]:
            p = p.strip(" .")
            if re.fullmatch(rf"{YEAR}(?:/{YEAR})?|S\.?A\.?", p):
                year = p
            elif re.fullmatch(r"\d{1,4}", p):
                price = p
        if _skip(section) or re.search(r"(?i)cocktail|long drink", body):
            continue
        items.append((section, body, year, price, s))
    sp = ProducerSplitter([b for _, b, _, _, _ in items if " - " not in b and " – " not in b])
    rows = []
    for section, body, year, price, s in items:
        b = re.sub(r"\s*-\s*(?:\d+(?:,\d+)?\s*cl|magnum[^-(]*|jeroboam[^-(]*)", " ", body, flags=re.I)
        b, region = (b, None)
        mreg = re.search(r"\(([^()]*)\)\s*$", b)
        if mreg and _is_region(mreg.group(1).lower().split(" - ")[0]):
            b, region = b[:mreg.start()], mreg.group(1)
        wine, producer = _last_sep(b, (" - ", " – "))
        guessed = False
        if producer is None:
            wine, producer, guessed = sp.split(b)
        producer = re.sub(r"\s*\((?:bio)\)\s*", " ", producer or "", flags=re.I).strip() or None
        y = year if year and year[0].isdigit() else None
        rows.append(_mk(venue_id, section, f"{wine} {y[:4]}" if y else wine, producer, s, _price(price),
                        region=region, fmt=_fmt_of(body) or (500 if re.search(r"\b50\s*cl", body) else None),
                        guessed=guessed))
    return rows


def n26c_gusto(venue_id: str, raw: bytes) -> list[WineRow]:
    """Gusto: HTML triplets 'Wine 2024 Label' / '35 €' / 'Producer (grapes)
    Region' (or 'Producer, Region'). Only the Italian version is read (the
    English one, after the 'English' switch, repeats it, Paolo)."""
    from .region_extra import _html_lines
    lines = _html_lines(raw)
    start = next((i for i, l in enumerate(lines) if l == "Bollicine"), 0)
    rows, section = [], "?"
    i = start
    while i < len(lines):
        l = lines[i]
        if l == "English" and i > start:
            break
        if i + 2 < len(lines) and re.fullmatch(r"\d{1,4}(?:[.,]\d{2})?\s*€", lines[i + 1]):
            info = lines[i + 2]
            m = re.match(r"^(?P<prod>[^(,]+?)\s*(?:\((?P<grapes>[^)]*)\)|,)\s*(?P<region>.*)$", info)
            producer, grapes, region = (m.group("prod"), m.group("grapes"), m.group("region")) if m else (info, None, None)
            if not _skip(section, l):
                rows.append(_mk(venue_id, section, l, producer, f"{l} | {lines[i + 1]} | {info}",
                                _price(lines[i + 1].rstrip(" €")), grapes=grapes, region=region or None,
                                fmt=_fmt_of(l)))
            i += 3
            continue
        if len(l) < 40 and not re.search(r"\d", l):
            section = l
        i += 1
    return rows


HEAD_PLACE = re.compile(r"^(?P<prod>[^€]+?)\s+-\s*(?P<place>\S[^€]*?)-\s*$")
EURO_TAIL = re.compile(r"^(?P<body>.*?\S)\s{2,}€\s*(?P<price>\d{1,4}(?:[.,]\d{1,2})?)\s*$")


def n26c_ciambella(venue_id: str, raw: bytes) -> list[WineRow]:
    """La Ciambella: 'Producer -Village-' then its wines 'Wine 2022   € 70'
    with the grapes on the next line. The bottle list starts at the first
    'Gli Champagne' page (glasses, beer, soft drinks and kombucha come
    before it and are skipped, Paolo)."""
    lines = _pdf_lines(raw)
    start = next((i for i, l in enumerate(lines) if l.strip() == "Gli Champagne"), 0)
    rows, section, producer, place = [], "Champagne", None, None
    for line in lines[start:]:
        s = line.strip()
        if not s or PAGE_NO.match(s):
            continue
        if re.search(r"(?i)distillat|grappa|\bgin\b|birr|analcol|amari\b|liquori", s) and len(s) < 40:
            break
        m = HEAD_PLACE.match(s)
        if m:
            producer, place = m.group("prod"), m.group("place")
            continue
        m = EURO_TAIL.match(line)
        if m:
            if producer:
                rows.append(_mk(venue_id, section, m.group("body"), producer, f"{producer} -{place}- | {s}",
                                _price(m.group("price")), fmt=_fmt_of(m.group("body"))))
            continue
        indent = len(line) - len(line.lstrip())
        if indent >= 30 and re.match(r"^(?:Gli|Le|I|Il)\s", s):
            section, producer = s, None
    return rows


HTML_EURO = re.compile(r"^€\s*(?:(?P<glass>\d{1,3}(?:[.,]\d{1,2})?)\s*/\s*)?(?P<price>\d{1,2}(?:\.\d{3})|\d{1,4}(?:,\d{1,2})?)$")


def _caps_blocks(lines: list[str], price_rx: re.Pattern = HTML_EURO, grapes_after: bool = True) -> list[dict]:
    """'PRODUCER' / 'WINE' / '€ 120' / 'grapes' runs (Tribuna Campitelli).
    The run of lines before a wine line: the last one is the producer, the
    others are section / region headings; the line after a price is the
    grapes line."""
    items, run, producer, after_price = [], [], None, False
    for i, l in enumerate(lines):
        if price_rx.match(l):
            continue
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        if after_price and grapes_after and i > 0 and price_rx.match(lines[i - 1]):
            after_price = False
            run = []
            continue
        if price_rx.match(nxt):
            if run:
                producer = run[-1]
            items.append({"name": l, "producer": producer, "headings": run[:-1], "price": price_rx.match(nxt),
                          "raw": f"{producer} | {l} | {nxt}"})
            run, after_price = [], True
            continue
        run.append(l)
    return items


def n26c_tribuna(venue_id: str, raw: bytes) -> list[WineRow]:
    """Tribuna Campitelli, 'Carta dei vini' page: 'PRODUCER' / 'WINE 2015' /
    '€ 450' / grapes; sections (CHAMPAGNE, BIANCHI…) and regions above the
    producer. Sweet wines at the end show '€ glass/bottle': bottle kept."""
    from .region_extra import _html_lines
    lines = _html_lines(raw)
    start = next((i for i, l in enumerate(lines) if l == "CHAMPAGNE"), 0)
    end = next((i for i, l in enumerate(lines) if l.startswith("Ricevi aggiornamenti")), len(lines))
    rows, section = [], "Champagne"
    for it in _caps_blocks(lines[start:end]):
        for h in it["headings"]:
            if re.search(r"(?i)champagne|bollicin|spumant|bianch|ross|rosat|dolc|dessert|passit|orange|macerat", h):
                section = h.title()
        name = it["name"]
        m = it["price"]
        rows.append(_mk(venue_id, section, name.title() if name.isupper() else name, _titlecase(it["producer"]),
                        it["raw"], _price(m.group("price")), glass=_price(m.group("glass")),
                        fmt=_fmt_of(name)))
    return rows


FIELD_RX = re.compile(r"\S(?:.*?\S)?(?=\s{2,}|$)")


def _fields(line: str) -> list[tuple[int, str]]:
    return [(m.start(), m.group(0)) for m in FIELD_RX.finditer(line)]


VOL_PRICE = re.compile(r"^(?P<body>.*?)\s{2,}\d{1,2}(?:[.,]\d)?%\s*vol\s+(?P<price>\d{1,4}(?:[.,]\d{1,2})?)\s*$")


def n26c_landi(venue_id: str, raw: bytes) -> list[WineRow]:
    """Osteria Landi: two-column records, left 'Wine 2025' / 'Grapes', right
    'Producer' / 'Region', then '13% vol   32' on the region line. The
    MESCITA (glasses, wine pairing) and BEVANDE (beer, drinks) pages are
    skipped (Paolo)."""
    rows, section, rec = [], "?", []
    for line in _pdf_lines(raw):
        s = line.strip()
        if not s or s == "Carta dei vini" or PAGE_NO.match(s):
            continue
        f = _fields(line)
        if f and f[0][0] <= 14 and _upper(f[0][1]):
            if re.search(r"MESCITA|BEVANDE", f[0][1]):
                section = "skip"
            else:
                section = f[0][1].title()
            rec = []
            continue
        m = VOL_PRICE.match(line)
        if not m:
            if len(f) == 1 and re.match(r"(?i)(?:oltre confine|metodo|frizzante|bianchi$|rossi$|rosati$)", s):
                rec = []                                 # sub-heading
            else:
                rec.append(line)
            continue
        pf = _fields(m.group("body"))
        if section == "skip" or not pf:
            rec = []
            continue
        rc = pf[-1][0]                                   # region column
        left, right = [], []
        for l in rec:
            for x, t in _fields(l):
                (right if x >= rc - 4 else left).append(t)
        grapes = None
        if len(pf) >= 2:
            grapes = pf[0][1]
        elif left:
            grapes = left.pop()
        wine, producer = " ".join(left), " ".join(right) or None
        rec = []
        if not wine:
            continue
        rows.append(_mk(venue_id, section, wine, producer, " | ".join([wine, producer or "", s]), _price(m.group("price")),
                        grapes=grapes, region=pf[-1][1]))
    return rows


EURO_ANY = re.compile(r"^(?P<body>.*?\S)?\s*€\s*(?P<price>\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?|\d{1,5}(?:[.,]\d{1,2})?)\s*$")


def _wine_then_producer(lines: list[str], heading_rx: re.Pattern, item_rx: re.Pattern = EURO_ANY,
                        skip_rx: re.Pattern = SKIP_RX) -> list[dict]:
    """'Wine   € 45,00' then 'Producer' on the next line, grapes after."""
    items, section, skip = [], "?", False
    ls = [clean_space(l) for l in lines if l.strip() and not PAGE_NO.match(l)]
    for i, s in enumerate(ls):
        if heading_rx.search(s):
            section, skip = s, bool(skip_rx.search(s) or GLASS_RX.search(s))
            continue
        m = item_rx.match(s)
        if not m or not m.group("body"):
            continue
        nxt = ls[i + 1] if i + 1 < len(ls) else ""
        producer = None
        if nxt and not item_rx.match(nxt) and not re.search(r"\d+\s*%|%", nxt) and not heading_rx.search(nxt) \
                and not _is_region(nxt.lower()):
            producer = nxt
        if not skip:
            items.append({"name": m.group("body"), "producer": producer, "price": m.group("price"), "section": section,
                          "raw": f"{s} | {nxt}"})
    return items


def n26c_pesce(venue_id: str, raw: bytes) -> list[WineRow]:
    """Trattoria del Pesce: centred blocks 'Wine   € 45,00' / 'Producer' /
    'grapes %'; region names and 'Le nostre bollicine italiane'-style
    headings between them."""
    items = _wine_then_producer(_pdf_lines(raw), re.compile(r"(?i)^(?:le nostre|i nostri|le nostre)\b|^champagne$"))
    return [_mk(venue_id, it["section"].replace("   ", " "), it["name"], it["producer"], it["raw"], _price(it["price"]),
                fmt=_fmt_of(it["name"])) for it in items]


SECTION_WORDS = re.compile(r"(?i)champagne|bollicin|spumant|metodo classico|bianch|ross[io]\b|rosat|ros[ée]\b|dolc|"
                           r"dessert|passit|orange|macerat|sparkling|white|red\b|magnum|formati|mezze")


def n26c_piro(venue_id: str, raw: bytes) -> list[WineRow]:
    """Pirò Osteria di Pesce, 'I Vini' on the home page: one table per
    region, rows 'Producer | Wine <grapes> | Appellation | 2007, 2008'
    (one row per vintage). The site prints no prices. Italian page only."""
    soup = _soup(raw)
    rows, section = [], "?"
    for el in soup.find_all(["h2", "h3", "h4", "h5", "table"]):
        if el.name != "table":
            t = clean_space(el.get_text(" "))
            if SECTION_WORDS.search(t) and len(t) < 40:
                section = t.title()
            elif el.name == "h5":
                region = t.title()
            continue
        for tr in el.find_all("tr"):
            td = tr.find_all("td")
            if len(td) < 4:
                continue
            dei = td[1].find(class_="dei")
            grapes = clean_space(dei.get_text(" ")) if dei else None
            if dei:
                dei.extract()
            producer, wine = clean_space(td[0].get_text(" ")), clean_space(td[1].get_text(" "))
            denom, years = clean_space(td[2].get_text(" ")), clean_space(td[3].get_text(" "))
            if not wine:
                continue
            ys = re.findall(YEAR, years) or [None]
            for y in ys:
                rows.append(_mk(venue_id, section, wine, producer, f"{producer} | {wine} | {denom} | {years}", None,
                                year=y or "-", grapes=grapes, region=locals().get("region"), fmt=_fmt_of(wine)))
    return rows


def n26c_carter(venue_id: str, raw: bytes) -> list[WineRow]:
    """Carter Oblio, wine part of the menu page: 'Producer ‘Label’ 2022 Grape
    Region 4 8' (price digits spaced: 48). Ends at 'Carta Amari e Distillati'
    (spirits). Producer before the quoted label, else guessed."""
    from .region_extra import _html_lines
    lines = _html_lines(raw)
    start = next((i for i, l in enumerate(lines) if l == "Carta dei Vini"), 0)
    items, section = [], "?"
    for l in lines[start + 1:]:
        if re.search(r"(?i)amari e distillati", l):
            break
        if l.startswith("Vini Rosa") and len(l) > 12:
            section, l = "Vini Rosati", l[len("Vini Rosa"):]
        m = re.match(r"^(?P<body>.*?\S)\s(?P<price>\d(?:\s\d){1,2}|\d{2,3})$", l)
        if not m:
            if len(l) < 40 and not l.startswith("(") and not re.search(r"\d", l):
                section = _heading_text(l).title()
            continue
        items.append((section, m.group("body"), m.group("price").replace(" ", ""), l))
    sp = ProducerSplitter([b for _, b, _, _ in items])
    rows = []
    for section, body, price, l in items:
        q = re.search(r"\s[‘'’]", body)
        if q and q.start() > 1:
            producer, wine, guessed = body[:q.start()], body[q.start():], False
        else:
            wine, producer, guessed = sp.split(body)
        wine = clean_space(wine.replace("‘", "“", 1).replace("’", "”", 1)) if wine.count("‘") == 1 else wine
        rows.append(_mk(venue_id, section, wine, producer, l, _price(price), fmt=_fmt_of(body), guessed=guessed))
    return rows


def _title_then_price(lines: list[str], price_rx: re.Pattern = EURO_ANY, heading_rx: re.Pattern | None = None,
                       title_rx: re.Pattern = re.compile(r"\s[-–]\s")) -> list[dict]:
    """'Wine (grapes) - Producer' on one line, the price at the end of the
    same or of the next line (Mater Terrae, Lord Byron)."""
    items, section, title = [], "?", None
    for line in lines:
        s = clean_space(line)
        if not s or PAGE_NO.match(s):
            continue
        m = price_rx.match(s)
        body = (m.group("body") or "") if m else s
        if title_rx.search(re.sub(r"\([^)]*\)", "", body)):
            title = body
            if not m:
                continue
        if m:
            if title:
                items.append({"name": title, "price": m.group("price"), "section": section,
                              "extra": body if body != title else "", "raw": f"{title} | {s}"})
            title = None
            continue
        if heading_rx is not None and heading_rx.search(s):
            section, title = s, None
    return items


def n26c_materterrae(venue_id: str, raw: bytes) -> list[WineRow]:
    """Mater Terrae (Bio Hotel Raphael): 'Wine (grapes) - Producer' then
    'Region   (organic)   € 45,00'. Page 3 (glasses) is skipped (Paolo:
    the separate dessert-wine list is not part of this file)."""
    lines = [re.sub(r"Emilia\s*[-–]\s*Romagna", "Emilia-Romagna", l) for l in _pdf_lines(raw, 4)]
    rows = []
    for it in _title_then_price(lines, heading_rx=re.compile(r"•")):
        wine, producer = _last_sep(it["name"], (" - ", " – "))
        producer = re.sub(r"\s*\([^)]*\)\s*$", "", producer or "") or None
        wine, grapes = _grapes_paren(wine)
        sec = it["section"].split("•")[0].strip()
        if _skip(sec) or _is_glass(sec):
            continue
        rows.append(_mk(venue_id, sec, wine, producer, it["raw"], _price(it["price"]), grapes=grapes,
                        fmt=_fmt_of(it["name"])))
    return rows


def n26c_lordbyron(venue_id: str, raw: bytes) -> list[WineRow]:
    """Relais Le Jardin (Hotel Lord Byron, Rome): 'Wine 2021 DOC - Grapes' then
    'Producer | Village - Region' (or the producer and the place on two lines).
    Centred lines are sections; page 3 (glasses) is skipped. The PDF prints
    no prices."""
    rows, section, buf = [], "?", []
    place_rx = re.compile(r"\s[-–]\s(?:Toscana|Francia|Piemonte|Veneto|Lazio|Marche|Sicilia|Campania|Umbria|Friuli\S*|"
                          r"Trentino.*|Alto Adige|Lombardia|Puglia|Sardegna|Abruzzo|Emilia\S*|Liguria|Australia|"
                          r"Spagna|Germania|Austria|USA|Cile|Argentina)$")

    def add(wine_line, producer):
        wine, grapes = _first_sep(wine_line, (" - ", " – ")) if re.search(r"\s[-–]\s", wine_line) else (wine_line, None)
        if section != "skip":
            rows.append(_mk(venue_id, section, wine, producer, f"{wine_line} | {producer}", None, grapes=grapes,
                            fmt=_fmt_of(wine_line)))

    for line in _pdf_lines(raw, 4):
        s = clean_space(line)
        if not s or PAGE_NO.match(s):
            continue
        indent = len(line) - len(line.lstrip())
        if indent >= 5:
            if re.search(r"(?i)^vini|^champagne$|^bollicine", s):
                section = "skip" if _is_glass(s) else s
            buf = []
            continue
        if "|" in s:
            if buf:
                add(buf[-1], s.split("|")[0].strip())
            buf = []
            continue
        if place_rx.search(s) and not re.search(YEAR, s) and len(buf) >= 2:
            add(buf[-2], buf[-1])
            buf = []
            continue
        buf.append(s)
    return rows




# ==========================================================================
# Tuscany outside Florence
# ==========================================================================
def n26c_petriolo(venue_id: str, raw: bytes) -> list[WineRow]:
    """PS Ristorante (Villa Petriolo): 'Wine Appellation, Producer   2022   60'
    (producer after the last comma, or alone on the next line when the line
    ends with a comma), then 'Village (PR) - Grapes'. Letter-spaced headings
    are areas; 'VINI ROSSI . RED WINES' style lines are sections."""
    lines = [clean_space(l.replace("\t", " ")) for l in _pdf_lines(raw)]
    lines = [l for l in lines if l and not PAGE_NO.match(l)]
    rows, section = [], "?"
    for i, s in enumerate(lines):
        if re.search(r"\s\.\s[A-Z]", s) and _upper(s):
            section = _heading_text(s.split(" . ")[0]).title()
            continue
        m = YEAR_PRICE_TAIL.match(s)
        if not m or not m.group("year") or "," not in m.group("body") + ",":
            continue
        body = m.group("body").strip()
        if body.endswith(","):
            producer = lines[i + 1] if i + 1 < len(lines) else None
            wine = body.rstrip(" ,")
        else:
            wine, producer = [x.strip() for x in body.rsplit(",", 1)] if "," in body else (body, None)
        if _skip(section) or _is_glass(section):
            continue
        y = m.group("year")
        rows.append(_mk(venue_id, section, f"{wine} {y}" if y[0].isdigit() else wine, producer, s,
                        _price(m.group("price")), fmt=_fmt_of(s)))
    return rows


def n26c_giglio(venue_id: str, raw: bytes) -> list[WineRow]:
    """Ristorante Giglio (Lucca): 'Producer' alone on a line, then its wines
    'Wine   Grape   2019   € 40'; region names and country headings between
    them. Glass, pairing and spirits pages are skipped (Paolo)."""
    rows, section, producer, skip = [], "?", None, False
    for line in _pdf_lines(raw):
        s = line.strip()
        if not s or PAGE_NO.match(s):
            continue
        m = re.match(rf"^(?P<body>.*?\S)\s{{2,}}(?P<year>{YEAR}|s\.\s?a\.?|n\.?v\.?)\s+€\s*(?P<price>[\d.,]+)\s*$", s, re.I)
        if m:
            if skip or not producer:
                continue
            f = [x for x in re.split(r"\s{2,}", m.group("body")) if x]
            wine, grapes = f[0], (" ".join(f[1:]) or None)
            y = m.group("year")
            rows.append(_mk(venue_id, section, f"{wine} {y}" if y[0].isdigit() else wine, producer, s,
                            _price(m.group("price")), grapes=grapes, fmt=_fmt_of(wine)))
            continue
        if "€" in s or len(s) > 60:
            continue
        if re.match(r"(?i)(?:vini\s|bollicine|champagne$|dolci|passiti|spumanti|orange|macerati|calic|abbinament|"
                    r"distillat|grapp|liquor|birr|magnum|grandi formati)", s) and len(s) < 40:
            section, producer, skip = s, None, bool(_skip(s) or _is_glass(s))
            continue
        if _is_region(s.lower()) or re.fullmatch(r"(?i)italia|francia|germania|austria|spagna|slovenia|usa|"
                                                  r"borgogna|loira|alsazia|rodano|jura", s):
            producer = None
            continue
        producer = s
    return rows


def _left_producer_rows(venue_id: str, lines: list[str], item_rx: re.Pattern, min_indent: int = 12,
                        section_rx: re.Pattern | None = None, stop_rx: re.Pattern | None = None) -> list[WineRow]:
    """'Producer   Wine   2021   75 €' with the producer in a left column
    (only on its first wine); following wines are indented; the line under
    each wine is 'Region, Village   Grapes' (ignored)."""
    rows, producer, section, skip = [], None, "?", False
    for line in lines:
        s = line.strip()
        if not s or PAGE_NO.match(s):
            continue
        if stop_rx and stop_rx.search(s):
            break
        m = item_rx.match(line)
        if not m:
            if section_rx and section_rx.search(s) and len(s) < 50:
                section, skip = s, bool(_skip(s) or _is_glass(s))
            continue
        f = _fields(m.group("body"))
        if not f:
            continue
        if f[0][0] < min_indent and len(f) >= 2:
            producer, wine = f[0][1], " ".join(t for _, t in f[1:])
        else:
            wine = " ".join(t for _, t in f)
        y = m.groupdict().get("year")
        if skip or not producer:
            continue
        rows.append(_mk(venue_id, section, f"{wine} {y}" if y and y[0].isdigit() else wine, producer, s,
                        _price(m.group("price")), fmt=_fmt_of(wine)))
    return rows


FILIPPO_ITEM = re.compile(rf"^(?P<body>.*?\S)\s{{2,}}(?P<year>{YEAR}|s\.a\.|n\.v\.)\s+(?P<price>\d{{1,5}})\s*€\s*$", re.I)


def n26c_filippo(venue_id: str, raw: bytes) -> list[WineRow]:
    """Filippo (Pietrasanta): 'Producer   Wine   2021   75 €' / 'Region,
    Village   Grapes', the producer only on its first wine."""
    return _left_producer_rows(venue_id, _pdf_lines(raw), FILIPPO_ITEM,
                               section_rx=re.compile(r"(?i)^(?:gli|i|le)?\s*(?:vini|spumanti|champagne|bollicine|"
                                                     r"rosati|rossi|bianchi|dolci|passiti|magnum|formati)"))


def _header_producer_items(lines: list[str], item_rx: re.Pattern) -> list[dict]:
    """'Producer (Village) Region' header, then 'Wine 2021 doc   € 60,00' with
    the grapes on the next line. A header is a line without price that
    follows a non-item line and precedes an item line."""
    ls = [l for l in lines if l.strip() and not PAGE_NO.match(l)]
    items, producer, prev_item = [], None, False
    for i, l in enumerate(ls):
        m = item_rx.match(l.strip())
        if m:
            items.append({"name": m.group("body"), "price": m.group("price"), "producer": producer, "raw": l.strip()})
            prev_item = True
            continue
        nxt = ls[i + 1].strip() if i + 1 < len(ls) else ""
        if not prev_item and item_rx.match(nxt):
            producer = clean_space(l)
        prev_item = False
    return items


def n26c_martinatica(venue_id: str, raw: bytes) -> list[WineRow]:
    """La Martinatica: 'Producer (Village – Province) Region' then its wines
    'Wine 2021 d.o.c.g.   € 60,00' with the grapes below."""
    rows = []
    for it in _header_producer_items(_pdf_lines(raw), EURO_TAIL):
        p = it["producer"]
        if not p:
            continue
        producer = clean_space(re.split(r"\s*\(", p)[0])
        rows.append(_mk(venue_id, "?", it["name"], producer, f"{p} | {it['raw']}", _price(it["price"]),
                        fmt=_fmt_of(it["name"])))
    return rows


def n26c_vecchianoce(venue_id: str, raw: bytes) -> list[WineRow]:
    """Osteria Vecchia Noce: centred section headings ('VINI BIANCHI',
    'TOSCANA'), 'PRODUCER' in upper case on its own line, then its wines one
    per line. The list prints no prices."""
    rows, section, producer = [], "?", None
    for line in _pdf_lines(raw):
        s = clean_space(line)
        if not s or PAGE_NO.match(s):
            continue
        indent = len(line) - len(line.lstrip())
        if indent >= 10:
            if SECTION_WORDS.search(s):
                section = s.title()
            producer = None
            continue
        if _upper(re.sub(r"\(.*?\)", "", s)) and len(s) < 60:
            producer = _titlecase(re.sub(r"\s*\(.*?\)", "", s))
            continue
        if producer and not _skip(s, section):
            rows.append(_mk(venue_id, section, s, producer, f"{producer} | {s}", None, fmt=_fmt_of(s)))
    return rows


MECENATE_ITEM = re.compile(r"^(?P<body>.*?\S)\s+€\.?\s*(?P<price>\d{1,4}(?:[.,]\d{2})?)\s*$")
MEC_AREA = re.compile(r"(?i)^(?:colline|zona|vini|bollicine|champagne|spumanti|rossi|bianchi|rosati|dolci|passiti|"
                      r"toscana|lucca|garfagnana|montecarlo|italia|francia|piemonte|veneto|friuli|sicilia|"
                      r"un |da |a |e |il vino|vino |vigne|agricoltura|prodotto|cantina in|loc\.)")


def n26c_mecenate(venue_id: str, raw: bytes) -> list[WineRow]:
    """Il Mecenate (Lucca): narrative list. Centred upper-case lines name the
    producer ('AZ. AGRICOLA VALLE DEL SOLE LOC. LA CAPPELLA', 'I GIGLI'),
    wines are '“LABEL” 2023 (GRAPES)   €. 25.00', descriptions in between.
    The producer is the first centred upper-case line after the previous
    wine that is not a section/area line (flag producer_guess)."""
    rows, buf, producer, section = [], [], None, "?"
    for line in _pdf_lines(raw):
        s = clean_space(line)
        if not s or PAGE_NO.match(s):
            continue
        m = MECENATE_ITEM.match(s)
        if m:
            cands = [b for b in buf if not MEC_AREA.search(b)]
            if cands:
                p = re.sub(r"(?i)^(?:AZ(?:IENDA)?\.?\s*(?:AGR(?:ICOLA)?\.?)?|SOC\.?\s*AGR\.?)\s*", "", cands[0])
                producer = _titlecase(re.split(r"\s+(?:LOC\.|–|-|/)\s*", p)[0].strip(" “”\"")) or producer
            for b in buf:
                if re.match(r"(?i)^(?:vini|bollicine|champagne|spumanti)\b", b):
                    section = b.title()
            buf = []
            body = m.group("body")
            body, grapes = _grapes_paren(body)
            if _skip(section, body) or _is_glass(section):
                continue
            rows.append(_mk(venue_id, section, body.title() if _upper(body) else body, producer, s,
                            _price(m.group("price")), grapes=grapes.title() if grapes else None,
                            fmt=_fmt_of(s), guessed=True))
            continue
        indent = len(line) - len(line.lstrip())
        if indent >= 6 and _upper(s) and len(s) < 70 and not s.startswith("("):
            buf.append(s)
    return rows


PEPENERO_ITEM = re.compile(r"^(?P<body>.*?\S)\s{2,}(?:€\s*)?(?P<price>\d{1,4}[.,]\d{2})\s*\.?\s*(?:€\.?)?\s+[\d,.]+\s*%\s*vol")


def n26c_pepenero(venue_id: str, raw: bytes) -> list[WineRow]:
    """Pepenero (San Miniato): one page per producer, introduced by
    'Producer si trova a <village>…'; wines 'Wine 2018   € 46,00   13% vol'
    under 'Bianchi:' / 'Rossi:' / 'Passito:' sub-headings, grapes below."""
    rows, producer, section = [], None, "?"
    for line in _pdf_lines(raw):
        s = clean_space(line)
        if not s:
            continue
        mp = re.match(r"^(?:(?:azienda|società)\s+agricola\s+)?(?P<p>[A-ZÀ-Ý][^,.:]{1,50}?)(?:\s+agricola)?\s+si trova(?:no)?\s+(?:a|ad|al)\s", s, re.I)
        if mp and len(line) - len(line.lstrip()) >= 0 and not re.match(r"(?i)perfetto|le cantine|in cui", s):
            producer = mp.group("p")
            continue
        if re.fullmatch(r"[A-Za-zà-ü ]{3,20}:", s):
            section = s.rstrip(":")
            continue
        m = PEPENERO_ITEM.match(line.strip())
        if m and producer:
            rows.append(_mk(venue_id, section, m.group("body"), producer, s, _price(m.group("price")),
                            fmt=_fmt_of(m.group("body")) or (750 if re.search(r"\b75\s*cl", s) else None)))
    return rows


PUBLIUS_ITEM = re.compile(rf"^(?P<body>.*?\S)\s{{2,}}(?:(?P<year>{YEAR})\s+)?(?P<price>\d{{1,4}}(?:[.,]\d{{2}})?)\s*$")


def n26c_publius(venue_id: str, raw: bytes) -> list[WineRow]:
    """Publius (Elba): 'Producer - Village' headers (also 'Maison  X - Y'),
    then indented wines '“Label” Appellation   2021   42,00' (a wrapped
    name gets its price on the next line). Beer and glass pages skipped."""
    rows, producer, section, pending, skip = [], None, "?", None, False
    for line in _pdf_lines(raw):
        s = clean_space(line)
        if not s or PAGE_NO.match(s) or re.match(r"(?i)denominazione\b.*euro", s):
            continue
        m = PUBLIUS_ITEM.match(line.strip())
        mp = PRICE_ONLY.match(s)
        if mp and pending:
            m_body, price, year = pending, mp.group("price"), None
        elif m:
            m_body, price, year = m.group("body"), m.group("price"), m.group("year")
        else:
            m_body = None
        if m_body is not None:
            pending = None
            body = clean_space(m_body.replace("\uf0b7", " "))
            prod = producer
            az = re.search(r"\b[Aa]z\.\s*(?:ag\.\s*)?(?P<p>[^-–]+?)(?=\s*[-–]|\s+bott|\s+\d|$)", body)
            if az:
                prod, body = az.group("p"), clean_space(body[:az.start()] + " " + body[az.end():]).strip(" -–")
            if prod and not skip and not re.search(r"(?i)esaurit", body):
                rows.append(_mk(venue_id, section, f"{body} {year}" if year else body, prod, s,
                                _price(price), fmt=_fmt_of(body + " " + s)))
            continue
        indent = len(line) - len(line.lstrip())
        hm = re.match(r"^(?:Maison\s+)?(?P<p>[^\d“\"]+?)\s*[-–]\s*\S", s)
        if hm and indent < 6 and not re.search(r"(?i)\buve\b|d\.o\.c", s):
            producer, pending = hm.group("p").strip(), None
            continue
        if re.search(r"(?i)birr|beer|calic|bicchier|distillat|grapp|amari\b", s) and len(s) < 50:
            skip = True
            section = s
            continue
        if SECTION_WORDS.search(s) and len(s) < 40 and not re.search(r"\d", s):
            section, skip, pending = s, False, None
            continue
        if indent >= 4 and producer:
            pending = s
    return rows


def _elementor_menu_items(raw: bytes) -> list[dict]:
    """Elementor 'menu list' widgets (title / price / description) with the
    nearest heading widget above each as the section."""
    soup = _soup(raw)
    items, section = [], "?"
    for el in soup.select(".elementor-heading-title, .elementor-price-list .elementor-menu-list-text"):
        if "elementor-heading-title" in (el.get("class") or []):
            section = clean_space(el.get_text(" "))
            continue
        t = el.select_one(".elementor-menu-list-title")
        pr = el.select_one(".elementor-menu-list-price")
        old = el.select_one(".elementor-menu-list-old-price")
        d = el.select_one(".elementor-menu-list-description")
        items.append({"title": clean_space(t.get_text(" ")) if t else "",
                      "price": clean_space(pr.get_text(" ")) if pr else "",
                      "old": clean_space(old.get_text(" ")) if old else "",
                      "desc": clean_space(d.get_text(" ")) if d else "", "section": section})
    return items


def n26c_poeti(venue_id: str, raw: bytes) -> list[WineRow]:
    """La Taverna dei Poeti (Capoliveri), 'La Cantina' page: Elementor menu
    lists, title = producer, description = 'Wine  2021' (or 's.a.'), price."""
    rows = []
    for it in _elementor_menu_items(raw):
        if not it["title"] or not it["desc"] or _skip(it["section"]) or _is_glass(it["section"]):
            continue
        m = re.match(rf"^(?P<w>.*?)\s*(?P<y>{YEAR}|s\.?\s?a\.?)?\s*$", it["desc"], re.I)
        wine, y = m.group("w"), m.group("y")
        rows.append(_mk(venue_id, it["section"], f"{wine} {y}" if y and y[0].isdigit() else wine, it["title"],
                        f'{it["title"]} | {it["desc"]} | {it["price"]}', _price(it["price"].strip("€ ")),
                        fmt=_fmt_of(it["desc"] + " " + it["section"])))
    return rows


PENICHE_ITEM = re.compile(r"^(?P<wine>.+?)\s*(?:\d{1,2}(?:[.,]\d)?\s?°\s*)?\s(?P<prod>[A-ZÀ-Ý0-9’'.&\- ]{2,}?)\s{2,}"
                          r"(?P<grapes>\S.*?)\s{2,}(?P<price>\d{1,4})$")


def n26c_peniche(venue_id: str, raw: bytes) -> list[WineRow]:
    """La Péniche (Marina di Massa): columns 'WINE Label 12.5°   PRODUCER
    (upper case, CANTINA column)   Grapes   55'. The producer is taken by
    position from the 'CANTINA' header of each block; small bottles and
    glasses are skipped (Paolo)."""
    rows, section, col, skip = [], "?", None, False
    for line in _pdf_lines(raw):
        s = line.strip()
        if not s or PAGE_NO.match(s):
            continue
        if re.search(r"\bCANTINA\b", line) and not re.search(r"\d\s*$", line):
            col = (line.index("CANTINA"), None)
            continue
        if s == "UVAGGIO" or re.fullmatch(r"[A-ZÀ-Ý’' ,.]+\s{5,}UVAGGIO", s):
            continue
        m = re.match(r"^(?P<body>.*?\S)\s{2,}(?:€\s*)?(?P<price>\d{1,4})$", line.rstrip())
        if not m:
            if _upper(s) and not re.search(r"\d", s) and len(s) < 60 and "GLOSSARIO" not in s:
                if re.search(r"VINI|SPUMANTI|CHAMPAGNE|ROS[ÈE]|DOLCI|PASSITI|BOTTIGLIE|CALIC|MAGNUM|FORMATI", s):
                    section, skip = s.title(), bool(re.search(r"PICCOL|CALIC|MEZZ|BICCHIER", s))
            continue
        if skip or col is None:
            continue
        body = m.group("body")
        a, b = col
        wine = body[:a - 1].strip() if len(body) > a else body
        rest = body[a - 1:] if len(body) > a else ""
        f = [t for _, t in _fields(rest)]
        if not f:
            continue
        mw = re.match(r"^(?P<w>.*?)\s*\d{1,2}(?:[.,]\d)?\s?°\s*(?P<p>.*)$", wine + " " + f[0] if len(f) and not _upper(f[0]) else wine)
        producer = f[0]
        grapes = " ".join(f[1:]) or None
        if wine and re.search(r"°\s*[A-Z]{2,}", wine):
            mm = re.match(r"^(?P<w>.*?°)\s*(?P<p>[A-ZÀ-Ý].*)$", wine)
            wine, grapes, producer = mm.group("w"), " ".join(f) or None, mm.group("p") + (" " + producer if _upper(producer) and grapes is None else "")
        wine = re.sub(r"\s*\d{1,2}(?:[.,]\d)?\s?°\s*$", "", wine)
        if not wine:
            continue
        rows.append(_mk(venue_id, section, wine, _titlecase(producer), s, _price(m.group("price")), grapes=grapes,
                        fmt=_fmt_of(wine)))
    return rows


CONTE_PRICE = re.compile(r"^(?P<body>.*?)\s*€\.?\s*(?P<price>\d{1,4}(?:[.,]\s?\d{2})?)\s*$")


def n26c_contematto(venue_id: str, raw: bytes) -> list[WineRow]:
    """Il Conte Matto (Trequanda): blocks 'Wine ’21 Appellation Grapes' /
    '“ Producer “ Az. Biologica   €. 90,00' (producer quoted), or, under a
    centred appellation heading ('Chianti Classico d.o.c.g.'), lines
    'Producer ’21 Az. Biologica   €. 40,00' (producer before the vintage,
    the wine is the appellation). Glasses, soft drinks and beer skipped."""
    rows, block, section, skip, app = [], [], "?", False, None
    year_rx = re.compile(r"\s?[’'‘]\s?(\d{2})\b|\s(?:19|20)\d{2}\b|\s(\d{2})\b(?=\s|$)")
    for line in _pdf_lines(raw):
        s = clean_space(line)
        if not s or PAGE_NO.match(s) or re.match(r"(?i)segue|follows", s):
            continue
        if re.search(r"(?i)/\s*(?:italian|french|foreign|sparkling|red|white|ros[eé]|sweet|dessert)\b|^vini |^calic|"
                     r"^bibite|^birr|^bevande|^magnum|^mezze", s) and "€" not in s and len(s) < 70:
            section, block, app = s.split("/")[0].strip(), [], None
            skip = bool(_skip(s) or _is_glass(s) or "(" in s)          # '( White wines )' = glasses
            continue
        m = CONTE_PRICE.match(s)
        if not m:
            indent = len(line) - len(line.lstrip())
            if indent >= 8 and not block and re.search(r"(?i)d\.o\.c|i\.g\.t|riserva|brunello|chianti|nobile|"
                                                       r"montalcino|bolgheri|orcia|montecucco|morellino", s):
                app = s
                continue
            block.append(s)
            continue
        if m.group("body"):
            block.append(m.group("body"))
        if not block or skip:
            block = []
            continue
        title, rest = block[0], " ".join(block[1:])
        block = []
        q = re.search(r"[“”\"]\s*([^“”\"]{2,40}?)\s*[“”\"]", rest)
        producer, guessed = (q.group(1) if q else None), False
        if producer is None:
            q2 = re.search(r"[“”\"]\s*([^“”\"]{2,40}?)\s*[“”\"]", title)
            if q2 and year_rx.search(title[:q2.start()]):
                producer, title = q2.group(1), title[:q2.start()].strip()
        title = re.sub(r"(?i)\s*\baz\.?\s*biolog\w*.*$|\s*\bbiodinamic\w*.*$", "", title)
        wine = _short_years(re.sub(r"[’'‘]\s(\d{2})\b", r"’\1", title))
        if producer is None and app:
            my = year_rx.search(title)
            head = title[:my.start()].strip() if my else title
            mm = re.match(r"^(?P<p>.*?)(?P<x>\s+(?:Ris\.?|Riserva|Gran Selezione).*)?$", head)
            producer = mm.group("p")
            yy = _year4(my.group(1) or my.group(2)) if my and (my.group(1) or my.group(2)) else (my.group(0).strip() if my else None)
            app_name = re.sub(r"(?i)\s*d\.o\.c\.?g?\.?|\s*o cru$", "", app).strip()
            wine = clean_space(f"{app_name} {mm.group('x') or ''} {title[my.end():] if my else ''} {yy or ''}")
            guessed = True
        rows.append(_mk(venue_id, section, wine, producer, f"{app or ''} | {title} | {rest} | {s}",
                        _price(m.group("price").replace(" ", "")), fmt=_fmt_of(title + " " + section), guessed=guessed))
    return rows


def n26c_pozzo(venue_id: str, raw: bytes) -> list[WineRow]:
    """Il Pozzo (Sant'Angelo in Colle), 'Selezione Enologica 2026': lines
    'Producer   2019/2018' followed (optionally) by a detail line 'Wine ·
    Grapes · Appellation' or a label ('VIGNA DEL FIORE'). Under appellation
    headings (Brunello di Montalcino…) the wine is the appellation plus the
    label. Upper-case one-line entries ('SOLDERA CASE BASSE IGT …') get a
    guessed producer. One row per vintage listed; no prices printed."""
    lines = [l for l in _pdf_lines(raw) if l.strip() and not re.match(r"(?i)\s*(?:produttori •|selezione enologica)", l)]
    rows, section, pend = [], "?", None
    sp = ProducerSplitter([l.strip() for l in lines if _upper(l.strip())])
    yrx = re.compile(rf"^(?P<p>.*?)\s{{2,}}(?P<y>{YEAR}(?:\s*/\s*{YEAR})*)\s*$")

    def flush():
        if not pend:
            return
        producer, years, detail = pend
        app = not re.search(r"(?i)^vini|rosat|orange|champagne|magnum|bollicin|spumant|^\?$|bolgheri e|franciacorta|trento",
                            section)
        guessed = False
        if detail:
            parts = [p.strip() for p in detail.split("·") if p.strip()]
            wine = " ".join(p for p in parts if not re.fullmatch(r"(?i)bio(?:dinamico)?|ø", p))
            if app:
                wine = f"{section} {wine}"
        elif re.search(r"\s[-–]\s", producer):
            producer, wine = [x.strip() for x in re.split(r"\s[-–]\s", producer, maxsplit=1)]
            producer = _titlecase(producer)
        elif _upper(producer) and len(producer.split()) > 2:
            wine, producer, guessed = sp.split(re.sub(r"\s*-\s*", " ", producer.replace("®", "")))
        else:
            wine = section if app else producer
        for y in (re.findall(YEAR, years) if years else [None]):
            rows.append(_mk(venue_id, section, wine, producer, f"{producer} {years or ''} | {detail or ''}", None,
                            year=y or "-", fmt=_fmt_of(section + " " + (detail or "")), guessed=guessed))

    for line in lines:
        s = line.strip()
        if re.match(r"^\S", line):                          # headings start at column 0
            if re.fullmatch(r"\d{1,3}", s):
                continue
            flush()
            pend = None
            if not re.search(r"(?i)continua", s):
                section = clean_space(s).title()
            else:
                section = clean_space(re.sub(r"(?i)\s*continua", "", s)).title()
            continue
        m = yrx.match(line.rstrip())
        if m:
            flush()
            pend = (m.group("p").strip(), m.group("y"), None)
        elif pend and pend[2] is None and not (_upper(s) and re.search(r"\s[-–]\s", s)):
            pend = (pend[0], pend[1], s)
        else:
            flush()
            pend = (s, None, None)
    flush()
    return rows


REGION_IMPORTERS = {
    "n26c_pozzo": n26c_pozzo,
    "n26c_contematto": n26c_contematto,
    "n26c_peniche": n26c_peniche,
    "n26c_poeti": n26c_poeti,
    "n26c_publius": n26c_publius,
    "n26c_pepenero": n26c_pepenero,
    "n26c_vecchianoce": n26c_vecchianoce,
    "n26c_mecenate": n26c_mecenate,
    "n26c_filippo": n26c_filippo,
    "n26c_martinatica": n26c_martinatica,
    "n26c_petriolo": n26c_petriolo,
    "n26c_giglio": n26c_giglio,
    "n26c_lordbyron": n26c_lordbyron,
    "n26c_materterrae": n26c_materterrae,
    "n26c_carter": n26c_carter,
    "n26c_piro": n26c_piro,
    "n26c_pesce": n26c_pesce,
    "n26c_landi": n26c_landi,
    "n26c_tribuna": n26c_tribuna,
    "n26c_ciambella": n26c_ciambella,
    "n26c_gusto": n26c_gusto,
    "n26c_emma": n26c_emma,
    "n26c_napule": n26c_napule,
    "n26c_nakai": n26c_nakai,
    "n26c_necci": n26c_necci,
}

REGION_FETCHERS: dict = {}
