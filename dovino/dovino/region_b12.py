"""Importers for batch 12 of Paolo's list of December 2026 (Trentino-Alto
Adige: Trento, Bolzano, the valleys and Lake Garda). Sources are in
sources_b12.json (ids ``n795_…`` to ``n835_…``).

Every importer has the usual signature ``fn(venue_id, raw) -> list[WineRow]``
and is registered in ``REGION_IMPORTERS`` under a ``b12_`` name. Paolo's
per-venue notes (skip glasses, half bottles, big formats, beer, spirits,
food) are applied in each importer; pipeline.keep_row removes the rest.
Fetchers (``fn(list_url) -> bytes``) go through shops._get (robots.txt,
same UA, 401/403/429 -> Blocked) with >= 1.5 s between requests.
"""
from __future__ import annotations

import json
import re
import time

import requests

from .model import WineRow
from .region_extra import _mk as _x_mk, _pdf_lines, _price, _tidy
from .roma import _sleep_for
from .roma import ZW_RX as ZW
from .shops import _format, _get, _pdf_text, _soup, _split_urls
from .textutil import clean_space, find_vintage

YEAR = r"(?:19[4-9]\d|20[0-3]\d)"
YEAR_RX = re.compile(rf"(?<!\d){YEAR}(?!\d)")
BIG_RX = re.compile(r"(?i)\bmagnum\b|jero[bh]oam|jéroboam|rehoboam|mathusalem|salmanazar|\b(?:1[,.]5|3|5|6)\s*l(?:t|itri)?\b\.?")
HALF_RX = re.compile(r"(?i)\b0?[,.]375\b|\b375\s*ml|\b37[,.]5\s*cl|\bhalf bottle|mezza bottiglia")


def _mk(venue_id, section, wine, producer, raw, price, **kw) -> WineRow:
    """region_extra._mk with the bottle size read from the name only (the raw
    line holds the price, and '€ 375,00' is not a half bottle)."""
    lm = re.search(r"\bl\.\s*0,(\d{3})\b", wine)
    kw.setdefault("fmt", int(lm.group(1)) if lm else _format(wine))
    return _x_mk(venue_id, section, wine, producer, raw, price, **kw)


def _pget(url: str, s: requests.Session) -> requests.Response:
    _sleep_for(url)
    r = _get(url, s)
    r.raise_for_status()
    return r


def _section_of(line: str, cur: str) -> str:
    """Map a heading to a type section; keep the current one otherwise."""
    t = line.lower()
    for words, name in [
        (("champagne", "champagner", "grandi etichette"), "Champagne"),
        (("bollicin", "spumant", "sparkling", "schaumw", "sekt", "metodo classico", "franciacorta",
          "trentodoc", "trento doc", "perlage"), "Bollicine"),
        (("rosat", "rosé wine", "rose wine", "roséw", "rosè", "rosewein", "roséwein"), "Rosati"),
        (("dolci", "dessert", "süßw", "süssw", "sweet", "passit", "muffa"), "Dolci"),
        (("bianch", "white", "weißw", "weissw"), "Bianchi"),
        (("rossi", "red wine", "rotw", "rosso"), "Rossi"),
    ]:
        if any(w in t for w in words):
            return name
    return cur


def _year_out(s: str) -> str:
    return _tidy(YEAR_RX.sub(" ", s))


# ==========================================================================
# 797 Ristorante Clesio (Grand Hotel Trento)
# ==========================================================================
DOC_TAIL = re.compile(r"^(.*\b(?:DOCG|DOC|IGT|DOP|IGP|TRENTODOC|DO|ADR|Riserva Superiore)\b\.?|.*\)\.?)\s+(\S.*)$")


def b12_clesio_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """'[2023]  Wine DOC   Producer   7|-   28 euro' (glass price column ignored);
    half bottles, 375 ml sweet wines, beer and drinks are skipped."""
    rows, section = [], "?"
    for l in _pdf_lines(raw):
        s = l.strip()
        if not s:
            continue
        if re.match(r"(?i)birre|beers|soft drink", s):
            break
        m = re.match(rf"^(?:({YEAR})\s+)?(.+?)\s+(?:(\d+|-)\s+)?(\d+)\s+euro$", s)
        if not m:
            if re.search(r"(?i)\b(wines?|vini|bottles)\b", s) and "/" in s and (section != "Mezze" or "(" in s):
                section = "Mezze" if "mezze" in s.lower() else _section_of(s, section)
            continue
        if section == "Mezze":
            continue
        year, body, price = m.group(1), m.group(2), m.group(4)
        parts = re.split(r"\s{2,}", body.strip())
        if len(parts) >= 2:
            wine, prod = " ".join(parts[:-1]), parts[-1]
        else:
            mm = DOC_TAIL.match(body)
            if not mm:
                continue
            wine, prod = mm.group(1), mm.group(2)
        pm = re.match(r"^(\([^)]*\)\.?)\s*(.+)$", prod)
        if pm:
            wine, prod = wine + " " + pm.group(1), pm.group(2)
        if HALF_RX.search(wine) or re.search(r"\(\s*(?:375|500)\s*ml\)", wine, re.I) and "375" in wine:
            continue
        rows.append(_mk(venue_id, section, wine.rstrip("."), prod, s, _price(price), year=year or "-"))
    return rows


# ==========================================================================
# 798 Il Sommelier (Trento)
# ==========================================================================
def _wine_dash_producer(body: str) -> tuple[str, str | None]:
    m = re.search(r"\s[-–]\s?|\s?[-–]\s", body)
    if not m:
        m = re.search(r"[-–]", body)
    if not m:
        return body, None
    return _tidy(body[:m.start()]), _tidy(body[m.end():]) or None


def b12_sommelier_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """'Wine – Producer [2021]   45€' lines, grapes '(…)' on the next line; a
    vintage may open the next line ('2020(100% pinot nero)')."""
    lines = [l for l in _pdf_lines(raw) if l.strip()]
    rows, section = [], "?"
    for i, l in enumerate(lines):
        s = l.strip()
        m = re.match(r"^(.+?)\s+(\d{2,4})\s*€$", s)
        if not m:
            if not s.startswith("(") and not re.search(r"\d", s) and len(s) < 50:
                section = _section_of(s, section)
            continue
        body = m.group(1)
        year = YEAR_RX.search(body)
        nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
        if not year:
            year = re.match(rf"^({YEAR})\s*\(", nxt)
        y = year.group(1) if year and year.re is not YEAR_RX else (year.group(0) if year else None)
        body = _year_out(body).rstrip(".")
        wine, prod = _wine_dash_producer(body)
        if not wine:                          # '2015- Cristal'
            wine, prod = prod or "", None
        if wine.lower() == "cristal" and not prod:
            prod = "Louis Roederer"
        grapes = re.sub(rf"^{YEAR}", "", nxt).strip()
        grapes = grapes[1:].split(")")[0] if grapes.startswith("(") else None
        rows.append(_mk(venue_id, section, wine, prod, s, _price(m.group(2)), year=y or "-", grapes=grapes))
    return rows




# ==========================================================================
# 800 Haselburg (Bolzano)
# ==========================================================================
HASEL_PRICE = re.compile(rf"\s+(?:(0,375|0,75|1,5|3|5|6|¼|½)\s*l)?\s*({YEAR})?\s+(\d{{1,3}}(?:\.\d{{3}})?,\d{{2}})\s*€\s*$")
HASEL_DESC = re.compile(r"(?i)\||\b(?:inox|barrique|tonneaux|anphora|amphora|biodynamisch|holz)\b")
HASEL_REGION = re.compile(r"^[A-ZÄÖÜ][\wäöüß]+ - [A-Z]\w+$")


def b12_haselburg_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Blocks: 'Wine d.o.c. [2022]', 'Producer - Village', ageing / grapes;
    prices on the right, one per format/vintage ('1,5 l 2019 97,00 €').
    Open wines and the aperitif glasses (until 'Schaumweine') are skipped, and
    every format other than 0,75 l (small bottles, magnums, jéroboams: Paolo);
    the alcohol-free section too."""
    rows, section, skip, hdr = [], "?", False, None
    block: list[tuple[str, tuple | None]] = []

    def flush():
        if not block:
            return
        name = block[0][0]
        prod = block[1][0] if len(block) > 1 and block[1][0] else None
        if prod:
            prod = re.split(r"\s+-\s*|\s*-\s+", prod)[0]
        texts = [b[0] for b in block[2:] if b[0]]
        grapes = " ".join(texts) or None
        for left, pr in block:
            if not pr or skip:
                continue
            fmt, year, price = pr
            if fmt and fmt != "0,75":
                continue
            ym = YEAR_RX.search(name)
            rows.append(_mk(venue_id, section, _year_out(name), prod, f"{name} | {left} {price}", _price(price),
                            year=year or (ym.group(0) if ym else "-"), grapes=grapes))
        block.clear()

    for l in _pdf_lines(raw):
        if not l.strip() or re.fullmatch(r"\s*\d{1,2}\s*", l):
            continue
        m = HASEL_PRICE.search(l)
        left = (l[:m.start()] if m else l).strip()
        pr = (m.group(1), m.group(2), m.group(3)) if m else None
        if not m and (" – " in left or re.fullmatch(r"(?i)magnum|j[ée]roboam|piwi vines", left)
                      or re.search(r"(?i)(?:vini|spumante) del castello|vino analcolico", left)):
            flush()
            hdr = None
            if re.search(r"(?i)offene weine|aperitiv|alkoholfrei", left):
                skip = True
            elif re.search(r"(?i)schaumweine", left) or (skip == "nonalc" and re.search(r"(?i)weine", left)):
                skip = False
            if re.search(r"(?i)alkoholfrei", left):
                skip = "nonalc"
            if re.search(r"(?i)weine|bollicine", left):
                section = _section_of(left.split("–")[-1], section)
            continue
        if not m and left.lower().startswith("cá del bosco selection"):
            flush()
            hdr = "Cà del Bosco"          # producer heading over the next items
            continue
        if hdr:
            if " – " in left or not m:
                hdr = None
            else:
                if not HASEL_DESC.search(left) and not skip and m.group(1) in (None, "0,75"):
                    ym = YEAR_RX.search(left)
                    rows.append(_mk(venue_id, section, _year_out(left), hdr, l.strip(), _price(m.group(3)),
                                    year=m.group(2) or (ym.group(0) if ym else "-")))
                continue
        if not left:
            if block:
                block.append(("", pr))
            continue
        ntext = len([b for b in block if b[0]])
        desc = HASEL_DESC.search(left) or (" I " in left and not re.search(rf"d\.o\.c|i\.g\.t|{YEAR}", left))
        if (ntext >= 3 or ntext == 2 and m and re.search(rf"(?i)d\.o\.|i\.g\.t|a\.o\.|{YEAR}|\bbrut\b", left)) \
                and not desc:
            flush()
            if not m and HASEL_REGION.match(left):
                continue
        block.append((left, pr))
    flush()
    return rows



# ==========================================================================
# 801 Le Segrete (Castel Hörtenberg, Bolzano)
# ==========================================================================
def b12_segrete_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """'PRODUCER; Wine, Denomination   € 35', grapes on the next line; a
    'DOCG' / 'Rhodaniennes IGP' tail may wrap onto the next line."""
    lines = [l.strip() for l in _pdf_lines(raw) if l.strip()]
    rows, section = [], "?"
    for i, s in enumerate(lines):
        m = re.match(r"^([^;]{2,60});\s*(.+?)\s+€\s*([\d.]+(?:,\d{2})?)$", s)
        if not m:
            if s == "AMPELEIA":
                section = "?"
            elif len(s) < 30 and not re.search(r"\d|,", s):
                section = _section_of(s, section)
            continue
        wine = m.group(2)
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        if re.search(r"\b(?:DOCG?|AOC|IGP|IGT)$", nxt) and len(nxt) < 30 and "%" not in nxt:
            wine += " " + nxt
        prod = re.sub(r"\s+ROS[ÉE]$", "", m.group(1))
        rows.append(_mk(venue_id, section, wine, prod, s, _price(m.group(3))))
    return rows


# ==========================================================================
# 803 Patio (Four Points by Sheraton, Bolzano)
# ==========================================================================
def b12_patio_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """'Label   Producer | Village   [glass |] bottle' columns. Upper-case
    headings are sections; in the South Tyrol sections the grape sub-heading
    ('Blauburgunder | Pinot Nero') is put before the label. Glass prices
    (the first of two) and the magnum selection are skipped (Paolo)."""
    rows, section, grape, other = [], "?", None, False
    for l in _pdf_lines(raw):
        s = l.strip()
        if not s:
            continue
        m = re.match(r"^(.+?)\s{2,}(.+?)\s{2,}(?:(\d+)\s*\|\s*)?(\d{2,4})$", s)
        if not m:
            if len(s) > 60:
                continue
            if _upper_line(s):
                section = "Magnum" if "MAGNUM" in s else _section_of(s, "?")
                other = bool(re.search(r"OTHER|EUROPEAN|ITALIAN|INTERNATIONAL", s))
                grape = None
            elif not other and not re.search(r"(?i)champagner|sekt|cuv[ée]e", s):
                grape = s.split("|")[-1].strip()
            else:
                grape = None
            continue
        if section == "Magnum":
            continue
        label, prod = m.group(1).split("|")[0].strip(), m.group(2).split("|")[0].split(",")[0].strip()
        wine = label
        if grape and grape.lower().split()[0] not in label.lower():
            wine = f"{grape} {label}"
        rows.append(_mk(venue_id, section, wine, prod, s, _price(m.group(4))))
    return rows


def _upper_line(s: str) -> bool:
    letters = [c for c in s if c.isalpha()]
    return len(letters) > 3 and all(c.isupper() for c in letters)


# ==========================================================================
# 807 Gloriette Guesthouse (Soprabolzano, Renon)
# ==========================================================================
GLOR_ROW = re.compile(rf"^(?P<name>.*?)\s{{2,}}(?:(?P<year>{YEAR}(?:/\d{{2,4}})?)\s{{2,}})?"
                      r"(?:(?P<fmt>(?:Magnum|Demi|Semi)\s*[\d,]+\s*l)\s+)?(?:(?P<prod>\S.*?)\s{2,})?"
                      r"(?P<price>\d{1,3}(?:\.\d{3})?)$", re.I)
RED_GRAPES = re.compile(r"(?i)blauburgunder|pinot noir|lagrein|vernatsch|magdalener|merlot|cabernet")


def b12_gloriette_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """'NAME (grapes) [2022]   [Magnum 1,5l]   Producer   49' columns; a name
    or producer may wrap onto a line of its own. Centred headings give the
    section; 'BIG AND SMALL BOTTLES', magnums and half bottles are skipped."""
    items: list[dict] = []
    section, stop, pending, prod_next = "?", False, None, None
    for l in _pdf_lines(raw):
        if not l.strip() or stop:
            continue
        m = GLOR_ROW.match(l)
        if m and (m.group("prod") or m.group("year")):
            if pending:
                if not m.group("prod"):
                    prod_next = pending
                elif items:
                    items[-1]["prod"] = f"{items[-1]['prod'] or ''} {pending}".strip()
                pending = None
            items.append({"name": _tidy(m.group("name")), "year": m.group("year"), "fmt": m.group("fmt"),
                          "prod": m.group("prod") or prod_next, "price": m.group("price"), "section": section,
                          "raw": l.strip()})
            prod_next = None
            continue
        s = l.strip()
        indent = len(l) - len(l.lstrip())
        if "BIG AND SMALL" in s:
            stop = True
            continue
        if indent == 0 and items:                    # wrapped name
            last = items[-1]
            if not last["name"]:
                last["name"] = s
            else:
                last["name"] += " " + s
            continue
        if re.fullmatch(r"[A-ZÄÖÜ][a-zäöüß´’]+", s) and s not in ("Veneto", "Trentino", "Champagner", "Rosè"):
            pending = s                               # wrapped producer (this item's or the next one's)
            continue
        if re.search(r"(?i)weisswein|white wine", s):
            section = "Bianchi"
        elif re.search(r"(?i)orange", s):
            section = "Orange"
        elif re.search(r"(?i)dessert|vino dolce", s):
            section = "Dolci"
        elif re.search(r"(?i)^ros[èé]$", s):
            section = "Rosati"
        elif RED_GRAPES.search(s) or section == "Rosati":
            section = "Rossi"
        elif re.search(r"(?i)schaumwein|champagner", s):
            section = "Bollicine"
        elif section == "Orange":
            section = "Bianchi"
    rows = []
    for it in items:
        if not it["name"] or it["fmt"] or BIG_RX.search(it["name"]) or HALF_RX.search(it["name"]):
            continue
        y = it["year"]
        year = y.split("/")[0] if y else (YEAR_RX.search(it["name"]).group(0) if YEAR_RX.search(it["name"]) else "-")
        wine = _year_out(re.sub(r"\s*\((?:[A-Z]{1,3}[-/,\s]*)+\)", " ", it["name"]))
        rows.append(_mk(venue_id, it["section"], wine, it["prod"], it["raw"], _price(it["price"]), year=year))
    return rows


# ==========================================================================
# 808 Hotel Spitaler (Frangarto, Appiano)
# ==========================================================================
def b12_spitaler_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """'Wine [2024]   32,50' then 'Producer / Village' on the next line. The
    hotel's own wines (block 'EIGENBAUWEINE …') have no producer line: the
    producer is the hotel's own winery. Alcohol-free wines and the 0,2 l
    piccolo are skipped (Paolo)."""
    rows, section, own, skip, last = [], "?", False, False, None
    for l in _pdf_lines(raw):
        s = l.strip()
        if not s:
            continue
        m = re.match(r"^(.+?)\s{2,}(\d{1,3}(?:\.\d{3})?,\d{2})$", s)
        if m:
            last = None
            if skip or re.search(r"(?i)\b0,2\s*l|piccolo", s):
                continue
            last = _mk(venue_id, section, _year_out(m.group(1)), "Spitaler" if own else None, s, _price(m.group(2)),
                       year=(YEAR_RX.search(m.group(1)).group(0) if YEAR_RX.search(m.group(1)) else "-"))
            rows.append(last)
            continue
        if "EIGENBAUWEINE" in s:
            own = True
            continue
        if s.startswith("Alle unsere Eigenbauweine"):
            own = False
            continue
        if last is not None and not last.producer and not _upper_line(s):
            last.producer = _tidy(re.split(r"\s+/\s+", s)[0])
            last.flags = [f for f in last.flags if f != "producer_missing"]
            last = None
            continue
        last = None
        if _upper_line(s) and "/" in s:
            if re.search(r"ALKOHOLFREI", s):
                skip = True
            elif re.search(r"SCHAUMWEIN|WEISSWEIN|ROTWEIN|ROSÉ|ROSEWEIN|ROSÈ|SÜSSWEIN|DESSERT", s):
                skip = False
                section = _section_of(s, section)
    return rows


# ==========================================================================
# 809 Osteria Platzegg (San Michele, Appiano)
# ==========================================================================
def b12_platzegg_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Grape column, then 'Label 25 | Producer', glass price, bottle price.
    The wine is grape + label; '25' is the vintage (2025). Glass prices are
    left out (Paolo); drinks after 'GETRÄNKE' are skipped."""
    rows, section, grape = [], "?", ""
    for l in _pdf_lines(raw):
        s = l.strip()
        if not s:
            continue
        if s.startswith("GETRÄNKE"):
            break
        if re.match(r"^[A-ZÄÖÜÉ]{3,}\s*\|", s):
            section = "Rosati" if s.startswith("ROSÉ") else _section_of(s.replace("ROT", "ROSSI"), section)
            grape = ""
            continue
        m = re.match(r"^(.*?)\s{2,}(?:([\d,]+)\s{2,})?(\d{2,3})$", l.rstrip())
        if not m:
            g = s.split("  ")[0] if not l.startswith(" ") else ""
            if g and not g.startswith("("):
                grape = g.split("|")[-1].strip()
            continue
        body = m.group(1)
        if not l.startswith(" "):
            parts = re.split(r"\s{2,}", body.strip(), maxsplit=1)
            if len(parts) == 2:
                grape, body = parts[0].split("|")[-1].strip(), parts[1]
        body = body.strip()
        label, _, prod = body.partition("|")
        ym = re.search(r"\s(\d{2}|20\d{2})\b(?!\s*%)", label)
        year = (ym.group(1) if len(ym.group(1)) == 4 else f"20{ym.group(1)}") if ym else "-"
        label = _tidy(label[:ym.start()] + label[ym.end():]) if ym else _tidy(label)
        if re.search(r"(?i)sekt|spumante|franciacorta|prosecco", grape):
            wine = label if "prosecco" not in grape.lower() else f"Prosecco {label}"
        elif grape.lower().split()[0] in label.lower() if grape else True:
            wine = label
        else:
            wine = f"{grape} {label}"
        if not prod and label.startswith("Agostinetto"):
            prod = "Agostinetto"
        sec = "Bollicine" if re.search(r"(?i)sekt|spumante|franciacorta|prosecco", grape) else section
        rows.append(_mk(venue_id, sec, wine, prod or None, s, _price(m.group(3)), year=year))
    return rows


# ==========================================================================
# 810 Hotel Ariston (Madonna di Campiglio)
# ==========================================================================
ARI_PRICE = re.compile(r"\s*(?:(\d{2})cl\s+)?(?:♡\s*)?(?:Bio\s*)?(\d{1,4}(?:,\d{1,2})?(?:\+iva)?)\s*€\s*$")
ARI_BEER = re.compile(r"(?i)birr|\bbier\b|beer|\blager\b|\bipa\b|weizen|analcolic")


def b12_ariston_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """'Wine Denomination 2023 altitude | grapes   ♡ Bio 33 €' (the price may
    sit on the next line), then 'PRODUCER, Village - Region'. Only the 75 cl
    price is kept (50/25 cl carafes skipped); beer and water at the end."""
    L = [l.rstrip() for l in _pdf_lines(raw) if l.strip()]
    rows, section, i = [], "?", 0
    while i < len(L):
        s = L[i].strip()
        if re.match(r"(?i)^(le bollicine|i vini bianchi|i vini rossi di territorio)$", s):
            section = _section_of(s, section)
            i += 1
            continue
        if s == "Vini Dolci" or s.startswith("L’ultimo bicchiere"):
            section = "SKIP" if s == "Vini Dolci" else "?"     # sweet wines are served by the glass only
            i += 1
            continue
        m = ARI_PRICE.search(s)
        item = price = None
        if m and s[:m.start()].strip():
            item, price, fmt, nxt = s[:m.start()], m.group(2), m.group(1), i + 1
        elif not m and i + 1 < len(L) and ARI_PRICE.fullmatch(L[i + 1].strip()) and not re.match(r"Agg\.", s):
            mm = ARI_PRICE.fullmatch(L[i + 1].strip())
            item, price, fmt, nxt = s, mm.group(2), mm.group(1), i + 2
        if item is None or (fmt and fmt != "75") or nxt >= len(L):
            i += 1
            continue
        ptxt = L[nxt].strip()
        pm = ARI_PRICE.search(ptxt)
        if pm:
            ptxt = ptxt[:pm.start()]
            n2 = L[nxt + 1].strip() if nxt + 1 < len(L) else ""
            m2 = ARI_PRICE.search(n2)
            if pm.group(1) == "50" and m2 and m2.group(1) == "25" and n2[:m2.start()].strip():
                nxt += 1
                ptxt = n2[:m2.start()]
        prod = re.split(r",|\s[-–]\s", ptxt)[0].strip()
        name = re.sub(r"^Δ\s*", "", item.strip())
        grapes = None
        if "|" in name:
            name, grapes = name.split("|", 1)
        name = re.sub(r"\s\d{3,4}(?:\s*-\s*\d{3,4})?\s*(?:m|metri)\b.*$", "", name)
        ym = YEAR_RX.search(name)
        i = nxt + 1
        if ARI_BEER.search(f"{item} {ptxt}") or section == "SKIP":
            continue
        amount = _price(price.replace("+iva", ""))
        if "+iva" in price and amount:            # printed net of VAT: add the 22 % Italian VAT
            amount = round(amount * 1.22, 2)
        r = _mk(venue_id, section, _year_out(name), prod or None, f"{item} | {ptxt}", amount,
                year=ym.group(0) if ym else "-", grapes=_tidy(grapes) if grapes else None)
        if "+iva" in price:
            r.flags.append("price_plus_vat")
        rows.append(r)
    return rows


# ==========================================================================
# 811 Cascina Zeledria (Madonna di Campiglio)
# ==========================================================================
ZEL_KNOWN = ["Istituto Agrario San Michele", "Istituto Agrario S. Michele", "Istituto Agrario", "De Vescovi Ulzbach",
             "De Vescovi", "De Tarczal", "Maso Salengo", "Grigoletti", "Foradori", "Muri Gries", "Abazia di Novacella",
             "Abbazia di Novacella", "Novacella", "Hofstatter", "Cantine Tramin", "Tramin", "Casimiro Poli", "Casimiro",
             "Marchesi Gonzaga", "Bossi Fedrigotti", "Cantine Mori", "Cantine Ruffino", "Tenute Lunelli", "Lunelli",
             "Mezzolombardo", "Mezzacorona", "Colli Zugna", "Franz Haas", "Franzhaas", "Gottardi", "Dalzocchio",
             "Roverè della Luna", "Martinelli", "Poderi Moretti", "Gaja", "Ceretto", "Antinori", "Frescobaldi",
             "Lageder", "Elena Walch", "Cesconi", "Pojer e Sandri", "Pojer & Sandri", "Ferrari", "Prepositura",
             "Betta", "Marchesi di Barolo", "Fontana Fredda", "Santa Sofia", "Bertani", "Montresor",
             "Capitel della Crosara", "Tenute Folonari", "Ruffino", "Mazzi", "Zyme", "Revì", "Val D'Oca",
             "Francesco Moser", "Moser"]
ZEL_HOUSES = {"g.h. mumm": "G.H. Mumm", "mòet chandon": "Moët & Chandon", "don perignon": "Moët & Chandon",
              "veuve cliquot ponsardin brut": "Veuve Clicquot", "louis roederer": "Louis Roederer",
              "cristal": "Louis Roederer"}
ZEL_TAIL = re.compile(r"(?i)\s+(?:riserva|ris\.?|magnum.*|z\*|\"[^\"]*\"|\([^)]*\)|edizione stella alpina|da 0[.,]5\s*l)$")


def _suffix_producer(name: str, known: list[str]) -> tuple[str, str | None]:
    """'Pinot nero Mazon Hofstatter riserva' -> ('Pinot nero Mazon riserva', 'Hofstatter')."""
    for k in known:
        m = re.search(rf"(?i)(?:^|\s){re.escape(k)}(?=\s|$)", name)
        if m and name[:m.start()].strip():
            return _tidy(name[:m.start()] + " " + name[m.end():]), k
        if m and name[m.end():].strip():               # 'Mach riserva Istituto…' / 'Casimiro Trentodoc'
            return _tidy(name[m.end():]), k
    return name, None


def b12_zeledria_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """'Wine Label Producer   30,00 €' per line, grape sub-headings, upper-case
    sections. The producer is cut off the name when it is one of the cellars
    on the list (ZEL_KNOWN). Half bottles, house wine carafes and magnums are
    skipped (Paolo: no glasses, carafes, spirits or half bottles)."""
    rows, section, skip = [], "?", False
    for l in _pdf_lines(raw):
        s = l.strip()
        if not s:
            continue
        m = re.match(r"^(.+?)\s{2,}(\d{1,3}(?:\.\d{3})?,\d{2})\s*€$", s)
        if not m:
            if _upper_line(s):
                section = ("Rossi" if "RED" in s else "Bianchi" if "WHITE" in s
                           else _section_of(s, section))
                skip = False
            elif re.search(r"(?i)bottiglie da ml|house wine", s):
                skip = True
            elif skip and len(s) < 40:
                skip = False
            continue
        name = m.group(1)
        if skip or BIG_RX.search(name) or HALF_RX.search(name) or re.search(r"(?i)\b1/[24]\s*l|\b1 l\.|per glass", name):
            continue
        wine, prod = _suffix_producer(name, ZEL_KNOWN)
        wine = re.sub(r"\s+z\*$", "", wine)
        if wine.startswith("(") and wine.endswith(")"):
            wine = wine[1:-1].capitalize()
        if not prod and name.lower() in ZEL_HOUSES:
            prod = ZEL_HOUSES[name.lower()]
        rows.append(_mk(venue_id, section, wine, prod, s, _price(m.group(2))))
    return rows


# ==========================================================================
# 812 Patascoss (Madonna di Campiglio)
# ==========================================================================
IT_REGIONS = re.compile(r"(?i)^(piemonte|toscana|lombardia|veneto|friuli|trentino|alto adige|emilia|romagna|marche|"
                        r"umbria|lazio|abruzzo|campania|puglia|basilicata|calabria|sicilia|sardegna|liguria|"
                        r"valle d.aosta|molise|francia|austria|germania|slovenia|spagna|jura|borgogna|loira)\b.*$")


def b12_patascoss_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """'Producer, Wine “Label” 2022[, Region]   €50'. The 'MESCITA - BY THE
    GLASS' blocks are skipped until 'BOTTIGLIA'."""
    rows, section, skip = [], "?", False
    for l in _pdf_lines(raw):
        s = l.strip()
        if not s:
            continue
        m = re.match(r"^(.+?)\s{2,}€\s*(\d{1,4})$", s)
        if not m:
            if re.match(r"(?i)mescita", s):
                skip = True
            elif re.match(r"(?i)bottigli", s):
                skip = False
            elif _upper_line(s) or re.match(r"(?i)spumant", s):
                if re.search(r"(?i)spumant|bollicin|champagne|vini rossi|vini bianchi|rosat|dolc|orange", s):
                    section = _section_of(s, section)
            continue
        if skip:
            continue
        body = m.group(1)
        parts = [p.strip() for p in body.split(",")]
        if len(parts) >= 3 and IT_REGIONS.match(parts[-1]):
            parts = parts[:-1]
        if len(parts) >= 2:
            prod, wine = parts[0], ", ".join(parts[1:])
        else:
            prod, wine = None, body
            for k, v in (("Giulio Ferrari", "Ferrari"), ("Krug", "Krug"), ("Terlaner", "Kellerei Terlan")):
                if body.startswith(k):
                    prod = v
        ym = YEAR_RX.search(wine)
        rows.append(_mk(venue_id, section, _year_out(wine), prod, s, _price(m.group(2)),
                        year=ym.group(0) if ym else "-"))
    return rows


# ==========================================================================
# 818 Notte (Tevini Dolomites Charming Hotel, Daolasa)
# ==========================================================================
def b12_tevini_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """'633   Wine - [1,5 lt -] Producer   2019|s.a.   € 140,00', grapes on
    the next line. Upper-case centred headings give the section; everything
    after 'SOFT DRINKS' (glasses, beer, spirits) is skipped."""
    rows, section = [], "?"
    lines = _pdf_lines(raw)
    for i, l in enumerate(lines):
        s = l.strip()
        if not s:
            continue
        if s == "SOFT DRINKS":
            break
        m = re.match(rf"^(\d{{1,4}})\s{{2,}}(.+?)\s{{2,}}({YEAR}|s\.a\.|n\.v\.)\s+€\s*([\d.]+,\d{{2}})$", s)
        if not m:
            if _upper_line(s) and re.search(r"CHAMPAGNE|SPUMANTI|VINI ", s):
                section = _section_of(s, section)
            continue
        body = m.group(2)
        wine, prod = body, None
        if " - " in body:
            wine, prod = body.rsplit(" - ", 1)
        if " - " in wine and re.search(r"(?i)\d\s*(?:lt|ml|l)\b", wine.rsplit(" - ", 1)[1]):
            wine, fmt = wine.rsplit(" - ", 1)
            wine += f" {fmt}"
        if BIG_RX.search(wine) or HALF_RX.search(wine):
            pass                                         # formats are kept; Paolo asks to skip glasses only
        grapes = next((x.strip() for x in lines[i + 1:i + 4] if x.strip()), None)
        if grapes and re.match(r"^\d{1,4}\s", grapes):
            grapes = None
        rows.append(_mk(venue_id, section, wine, prod, s, _price(m.group(4)),
                        year=m.group(3) if m.group(3)[0].isdigit() else "-", grapes=grapes))
    return rows


# ==========================================================================
# 821 Tobià de Zeli (Alba di Canazei)
# ==========================================================================
def b12_tobia_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """'Wine “Label” DOC   Producer   2019|S.A.   55' columns. The list starts
    with glasses, Coravin glasses, half bottles and big formats: reading starts
    at the 'Vini Spumanti' heading. Half bottles and big formats inside the
    main list are skipped too, and wines repeated between sections are read
    once (Paolo)."""
    rows, section, started, seen = [], "?", False, set()
    for l in _pdf_lines(raw):
        s = l.strip()
        if not s:
            continue
        if not started:
            started = s == "Vini Spumanti"
            if not started:
                continue
        m = re.match(r"^(.+?)\s{2,}(.+?)\s+(" + YEAR + r"|S\.?A\.?|[’'‘]\d{2}\s*-\s*[’'‘]\d{2})\s+(\d{1,4}(?:[.,]\d{2})?)$", s)
        if not m:
            if re.fullmatch(r"(?i)(vini )?(spumanti|bollicine|champagnes?|bianchi|rosati|rossi|da dessert)", s.replace("Vini da", "Vini da")):
                section = _section_of(s.replace("da Dessert", "Dolci"), section)
            continue
        wine, prod, y, price = m.group(1), m.group(2), m.group(3), m.group(4)
        mm = re.match(r"^(.*\S)\s{2,}(\S.*)$", wine)          # a long name pushes the producer column
        if not prod.strip() and mm:
            wine, prod = mm.groups()
        if BIG_RX.search(wine) or HALF_RX.search(wine) or re.search(r"(?i)\d[,.]5\s*l\b|0,375", wine):
            continue
        year = y if re.fullmatch(YEAR, y) else "-"
        key = (wine.lower(), prod.lower(), year)
        if key in seen:
            continue
        seen.add(key)
        rows.append(_mk(venue_id, section, wine, prod, s, _price(price), year=year))
    return rows


# ==========================================================================
# 823 El Pael (Canazei)
# ==========================================================================
PAEL_TAIL = re.compile(rf"(?:\s(?P<fmt>Magnum|Doppio\s+M(?:G|agnum)[^0-9]*?(?:3,0 l\.)?|Jeroboam|\d+(?:,\d+)?\s*lt?\.?|0,375))?"
                       rf"\s+(?P<year>{YEAR}|SA)?\s*(?P<price>\d{{1,4}})$")


def b12_pael_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """'Wine > Producer, Village   [Magnum]  2019|SA   57'. A wine with
    several vintages has the 'Wine > Producer' line then 'Vendemmia 2016  345'
    lines; the Burlotto Barolo collection names the producer once. Glasses
    (Coravin, wine of the month) have no '>' and are skipped, so are all big
    formats and half bottles (Paolo)."""
    rows, section, cur, coll = [], "?", None, None
    for l in _pdf_lines(raw):
        s = l.strip()
        if not s or s.startswith("NB:"):
            continue
        vm = re.match(rf"^Vendemmia\s+({YEAR})\s+(?:(Magnum|Doppio.*?|\d+ lt)\s+)?(\d{{1,4}})$", s)
        if vm:
            if cur and not vm.group(2):
                rows.append(_mk(venue_id, section, cur[0], cur[1], s, _price(vm.group(3)), year=vm.group(1)))
            continue
        if ">" in s:
            left, _, right = s.partition(">")
            left = left.strip()
            am = re.search(r"(?i)azienda\s+(.+)$", left)
            if am:                                      # 'La nostra collezione di Barolo dell'azienda Burlotto > Verduno'
                coll, cur = am.group(1).strip(), None
                continue
            coll = None
            pm = PAEL_TAIL.search(right)
            if pm and (pm.group("year") or len(pm.group("price")) >= 2) and re.search(r"\s\d{1,4}$", right):
                prod = right[:pm.start()].strip()
                prod = re.split(r",", prod)[0].strip()
                cur = None
                if pm.group("fmt") or HALF_RX.search(left) or BIG_RX.search(prod):
                    continue
                y = pm.group("year")
                rows.append(_mk(venue_id, section, left, prod or None, s, _price(pm.group("price")),
                                year=y if y and y != "SA" else "-"))
            else:
                prod = right.split(",")[0].strip()
                if not prod and re.search(r"Ferrari|Lunelli", left):
                    prod = "Ferrari"
                cur = (left, prod or None)
            continue
        if coll and re.match(r"^Barolo\b", s) and not re.search(r"\d", s):
            cur = (s, coll)
            continue
        if re.match(r"^Dal?l?[ae]?\s.*\(\w+\)$", s):              # 'Dalla Nahe (Germania)'
            cur = None
            section = "Rossi" if "Bordeaux" in s else ("Bianchi" if section == "?" else section)
            continue
        if s == "GRANDI FORMATI":
            section, cur = "?", None                  # then foreign whites, then (from Bordeaux) foreign reds
            continue
        if _upper_line(s) or re.match(r"(?i)^bollicine", s):
            coll = None
            cur = None
            if not re.search(r"MESCITA|CORAVIN|GIORNO|CONSIGLIO|PROPOSTI", s):
                section = _section_of(s, section)
    return rows


# ==========================================================================
# 826 InAlto Alfio Ghezzi (Col Margherita, Moena)
# ==========================================================================
GRAPE_LINE = re.compile(r"(?i)^(?:(?:chardonnay|pinot|nero|noir|bianco|blanc|grigio|gris|meunier|riesling|sauvignon|"
                        r"m[üu]ller|thurgau|kerner|sylvaner|nosiola|teroldego|lagrein|schiava|merlot|cabernet|franc|"
                        r"nebbiolo|sangiovese|barbera|corvina\w*|rondinella|molinara|syrah|grenache|gamay|chenin|"
                        r"aligot[eè]|gew[üu]rztraminer|traminer|moscato|giallo|rosa|glera|petit|verdot|manseng|"
                        r"incrocio|manzoni|solaris|souvignier|bronner|johanniter|ribolla|gialla|trebbiano|garganega|"
                        r"vermentino|erbaluce|marzemino|rebo|enantio|veltliner|gr[üu]ner|savagnin|ploussard|trousseau|"
                        r"carmen[eè]re|altre|uve|varie|e|ed|di|del|resistenti|piwi|nerello|mascalese|frappato|"
                        r"sagrantino|aglianico|malvasia|friulano|furmint|cortese|arneis|timorasso|pecorino|fiano|greco|"
                        r"\d+\s*%|%)[\s,/&+]*)+$")
INALTO_PRICE = re.compile(r"(?:\s|^)(\d{1,4}(?:\.\d{3})?,\d{2})\s*$")


def b12_inalto_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Producer line, then 'Wine | 2019 [| Magnum 1,5 lt]   sboccatura 2025
    60,00' items (the price may sit on the next line, or just above), grapes
    under the sparkling wines. The first sparkling pages (Ferrari, Maso
    Martis) name the house with a logo only: those labels are mapped here.
    Big formats are skipped (Paolo; no glasses on this list)."""
    rows, section = [], "?"
    for page in _pdf_text(raw).split("\f"):
        prod = None
        items: list[dict] = []
        pending = None
        for l in page.splitlines():
            l = ZW.sub("", l).rstrip()
            s = l.strip()
            if not s or re.fullmatch(r"\d{1,2}", s):
                continue
            if re.fullmatch(r"SPUMANTI|CHAMPAGNE|VINI BIANCHI|VINI ROSSI", s):
                section = _section_of(s, section)
                continue
            pm = INALTO_PRICE.search(l)
            if "|" in s:
                name = s[:pm.start()].strip() if pm else s
                name = re.sub(r"\s+(?:sboccatura\s+(?:\d{2}/)?|\d{2}/)" + YEAR + r"\s*$", "", name).strip()
                it = {"name": name, "price": pm.group(1) if pm else None, "prod": prod, "raw": s}
                if not it["price"] and pending:
                    it["price"], pending = pending, None
                items.append(it)
                continue
            if pm and not s[:pm.start()].strip(" sboccatur0123456789/"):
                if items and not items[-1]["price"]:
                    items[-1]["price"] = pm.group(1)
                else:
                    pending = pm.group(1)
                continue
            if l.startswith(" ") or GRAPE_LINE.match(s) or "%" in s:
                continue                                 # centred grape / region heading, or a grape line
            prod = s
        for it in items:
            if not it["price"] or BIG_RX.search(it["name"]) or re.search(r"(?i)\d[,.]5\s*lt", it["name"]):
                continue
            parts = [p.strip() for p in it["name"].split("|")]
            ym = next((YEAR_RX.search(p) for p in parts[1:] if YEAR_RX.search(p)), None)
            wine = " ".join(p for p in parts if not re.fullmatch(rf"(?i)s\.a\.?|{YEAR}", p))
            wine = _year_out(wine) if ym else wine
            pr = it["prod"]
            if not pr:
                if re.match(r"(?i)maximum|perl[ée]|riserva lunelli|giulio ferrari", wine):
                    pr = "Ferrari"
                elif any("Martis" in x["name"] for x in items):
                    pr = "Maso Martis" if "AL + MA" not in wine else None
            rows.append(_mk(venue_id, section, wine, pr, it["raw"], _price(it["price"]),
                            year=ym.group(0) if ym else "-"))
    return rows


# ==========================================================================
# 813 Cantina del Suisse (Madonna di Campiglio)
# ==========================================================================
def b12_suisse_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """'NAME IN CAPITALS   [glass]   bottle' then 'Producer - Village' and
    'Uvaggio: …'. Headings 'Rossi Trentini', 'Bianchi …', 'Spumanti' give the
    section; where two prices are printed the first is the glass. Big formats
    and spirits are skipped (Paolo)."""
    rows, section, last, prev = [], "?", None, ""
    for l in _pdf_lines(raw):
        s = l.strip()
        if not s:
            continue
        m = re.match(r"^(.+?)\s+(?:(\d{1,3},\d{2})\s+)?(\d{1,4}(?:\.\d{3})?,\d{2})$", s)
        p_up, prev = prev, (s if _upper_line(s) and not m else "")
        if m and _upper_line(m.group(1)):
            last = None
            name = m.group(1).strip()
            if re.fullmatch(r"TRENTODOC|DOCG?|FRANCIACORTA", name) and p_up:
                name = f"{p_up} {name}"
            if BIG_RX.search(name) or HALF_RX.search(name):
                continue
            last = _mk(venue_id, section, name, None, s, _price(m.group(3)))      # glass price left out (Paolo)
            rows.append(last)
            continue
        if re.match(r"(?i)^(rossi|bianchi|rosati|spumanti|champagne|bollicine|dolci|vini da dessert|passiti)\b", s):
            section = "SKIP" if re.match(r"(?i)distillat|grapp", s) else _section_of(s, section)
            last = None
            continue
        if re.match(r"(?i)^(distillati|grappe|amari|liquori|birre|grandi formati)", s):
            section, last = "SKIP", None
            continue
        if len(s) < 90 and re.search(r"(?i)passit|tardiv|dessert|vini dolci", s):
            section, last = "Dolci", None
            continue
        if last is not None and not last.producer and not s.lower().startswith(("uvaggio", "uviaggio", "vaggio")) \
                and not re.match(r"^\d", s) and not _upper_line(s):
            last.producer = _tidy(re.split(r"\s*-\s+|\s+-\s*|,", s)[0])
            last.flags = [f for f in last.flags if f != "producer_missing"]
    return [r for r in rows if r.section != "SKIP"]


# ==========================================================================
# 822 Wine & Dine (Hotel Croce Bianca, Canazei)
# ==========================================================================
def b12_crocebianca_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """'Wine (grapes)   Producer   2019|s.a.   € 85' columns; more vintages of
    the same wine follow as '2020   € 90' lines. The opening 'I NOSTRI
    MAGNUM' block and every magnum / jéroboam are skipped (Paolo); dessert
    wines keep the bottle price ('€ 40 - € 10': bottle - glass)."""
    rows, section, cur, skip = [], "?", None, True
    for l in _pdf_lines(raw):
        s = l.strip()
        if not s:
            continue
        if re.match(r"^(CHAMPAGNES|SPUMANTI|VINI BIANCHI|VINI ROSSI|VINI ROSATI|VINI DA DESSERT)\b", s):
            skip = False
            section = _section_of(s.replace("DA DESSERT", "DOLCI"), section)
            cur = None
            continue
        if skip:
            continue
        cm = re.match(rf"^({YEAR}|s\.a\.)\s+€\s*([\d.]+)$", s)
        if cm and cur:
            rows.append(_mk(venue_id, section, cur[0], cur[1], s, _price(cm.group(2)),
                            year=cm.group(1) if cm.group(1)[0].isdigit() else "-"))
            continue
        m = re.match(rf"^(.+?)\s{{2,}}(.+?)\s+(?:(\d+(?:,\d)?cl)\s+)?({YEAR}(?:/\d{{2,4}})?|s\.a\.|\d{{2}}/\d{{2}})?\s*€\s*([\d.]+)(?:\s*-\s*€\s*[\d.,]+)?$", s)
        if not m:
            cur = None
            continue
        wine, prod = m.group(1), m.group(2)
        if re.search(r"(?i)magnum|jeroboam|\b\d\s*lit", wine + " " + prod):
            cur = None
            continue
        wine = _tidy(re.sub(r"\s*\(([^)]*%[^)]*|[^)]*\s[-e]\s[^)]*)\)", " ", wine))
        y = m.group(4)
        cur = (wine, prod)
        rows.append(_mk(venue_id, section, wine, prod, s, _price(m.group(5)),
                        year=y[:4] if y and re.match(YEAR, y) else "-", fmt=_format(m.group(3) or wine)))
    return rows


# ==========================================================================
# 830 Osteria Le Servite (San Giorgio, Arco)
# ==========================================================================
SERV_RX = re.compile(r"^(?P<label>.+?)\s*[-–]\s?(?P<denom>[^-–]{3,}?)\s?[-–]\s*(?P<prod>.+?)"
                     r"(?:\s*[-–]\s?(?P<prov>[A-Z]{2})\s?[-–]?)?$")


def b12_servite_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """'Label, 2018, extra brut -Trento d.o.c.- Producer -TN-   €44', grapes
    on the next line, older vintages as '2016   €120' lines; 'Magnum' lines
    are other formats and are skipped."""
    rows, section, cur = [], "?", None
    for l in _pdf_lines(raw):
        s = l.strip()
        if not s or "goodwineitaly" in s:
            continue
        if re.fullmatch(r"(?i)metodo classico|charmat.*|pet-nat.*|i vini (bianchi|rosati|rossi|dolci).*", s):
            section = "Bollicine" if re.match(r"(?i)metodo|charmat|pet", s) else _section_of(s, section)
            cur = None
            continue
        m = re.match(r"^(.+?)\s+€\s*(\d{1,4})$", s)
        if not m:
            continue
        body, price = m.group(1).strip(), m.group(2)
        if re.fullmatch(YEAR, body):
            if cur:
                rows.append(_mk(venue_id, section, cur[0], cur[1], s, _price(price), year=body))
            continue
        if re.fullmatch(r"(?i)magnum|jeroboam|\d[,.]?\d*\s*l", body):
            continue
        sm = SERV_RX.match(body)
        if sm:
            label, prod = sm.group("label"), sm.group("prod").strip(" -–")
            wine = f"{label.rstrip(' ,')} {sm.group('denom').strip()}"
        else:
            wine, prod = body, None
        ym = YEAR_RX.search(label if sm else body)
        extra = ""
        if prod and "(" in prod:
            prod, _, extra = prod.partition("(")
            extra = f" ({extra}"
        prod = re.sub(r"\s*-[A-Z]{2}-?\s*$", "", prod or "").strip(" -") or None
        wine = _tidy(re.sub(rf",\s*{YEAR}(?:/{YEAR})?\s*,?", ",", wine)).strip(" ,")
        wine = _year_out(wine)
        wine = re.sub(r"\s*,\s*", ", ", wine) + extra
        cur = (wine, prod or None)
        rows.append(_mk(venue_id, section, wine, prod or None, s, _price(price), year=ym.group(0) if ym else "-"))
    return rows


# ==========================================================================
# 833 La Capannina (Du Lac et Du Parc, Riva del Garda)
# ==========================================================================
def b12_capannina_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """'WINE NAME   [glass]   bottle' then 'PRODUCER   Grapes' (the price can
    be printed on the producer line instead). Where a glass and a bottle
    price are printed the bottle is the last; in 'I SUGGERIMENTI' the columns
    are 0,75 l and magnum, so the first is kept. Half bottles are skipped and
    wines repeated in the suggestions are read once (Paolo)."""
    rows, section, sugg, pend, seen = [], "?", False, None, set()
    PR = re.compile(r"\s{2,}(?:(\d{1,3},\d{2})\s+)?(\d{1,4}(?:\.\d{3})?,\d{2})$")

    def emit(name, prod, prices, raw_line):
        g, b = prices
        price = (g or b) if sugg else b
        if HALF_RX.search(name) or not price:
            return
        key = (name.lower(), (prod or "").lower())
        if key in seen:
            return
        seen.add(key)
        rows.append(_mk(venue_id, section, name, prod, raw_line, _price(price)))

    for l in _pdf_lines(raw):
        s = l.strip()
        if not s:
            continue
        if re.fullmatch(r"(SPARKLING WINES|WHITE WINES|ROSÉ WINES|RED WINES|VINI DOLCI)", s):
            section, sugg, pend = _section_of(s.replace("VINI DOLCI", "DOLCI"), section), False, None
            continue
        if s == "I SUGGERIMENTI":
            sugg, section, pend = True, "?", None
            continue
        if re.match(r"(?i)^(flûte|glass|0,75 l|magnum 1,5)", s) or s in ("AND CHAMPAGNES", "DELLA CAPANNINA"):
            continue
        m = PR.search(s)
        text = s[:m.start()].strip() if m else s
        if pend is None:
            if _upper_line(text) and not re.fullmatch(r"TRENTO D\.O\.C\.|FRANCIACORTA|CHAMPAGNE|PROSECCO", text):
                pend = (text, (m.group(1), m.group(2)) if m else (None, None), s)
            elif re.fullmatch(r"CHAMPAGNE|FRANCIACORTA|PROSECCO|TRENTO D\.O\.C\.", text):
                section = "Champagne" if text == "CHAMPAGNE" else "Bollicine"
            continue
        name, prices, raw_line = pend
        prod = re.split(r"\s{2,}", text)[0]
        if m and not prices[1]:
            prices = (m.group(1), m.group(2))
        emit(name, prod, prices, f"{raw_line} | {s}")
        pend = None
    return rows


# ==========================================================================
# 796 Green Tower (Trento) - SP Page Builder price lists
# ==========================================================================
def b12_greentower_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """SP Page Builder 'pricelist' addons: title = wine, content = producer
    (sometimes 'Wine, Producer (grapes)' in the title), price '€30'. The
    heading addons between them ('TRENTO DOC', 'CHAMPAGNE', 'TEROLDEGO')
    give the section or the grape."""
    soup = _soup(raw)
    rows, section = [], "?"
    for el in soup.select("div.sppb-addon-text-block, div.sppb-addon-pricelist, div.sppb-addon-header, "
                          "h1.sppb-addon-title, h2.sppb-addon-title, h3.sppb-addon-title, h4.sppb-addon-title"):
        if el.find_parent(class_="sppb-addon-pricelist") is not None:
            continue
        if "sppb-addon-pricelist" not in (el.get("class") or []):
            t = clean_space(el.get_text(" "))
            if t and len(t) < 40 and not t.startswith("GODITI"):
                sec = _section_of(t.replace("VINI ROSE'", "ROSATI").replace("ROSSO", "ROSSI"), "")
                if sec:
                    section = sec
                elif re.search(r"(?i)mer?zemino|teroldego|lagrein|merlot|cabernet|schiava|pinot nero|rebo|uvaggi rossi|barolo|"
                               r"amarone|toscana|piemonte|veneto", t):
                    section = "Rossi"
                elif re.search(r"(?i)nosiola|chardon|pinot grigio|pinot bianco|m[üu]ller|sauvignon|gew[üu]rz|uvaggi bianchi|monovitigno|kerner", t):
                    section = "Bianchi"
                elif re.search(r"(?i)prosecco|trento doc|franciacorta", t):
                    section = "Bollicine"
                elif re.search(r"(?i)dolci|passit|dessert", t):
                    section = "Dolci"
            continue
        title = el.select_one(".pricelist-title")
        price = el.select_one(".pricelist-price")
        content = el.select_one(".sppb-addon-content")
        if not title or not price:
            continue
        wine = clean_space(title.get_text(" ")).rstrip(". ")
        prod = clean_space(content.get_text(" ")) if content else ""
        grapes = None
        gm = re.search(r"\(([^)]*)\)?\s*$", prod)
        if gm and "(" in prod:
            grapes, prod = gm.group(1), prod[:gm.start()]
        if prod.endswith(")") and "(" not in prod and "," in wine:     # '(Lagrein, ' left in the title
            grapes, (wine, prod) = prod.rstrip(")"), wine.rsplit(",", 1)
            wine = re.sub(r"\s*\([^)]*$", "", wine)
        if not prod and "," in wine:
            wine, prod = wine.split(",", 1)
        prod = prod.strip(" .,")
        if BIG_RX.search(wine):
            continue
        rows.append(_mk(venue_id, section, wine, prod or None, f"{wine} | {prod} | {price.get_text(' ', strip=True)}",
                        _price(price.get_text(" ")), grapes=grapes))
    return rows


# ==========================================================================
# 804 Zur Kaiserkron (Bolzano) - Laravel digital menu, one page per type and region
# ==========================================================================
KK_TYPES = {"sparkling-wines": "Bollicine", "white-wines": "Bianchi", "rose-wines": "Rosati",
            "red-wines": "Rossi", "sweet-wines": "Dolci"}
KK_MAX_PAGES = 130
KK_PAUSE = 1.5


def b12_kaiserkron_fetch(list_url: str) -> bytes:
    """list_url = the 'wines-list' page. Each wine type page shows one region
    at a time (a <select> of regions), so every type x region page is read:
    about 100 small pages, 1.5 s apart. The weekly glass list is not read."""
    s = requests.Session()
    base = list_url.split("/wines-list")[0]
    pages, n = [], 0
    for slug in KK_TYPES:
        url = f"{base}/{slug}?lang=it"
        if n:
            time.sleep(KK_PAUSE)
        r = _get(url, s)
        r.raise_for_status()
        n += 1
        pages.append({"url": url, "type": slug, "html": r.text})
        soup = _soup(r.content)
        opts = [o.get("value") for o in soup.select("select#region option") if not o.has_attr("selected")]
        for reg in opts:
            if n >= KK_MAX_PAGES:
                break
            time.sleep(KK_PAUSE)
            u = f"{base}/{slug}?region={requests.utils.quote(reg)}&lang=it"
            r = _get(u, s)
            r.raise_for_status()
            n += 1
            pages.append({"url": u, "type": slug, "html": r.text})
    return json.dumps({"pages": pages}, ensure_ascii=False).encode()


def b12_kaiserkron_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """'.riga-vino' rows: name with vintage, producer, grapes, '95,00 €'."""
    d = json.loads(raw)
    rows, seen = [], set()
    for p in d["pages"]:
        section = KK_TYPES.get(p.get("type"), "?")
        soup = _soup(p["html"].encode())
        sel = soup.select_one("select#region option[selected]")
        region = sel.get("value") if sel else None
        for r in soup.select("div.riga-vino"):
            nm = r.select_one(".nome-vino")
            pr = r.select_one(".prezzo-vino")
            if not nm or not pr:
                continue
            name = clean_space(nm.get_text(" ")).replace("\ufeff", "")
            ps = [clean_space(x.get_text(" ")) for x in r.select(".desc-vino p")]
            prod = ps[0] if ps else None
            grapes = ps[1] if len(ps) > 1 and ps[1] not in ("N.A", "N.A.") else None
            price = _price(pr.get_text(" "))
            if not price or BIG_RX.search(name) or HALF_RX.search(name):
                continue
            key = (name, prod, price)
            if key in seen:
                continue
            seen.add(key)
            ym = YEAR_RX.search(name)
            rows.append(_mk(venue_id, section, _year_out(name), prod, f"{name} | {prod} | {grapes} | {price}",
                            price, year=ym.group(0) if ym else "-", grapes=grapes, region=region))
    return rows


# ==========================================================================
# 817 Corte dei Toldi (Terzolas) - Astro page, every wine in li.at-riga
# ==========================================================================
TOLDI_C = {"bollicine": "Bollicine", "bianchi": "Bianchi", "rosati": "Rosati", "rossi": "Rossi", "dolci": "Dolci"}


def b12_toldi_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """li.at-riga[data-c] = one wine (type in data-c; beers, grappas and
    alcohol-free wines are left out), producer before the comma in .at-prov,
    one .at-annata per vintage / format with its price. Half bottles, big
    formats and glasses are skipped (Paolo)."""
    soup = _soup(raw)
    rows = []
    for li in soup.select("li.at-riga"):
        section = TOLDI_C.get(li.get("data-c"))
        nm = li.select_one(".at-nome-vino")
        if not section or not nm:
            continue
        name = clean_space(nm.get_text(" "))
        det = li.select_one(".at-testa .at-dettaglio")
        prov = li.select_one(".at-prov")
        prod = None
        if prov:
            luogo = prov.select_one(".at-luogo")
            t = clean_space(prov.get_text(" "))
            if luogo:
                t = t.replace(clean_space(luogo.get_text(" ")), "")
            prod = t.strip(" ,") or None
        for a in li.select(".at-annata"):
            pr = a.select_one(".at-prezzo")
            if not pr:
                continue
            fila = a if "at-fila" in (a.get("class") or []) else a.find_parent(class_="at-fila")
            fmt_txt = a.get("data-f") or (fila.get("data-f") if fila else None) or ""
            for f in [a.select_one(".at-formato")] + ([fila.select_one(".at-fila-t")] if fila else []):
                if f is not None:
                    fmt_txt += " " + f.get_text(" ")
            fmt_txt = clean_space(fmt_txt)
            if re.search(r"(?i)bicchiere|calice|0,33", fmt_txt) or HALF_RX.search(fmt_txt) or BIG_RX.search(fmt_txt):
                continue
            yr = a.select_one(".at-anno")
            year = clean_space(yr.get_text()) if yr else "-"
            fm = re.search(r"0,(\d)\s*l", fmt_txt)
            fmt = int(fm.group(1)) * 100 if fm and fm.group(1) != "7" else 750
            rows.append(_mk(venue_id, section, name, prod, f"{name} | {prod} | {fmt_txt} | {year} | {pr.get_text(' ', strip=True)}",
                            _price(pr.get_text(" ").replace("Prezzo:", "")), year=year if re.fullmatch(YEAR, year) else "-",
                            fmt=fmt, grapes=clean_space(det.get_text(" ")) if det and "," in det.get_text() else None))
    return rows


# ==========================================================================
# 824 Enoteca Valentini (Canazei) - WooCommerce Store API (shops.woo_store_fetch)
# ==========================================================================
VAL_WINE_CATS = re.compile(r"(?i)^(vini rossi|vini bianchi|vini dolci|bollicine|vini e birre)$")
VAL_SECTIONS = (("Vini Dolci", "Dolci"), ("Bollicine", "Bollicine"), ("Vini Rossi", "Rossi"), ("Vini bianchi", "Bianchi"))


def b12_valentini_store(venue_id: str, raw: bytes) -> list[WineRow]:
    """Only products in the wine categories; beers, grappas, liqueurs and
    food are left out (Paolo). Names are 'Wine – Producer'. Products marked
    out of stock and half bottles are skipped."""
    rows = []
    for p in json.loads(raw)["products"]:
        cats = p.get("categories") or []
        if not any(VAL_WINE_CATS.match(c) for c in cats) or "Birre" in cats or "Miele" in cats:
            continue
        if p.get("in_stock") is False or not p.get("price"):
            continue
        name = clean_space(p["name"])
        if HALF_RX.search(name + " " + p.get("short", "")) or re.search(r"(?i)\b(birra|idromele)\b", name):
            continue
        wine, prod = name, None
        m = re.match(r"^(.+?)\s*[–-]\s+(.+)$", name) or re.match(r"^(.+?)\s*-\s*(\S.+)$", name)
        if m:
            wine, prod = m.group(1), m.group(2)
        else:
            m = re.match(r"^(.+?)(?:\s*-\s*|\s+)(Pojer\s?&\s?Sandri)$", name)
            if m:
                wine, prod = m.group(1), m.group(2)
        if prod:
            prod = re.sub(r"\s+Az\.\s?Ag\.?$", "", prod).strip()
            pm = re.match(r"^(\w+)\s+(Pojer\s?&\s?Sandri)$", prod)     # 'Palai Pojer&Sandri'
            if pm:
                wine, prod = f"{wine} {pm.group(1)}", pm.group(2)
        section = next((sec for c, sec in VAL_SECTIONS if c in cats), "?")
        price = int(p["price"]) / (10 ** int(p.get("minor") or 2))
        rows.append(_mk(venue_id, section, wine, prod, f"{name} | {' / '.join(cats)} | {price}", price))
    return rows


# ==========================================================================
# 829 Rifugio Capanna Passo Valles - PDF, 'Wine   Producer   2021|NV   € 40,00'
# ==========================================================================
def b12_valles_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """The opening pages (glasses, 0,375 l, magnum / jéroboam / rehoboam) are
    skipped: the bottle list starts at the first centred 'Spumanti' heading.
    Alcohol-free sparkling and half bottles are left out (Paolo). The line
    under a wine (denomination, grapes) is not read."""
    rows, section, started, skip = [], "?", False, False
    for l in _pdf_lines(raw):
        if not l.strip():
            continue
        s = l.strip()
        centred = len(l) - len(l.lstrip()) >= 20 and "€" not in l
        if centred and re.match(r"(?i)^(spumanti|vini |dolci)", s) and not re.match(r"(?i)vini al calice|spumanti\s+100", s):
            started, skip = True, False
            section = ("Bollicine" if s.lower().startswith("spumanti") else
                       "Orange" if "orange" in s.lower() else
                       "Dolci" if s.lower().startswith("dolci") else _section_of(s, section))
            continue
        if not started:
            continue
        if re.match(r"(?i)^spumanti analcolici", s):
            skip = True
            continue
        if re.match(r"(?i)^(champagne|metodo|veneto|trentino|vigne del mondo|alto adige)$", s):
            skip = False
            if s.lower() == "champagne":
                section = "Champagne"
            continue
        m = re.match(rf"^(.+?)\s{{2,}}(.+?)\s+(?:({YEAR}|N\.?V\.?)\s+)?(?:(0,375|0,5|1,5)\s*l\.?\s+)?€\s*([\d.]+,\d{{2}})$", s)
        if not m or skip:
            continue
        if m.group(4) and m.group(4) != "0,5":
            continue
        y, wine, prod = m.group(3) or "-", m.group(1), m.group(2)
        if re.fullmatch(YEAR, prod):                 # 'Cuvée ... Merotto Merotto   2022' (one space before producer)
            y, (wine, prod) = prod, wine.rsplit(" ", 1)
        rows.append(_mk(venue_id, section, wine, prod, s, _price(m.group(5)),
                        year=y if re.fullmatch(YEAR, y) else "-", fmt=500 if m.group(4) == "0,5" else 750))
    return rows


# ==========================================================================
# 819 Family Chalet Dosson / 820 Alpine Lounge Meriz - paganellarifugi.it (Avada)
# ==========================================================================
def b12_paganella_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """Wines come after the 'La nostra Cantina Vini' heading; one <p> per
    wine. Dosson: 'Name, Producer<br>Denomination · 2019 · grapes<br>€ 45'.
    Meriz: 'Name <em>Producer · Region</em><br>€ 26,00'. Glass lists, big
    formats, half bottles and dishes are left out (Paolo)."""
    soup = _soup(raw)
    rows, section, on, skip = [], "?", False, False
    for el in soup.find_all(["h1", "h2", "h3", "h4", "p"]):
        if el.name != "p":
            t = clean_space(el.get_text(" ")).strip("— ")
            if "Cantina Vini" in t:
                on = True
                continue
            if not on:
                continue
            skip = bool(re.search(r"(?i)calice|grandi formati", t))
            low = t.lower()
            section = ("Champagne" if "champagne" in low else
                       "Bollicine" if re.search(r"spumant|bollicin", low) else
                       "Dolci" if re.search(r"dolci|dessert", low) else
                       "Rosati" if "rosat" in low else
                       "Bianchi" if "bianch" in low else
                       "Rossi" if "ross" in low else
                       "?" if "francia" in low else section)
            continue
        if not on or skip:
            continue
        em = el.find("em")
        prod_txt = clean_space(em.get_text(" ")) if em else None
        if em:
            em.extract()
        parts = [clean_space(x) for x in el.get_text("\n").split("\n") if clean_space(x)]
        pr = next((x for x in parts if x.startswith("€")), None)
        if not pr or not parts:
            continue
        head = parts[0]
        if HALF_RX.search(head) or BIG_RX.search(head):
            continue
        detail = parts[1] if len(parts) > 2 else ""
        if prod_txt:
            wine, prod = head, prod_txt.split("·")[0].strip()
        elif "," in head:
            wine, prod = head.rsplit(",", 1)
        else:
            wine, prod = head, None
        yr = YEAR_RX.search(detail)
        grapes = detail.split("·")[-1].strip() if detail.count("·") >= 1 else None
        rows.append(_mk(venue_id, section, wine.strip(" –-"), (prod or "").strip() or None,
                        " | ".join(parts + ([prod_txt] if prod_txt else [])), _price(pr),
                        year=yr.group(0) if yr else "-", grapes=grapes))
    return rows


# ==========================================================================
# 805 Pur Südtirol - Shopware 5 listing, 100 products a page
# ==========================================================================
PUR_MAX_PAGES = 15
PUR_SKIP = re.compile(r"(?i)paket|\bbox\b|\bset\b|karton|kiste|geschenk|\d\s*x\s*0[,.]75|alkoholfrei|traubensaft|essig|grappa|"
                      r"\bbier\b|likör|schnaps|brand\b")


PUR_TYPES = (
    ("Bollicine", r"sekt|spumante|brut|pas dos|perlwein|frizzante|metodo classico|trento\s?doc"),
    ("Rosati", r"ros[éeè]\b|roséwein|kretzer|rosato"),
    ("Dolci", r"passito|rosenmuskateller|moscato rosa|goldmuskateller.*(?:passit|süß)|vendemmia tardiva|spätlese|süßwein"),
    ("Rossi", r"lagrein|blauburgunder|pinot nero|vernatsch|schiava|magdalener|kalterer|merlot|cabernet|zweigelt|"
              r"teroldego|marzemino|\brot\b|rotwein|rosso|pinot noir|magdalena|meraner|cuvée rot|syrah|petit verdot|tannat|malbec|sangiovese"),
    ("Bianchi", r"weiss|weiß|gewürz|sauvignon|chardonnay|pinot grigio|pinot bianco|silvaner|sylvaner|kerner|müller|"
                r"veltliner|riesling|terlaner|muskateller|bianco|grauburgunder|ruländer|souvignier|solaris|"
                r"bronner|johanniter|traminer|nosiola|manzoni|blanc|orange"),
)


def b12_pur_fetch(list_url: str) -> bytes:
    """Every listing page of list_url with n=100 (about 13 pages, 1.5 s apart)."""
    s = requests.Session()
    pages, last = [], 1
    p = 1
    while p <= min(last, PUR_MAX_PAGES):
        if p > 1:
            time.sleep(KK_PAUSE)
        u = f"{list_url}?n=100&p={p}"
        r = _get(u, s)
        r.raise_for_status()
        pages.append({"url": u, "html": r.text})
        m = re.search(r'data-pages="(\d+)"', r.text)
        last = int(m.group(1)) if m else 1
        p += 1
    return json.dumps({"pages": pages}, ensure_ascii=False).encode()


def b12_pur_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """div.product--box: title (with vintage), manufacturer, unit '0,75 l',
    price. Mixed packs, non-wine and anything not 0,75 l are left out (Paolo:
    no mixed boxes, no half bottles). The listing has no colour, so the type
    comes from the name."""
    rows, seen = [], set()
    for pg in json.loads(raw)["pages"]:
        soup = _soup(pg["html"].encode())
        for b in soup.select("div.product--box"):
            t = b.select_one("a.product--title")
            pr = b.select_one(".product--price .price--default")
            if not t or not pr:
                continue
            name = clean_space(t.get("title") or t.get_text(" "))
            man = b.select_one("a.product--manufacturer.desktop-only") or b.select_one("a.product--manufacturer")
            prod = clean_space(man.get_text(" ")) if man else None
            unit = b.select_one(".price--unit")
            unit_t = clean_space(unit.get_text(" ")) if unit else ""
            if not re.search(r"\b0,75\s*l\b", unit_t) or PUR_SKIP.search(name):
                continue
            key = b.get("data-ordernumber") or name
            if key in seen:
                continue
            seen.add(key)
            ym = YEAR_RX.search(name)
            section = next((sec for sec, rx in PUR_TYPES if re.search(rx, name, re.I)), "?")
            rows.append(_mk(venue_id, section, _year_out(name), prod, f"{name} | {prod} | {unit_t} | {pr.get_text(' ', strip=True)}",
                            _price(pr.get_text(" ")), year=ym.group(0) if ym else "-"))
    return rows


# ==========================================================================
# 831 Al Volt (Riva del Garda) - Squarespace menu block
# ==========================================================================
def b12_alvolt_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """.menu-section-title headings, .menu-item '"Label" - Producer -
    Denomination' with the bottle price. The food sections before 'VINI
    SPUMANTI' and the alcohol-free sparkling are left out; dessert wines have
    glass and bottle prices, the bottle one is kept (Paolo: no glasses)."""
    soup = _soup(raw)
    rows, section, on, skip = [], "?", False, False
    for el in soup.select(".menu-section-title, .menu-item"):
        if "menu-section-title" in (el.get("class") or []):
            t = clean_space(el.get_text(" "))
            low = t.lower()
            if low.startswith("vini spumanti"):
                on = True
            if not on:
                continue
            if "analcolic" in low or "calice" in low:
                skip = True
                continue
            if t.isupper() or low.startswith(("champagne", "vini ")):
                skip = False
                section = ("Champagne" if "champagne" in low else "Bollicine" if "spumant" in low else
                           "Dolci" if "meditazione" in low or "dolci" in low else _section_of(t, section))
            continue
        if not on or skip:
            continue
        ti = el.select_one(".menu-item-title")
        pb = el.select_one(".menu-item-price-bottom")
        if not ti or not pb:
            continue
        name = clean_space(ti.get_text(" "))
        ptxt = clean_space(pb.get_text(" ")).replace("\u200e", "")
        bm = re.search(r"(\d+)\s*€\s*Bottiglia", ptxt) or re.search(r"(\d+(?:,\d{2})?)\s*€", ptxt)
        if not bm or HALF_RX.search(name) or BIG_RX.search(name):
            continue
        parts = [x.strip(" -–") for x in re.split(r"\s*[-–]\s+|\s+[-–]\s*|(?<=”)\s*-\s*", name) if x.strip(" -–")]
        if len(parts) >= 3:
            wine, prod = f"{parts[0]} {parts[2]}" if parts[0].startswith("“") else parts[0], parts[1]
        elif len(parts) == 2:
            wine, prod = parts[0], parts[1]
        else:
            wine, prod = name, None
        if prod and prod.startswith("Francia "):         # 'Ruinart - Francia Champagne AOC Brut'
            wine, prod = f"{wine} {prod[8:].replace('AOC ', '')}", wine
        elif prod and "AOC" in prod:                     # French: 'Volnay 1er Cru, Lucien Boillot, AOC Volnay'
            fp = [x.strip() for x in prod.split(",")]
            if len(fp) >= 3:
                wine, prod = f"{wine} {fp[0]}", fp[1]
            else:
                prod = fp[0]
        ym = YEAR_RX.search(name)
        rows.append(_mk(venue_id, section, _year_out(wine), prod, f"{name} | {ptxt}", _price(bm.group(1)),
                        year=ym.group(0) if ym else "-"))
    return rows

REGION_IMPORTERS = {k: v for k, v in globals().items() if k.startswith("b12_") and not k.endswith("_fetch")}
REGION_FETCHERS = {k: v for k, v in globals().items() if k.startswith("b12_") and k.endswith("_fetch")}
