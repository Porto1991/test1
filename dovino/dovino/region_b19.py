"""Importers for batch 19 of Paolo's list of 28/12/2026 (Genoa, Lombardy,
Milan, Tuscany). Sources are in sources_b19.json (ids ``n<census>_<slug>``).

Every importer has the usual signature ``fn(venue_id, raw) -> list[WineRow]``
and is registered in ``REGION_IMPORTERS`` under a ``b19_`` name. Sources that
need more than one HTTP request have a fetcher in ``REGION_FETCHERS``
(``fn(list_url) -> bytes``): requests go through ``shops._get`` (same UA,
robots.txt checked for each URL, 401/403/429 -> Blocked) and
``roma._sleep_for`` (>= 1.5 s between requests).

Paolo's per-venue notes (no glasses, half bottles, magnums, spirits...) are
applied in each importer; pipeline.keep_row removes the rest.
"""
from __future__ import annotations

import json
import re

import requests

from .model import WineRow
from .roma import _sleep_for
from .shops import _get, _pdf_text, _row, _soup, _split_urls
from .textutil import clean_space, find_vintage, parse_price

YEAR_RX = re.compile(r"(?<!\d)(?:19[4-9]\d|20[0-3]\d)(?!\d)")
GLASS_RX = re.compile(r"calice|calici|al bicchiere|by the glass|coravin|\bglass\b", re.I)
SKIP_RX = re.compile(r"birr|beer|cocktail|distillat|spirit|liquor|liquori|\bamar[io]\b|grapp|whisk|\brum\b|\bgin\b|"
                     r"vodka|cognac|armagnac|calvados|analcol|alcohol.?free|alcool free|dealcol|sidr|cider|idromel|"
                     r"\bmead\b|succo|succhi|juice|acqua|water|caff[eè]|coffee|vermouth|sake\b|kombucha", re.I)
HALF_RX = re.compile(r"0[,.]375|\b375\s*ml|37[,.]5\s*cl|\b0[,.]50?\s*l|\b500\s*ml|\b50\s*cl|mezz[ae] bottigli|half bottle", re.I)
MAGNUM_RX = re.compile(r"magnum|1[,.]5\s*l|1500\s*ml|150\s*cl|jeroboam|\b3\s*l\b|\b3\s*lt", re.I)
PRICE_TAIL = re.compile(r"(?:€\s*)?(\d{1,3}(?:\.\d{3})*(?:[.,]\d{1,2})?|\d+)\s*(?:€|euro)?\s*$")


def _tidy(s: str | None) -> str:
    s = (s or "").replace("\u200b", " ").replace("\u00a0", " ")
    return clean_space(re.sub(r"^[\s,;:–—\-|·•*.]+|[\s,;:–—\-|·•*.]+$", "", s))


def _no_year(s: str) -> str:
    return _tidy(re.sub(r"\s*\b(?:19[4-9]\d|20[0-3]\d)\b\s*", " ", s))


def _sec(s: str) -> str:
    return _tidy(s).title() if _tidy(s).isupper() else _tidy(s)


def _pget(url: str, s: requests.Session) -> requests.Response:
    _sleep_for(url)
    r = _get(url, s)
    r.raise_for_status()
    return r


def _dedupe(rows: list[WineRow]) -> list[WineRow]:
    seen, out = set(), []
    for r in rows:
        k = (r.wine.lower(), (r.producer or "").lower(), r.vintage, r.format_ml, r.price_bottle)
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


FMT_IN_NAME = re.compile(r"\(?\b(?:l\.?\s*\d[,.]\d+\b|\d{1,2}(?:[.,]\d{1,3})?\s*(?:lt|l|cl|ml)\b\.?|magnum)\)?", re.I)
SHORT_YEAR_IN_NAME = re.compile(r"\s*[’'‘]\s?\d{2}\b")


def _clean_wine(wine: str) -> str:
    w = YEAR_RX.sub(" ", wine)
    w = SHORT_YEAR_IN_NAME.sub(" ", w)
    w = FMT_IN_NAME.sub(" ", w)
    w = re.sub(r"\(\s*\)", " ", w)
    return _tidy(w)


def _mk(vid, section, wine, producer, price, raw, vintage=None, fmt=None, grapes=None, region=None) -> WineRow:
    """vintage: a year from its own column; 0/None = look for it in the wine name."""
    r = _row(vid, _sec(section), _tidy(wine), _tidy(producer) or None, raw, price=price,
             vintage_src=str(vintage) if vintage else wine, fmt=fmt, fmt_src=wine,
             grapes=grapes, region=region)
    if vintage:
        r.vintage = int(vintage)
    r.wine = _clean_wine(r.wine) or r.producer or r.wine
    return r


# ==========================================================================
# n920 Parravicini (Tirano): PRODUCER line, grape line, 'Wine  2022  € 31,00'
# ==========================================================================
PARR_LINE = re.compile(r"^(?P<wine>\S.*?)\s{2,}(?:(?P<year>(?:19|20)\d{2})\s+)?€\s*(?P<price>[\d.,]+)\s*$")


def b19_parravicini_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, producer = "", None
    for line in _pdf_text(raw).splitlines():
        s = line.strip()
        if not s:
            continue
        m = PARR_LINE.match(s)
        if m:
            wine = m.group("wine")
            if not producer or HALF_RX.search(wine + " " + section) or MAGNUM_RX.search(wine):
                continue
            rows.append(_mk(venue_id, section, wine, producer.title(), parse_price(m.group("price")), s,
                            vintage=m.group("year") or 0))
            continue
        lead = len(line) - len(line.lstrip())
        if lead > 30 and s.isupper() and not s.startswith("-"):
            section = _sec(s)
        elif lead < 5 and s.isupper() and len(s) < 45 and not s.startswith("-") and "€" not in s:
            producer = s
    return _dedupe(rows)


# ==========================================================================
# n628 La Cantina Clandestina: 'Wine (grapes) “Producer” [1,5 lt] € 40'
# ==========================================================================
EURO_END = re.compile(r"^(?P<body>.*?)€\s*(?P<price>\d[\d.,]*)\s*$")
QUOTED = re.compile(r"[“”\"]\s*([^“”\"]+?)\s*[“”\"]")
CLAND_SECTION = re.compile(r"…|bollicine|champagne|bianchi|rossi|rosati|magnum|dolci|passiti", re.I)


def b19_clandestina_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, region, pending = "", None, ""
    for line in _pdf_text(raw).splitlines():
        s = _tidy(line)
        if not s:
            continue
        m = EURO_END.match(s)
        if not m:
            if "(" in s or len(s) > 35:
                pending = s
            elif CLAND_SECTION.search(s):
                section, region, pending = s.strip("…. "), None, ""
            else:
                region, pending = s, ""
            continue
        body = m.group("body")
        q = list(QUOTED.finditer(body))
        if not q:
            pending = ""
            continue                                   # no producer (Paolo: drop)
        producer = q[-1].group(1)
        wine = body[:q[-1].start()]
        if not _tidy(wine) and pending:
            wine = pending
        elif pending and len(_tidy(wine)) < 25:
            wine = pending + " " + wine
        pending = ""
        if not _tidy(wine) or SKIP_RX.search(body):
            continue
        sec = "Bollicine" if section.lower().startswith("magnum") else section
        rows.append(_mk(venue_id, sec, wine, producer, parse_price(m.group("price")), s, vintage=0,
                        fmt=1500 if re.search(r"1[,.]5\s*l", body, re.I) else
                        3000 if re.search(r"\b3\s*l", body, re.I) else 5000 if re.search(r"\b5\s*l", body, re.I) else None,
                        region=region))
    seen, out = set(), []
    for r in rows:                                     # same wine listed in two sections (Paolo)
        k = (r.wine.lower(), (r.producer or "").lower(), r.vintage, r.format_ml)
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


# ==========================================================================
# n630 Vizio Wine Bar: 'Wine Denomination - Producer........ € 18,00',
# wrapped names continue on the next line; MAGNUM entries kept (1.5 l).
# ==========================================================================
VIZIO_MAIN = re.compile(r"^(BOLLICINE|I ROSSI|I ROS[EÉ]|I BIANCHI|VINI DOLCI)\b")
VIZIO_PRICE = re.compile(r"^(?P<body>.*?)[.…\s]*€\s*(?P<price>\d[\d.,]*)\s*$")
DASH_PRODUCER = re.compile(r"\s*[-–]\s+|\s+[-–]\s*")


def b19_vizio_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, pending = "", ""
    for line in _pdf_text(raw).splitlines():
        s = _tidy(line)
        if not s or s.replace(" ", "").upper() == "THEWINEBAR":
            continue
        if VIZIO_MAIN.match(s):
            section, pending = s.split(":")[0], ""
            continue
        m = VIZIO_PRICE.match(s)
        if not m:
            header = "|" in s or s.upper() == s or len(s) < 20
            pending = "" if header else (pending + " " + s if pending else s)
            continue
        body = _tidy(re.sub(r"\.{2,}", " ", (pending + " " + m.group("body")) if pending else m.group("body")))
        pending = ""
        body = re.sub(r"\s*\((?:LIGURIAN WINE!?|[^)]*WINE[^)]*)\)", "", body)
        parts = DASH_PRODUCER.split(body)
        wine, producer = (" ".join(parts[:-1]), parts[-1]) if len(parts) > 1 else (body, None)
        producer = re.sub(r"\s*\([^)]*\)", "", producer or "") or None
        fmt = 1500 if re.match(r"magnum\b", wine, re.I) else None
        wine = re.sub(r"^magnum\s+", "", wine, flags=re.I)
        if fmt and not producer:
            continue                                   # 'MAGNUM Champagne Tradition Gaston Chiquet': no split
        rows.append(_mk(venue_id, section, wine, producer, parse_price(m.group("price")), s, vintage=0, fmt=fmt))
    return _dedupe(rows)


# ==========================================================================
# n1514 Park Hotel Marinetta: '418 CHIANTI DOCG 2024 - CASTELLO DI GABBIANO  25'
# (Champagne/sparkling lines often 'PRODUCER LABEL' without a dash: the producer
# is then taken from the dash lines of the same list when it starts the line).
# By-the-glass / Coravin pages skipped; the 'altri formati' page sets 375/1500.
# ==========================================================================
MAR_LINE = re.compile(r"^\s*(?P<code>\d{3})\s+(?P<body>\S.*?)\s{2,}(?P<price>\d{1,4}(?:[.,]\d{2})?)\s*$")
MAR_MAIN = re.compile(r"^\s*(CHAMPAGNE|SPUMANTI|BIANCHI|ROSATI|ROSSI|DESSERT)\b")


def _smart_title(s: str) -> str:
    t = s.title()
    t = re.sub(r"\b(Doc|Docg|Igt|Igp|Aoc|Dop)\b", lambda m: m.group(1).upper(), t)
    return re.sub(r"(\w)['’](\w)", lambda m: m.group(1) + "’" + m.group(2).lower(), t)


MAR_PREFIX = {"AYALA", "BOLLINGER", "BÉRÊCHE & FILS", "KRUG", "LAHERTE FRÈRES", "MÖET & CHANDON", "PERRIER-JOUËT",
              "PHILIPPONNAT", "POL ROGER", "RUINART", "VEUVE CLICQUOT", "VINCENT COUCHE", "BELLAVISTA", "BERLUCCHI",
              "CA' DEL BOSCO", "CARLOZADRA", "COLESEL", "CONTADI CASTALDI", "ENDRIZZI", "FERRARI", "FOLLADOR",
              "MONTEROSSA", "NINO FRANCO", "PALTRINIERI", "SANTA MARGHERITA", "TENUTA COSTESELLE", "REVÌ"}
MAR_SUFFIX = ["TENUTA LUCE", "DONNAFUGATA", "FRESCOBALDI", "MONTEVERRO", "FRATINI", "TERLANO", "COLLINA DEI CILIEGI"]


def b19_marinetta_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    text = _pdf_text(raw)
    lines = text.splitlines()
    producers = set()
    for line in lines:
        m = MAR_LINE.match(line)
        if m and re.search(r"\s[-–]\s*\S|\S[-–]\s", m.group("body")):
            producers.add(re.split(r"\s*[-–]\s*", m.group("body"))[-1].strip())
    known = sorted(producers | MAR_PREFIX, key=len, reverse=True)
    rows: list[WineRow] = []
    section, glass, fmt = "", False, None
    for line in lines:
        s = line.strip()
        if re.search(r"BY THE GLASS|CORAVIN", s):
            glass = True
            continue
        if s.startswith("ALTRI FORMATI"):
            continue
        if s.startswith("MEZZE BOTTIGLIE"):
            fmt = 375
            continue
        if s.startswith("MAGNUM"):
            fmt = 1500
            continue
        mm = MAR_MAIN.match(line)
        if mm and not re.search(r"\s\d{1,2}\s*$", s):
            section = mm.group(1)
            if section == "DESSERT":
                fmt = None
            if section == "CHAMPAGNE":
                glass = False
            continue
        m = MAR_LINE.match(line)
        if not m or glass:
            continue
        body = m.group("body")
        parts = re.split(r"\s*[-–]\s+|\s+[-–]\s*|(?<=\d)[-–]\s*", body)
        if len(parts) > 1:
            wine, producer = " ".join(parts[:-1]), parts[-1]
        else:
            producer = next((p for p in known if body.startswith(p + " ") or body == p), None)
            wine = body[len(producer):] if producer else body
            if not producer:
                producer = next((p for p in MAR_SUFFIX if body.endswith(" " + p)), None)
                wine = body[:-len(producer)] if producer else body
            if producer == "RUINART" or body.startswith("R DE RUINART"):
                producer = "RUINART"
            if not _clean_wine(wine):
                wine = body
        if SKIP_RX.search(body):
            continue
        rows.append(_mk(venue_id, section, _smart_title(_tidy(wine)), _smart_title(producer) if producer else None,
                        parse_price(m.group("price")), s, vintage=0, fmt=fmt or None))
    return _dedupe(rows)


# ==========================================================================
# n1551 Osteria Brunello (Milano): table 'Denomination  Label  2024  Producer  47'
# (cells separated by zero-width spaces). Glass/Coravin page skipped.
# ==========================================================================
BRU_LINE = re.compile(r"^(?P<den>\S.*?)\s{2,}(?:(?P<label>\S.*?)\s{2,})?(?P<year>(?:19|20)\d{2}|S\.?\s?A\.?)\s+"
                      r"(?P<prod>\S.*?)\s+(?P<price>\d{1,4})\s*$")
BRU_SECTION = re.compile(r"^(VINI ROSSI|VINI BIANCHI|VINI ROSATI|BOLLICINE|CHAMPAGNE|IL BRUNELLO DI MONTALCINO|"
                         r"IL ROSSO DI MONTALCINO|MEZZE BOTTIGLIE)\b(.*)$", re.I)


def b19_brunello_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, fmt, glass, pending, seen_glass = "", None, True, "", False
    for line in _pdf_text(raw).replace("\u200b", " ").splitlines():
        s = line.strip()
        if not s:
            continue
        sm = BRU_SECTION.match(s)
        if sm and sm.group(1).isupper():
            name, rest = sm.group(1), sm.group(2).lower()
            if name.startswith("IL ROSSO") and seen_glass:
                glass = False
            if name != "MEZZE BOTTIGLIE":
                section = name.title()
            fmt = 375 if "mezz" in rest or name == "MEZZE BOTTIGLIE" else 1500 if "magnum" in rest else None
            pending = ""
            continue
        if s.startswith("CORAVIN"):
            glass = True
            continue
        m = BRU_LINE.match(s)
        if not m:
            pending = s if re.search(r"\b(di|della|dei|del|d’|de)$", s) else ""
            continue
        if glass:
            seen_glass = True
            continue
        den = (pending + " " + m.group("den")) if pending else m.group("den")
        pending = ""
        wine = _tidy(den + (" " + m.group("label") if m.group("label") else ""))
        year = m.group("year")
        rows.append(_mk(venue_id, section, wine, m.group("prod"), parse_price(m.group("price")), s,
                        vintage=int(year) if year[0].isdigit() else 0, fmt=fmt))
    return _dedupe(rows)


# ==========================================================================
# n1556 Pellico 3 (Park Hyatt Milano): centred section headings, flush-left
# denomination and PRODUCER headings, 'LABEL, DOSAGE, DENOMINATION  2017  140'.
# ==========================================================================
PEL_LINE = re.compile(r"^(?P<wine>\S.*?)\s{2,}(?P<year>(?:19|20)\d{2}|S\.\s?A\.?|N\.\s?V\.?)\s+(?P<price>\d[\d.,]*)\s*$")


def b19_pellico_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, fmt, producer, last_upper = "", None, None, None
    for line in _pdf_text(raw).splitlines():
        s = line.strip()
        if not s or s.startswith("LISTA VINI") or s.startswith("("):
            continue
        lead = len(line) - len(line.lstrip())
        m = PEL_LINE.match(s)
        if m and lead < 10:
            if last_upper:
                producer, last_upper = last_upper, None
            wine = m.group("wine")
            if wine.startswith("DOM PÉRIGNON"):
                producer = "DOM PÉRIGNON"
            if not producer or SKIP_RX.search(section + " " + wine) or "DEALCOL" in section or "BASSA GRAD" in section:
                continue
            year = m.group("year")
            rows.append(_mk(venue_id, section, _smart_title(wine), _smart_title(producer),
                            parse_price(m.group("price")), s, vintage=int(year) if year[0].isdigit() else 0,
                            fmt=fmt))
            continue
        if lead >= 10:
            if re.match(r"(SPUMANTI|CHAMPAGNE|VINI)\b", s):
                section = s.split("•")[0].strip()
                fmt = 1500 if "MAGNUM" in s else None
                producer = last_upper = None
            continue
        if s.isupper() and not re.search(r"\d+(?:-\d+)*$", s):
            last_upper = s
    return _dedupe(rows)


# ==========================================================================
# n629 Alla Lunga: 'Denomination, Label, Producer      2024   € 28'
# ==========================================================================
LUNGA_LINE = re.compile(r"^(?P<body>\S.*?)\s{2,}(?:(?P<year>(?:19|20)\d{2})\s+)?€\s*(?P<price>\d[\d.,]*)\s*$")
LUNGA_MAIN = {"vini bianchi", "spumanti", "vini rosati", "vini rossi", "champagne", "vini fermi", "francia"}


def b19_allalunga_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, region = "", None
    for line in _pdf_text(raw).splitlines():
        s = line.replace("\u00a0", " ").strip()
        if not s:
            continue
        m = LUNGA_LINE.match(s)
        if not m:
            if s.lower() in LUNGA_MAIN:
                section, region = s, None
            elif len(s) < 30 and not s.startswith("*"):
                region = s
            continue
        parts = [p.strip() for p in m.group("body").split(",") if p.strip()]
        if len(parts) < 2:
            continue
        rows.append(_mk(venue_id, section, ", ".join(parts[:-1]), parts[-1], parse_price(m.group("price")), s,
                        vintage=m.group("year") or 0, region=region))
    return _dedupe(rows)


# ==========================================================================
# n632 Santa Teresa: 'PRODUCER Wine name   [2022]   60' (producer in capitals)
# ==========================================================================
STE_LINE = re.compile(r"^(?P<body>\S.*?)\s{2,}(?:(?P<year>(?:19|20)\d{2})\s+)?(?P<price>\d{2,4})\s*$")
UPPER_TOK = re.compile(r"^[^a-zà-ÿ]*[A-ZÀ-Ý][^a-zà-ÿ]*$")


def _caps_prefix(body: str) -> str:
    toks = body.split()
    n = 0
    while n < len(toks) and UPPER_TOK.match(toks[n]) and not re.match(r"^(?:D\.?O\.?C|I\.?G\.?T|BRUT|ROSE)", toks[n]):
        n += 1
    return " ".join(toks[:n])


def b19_santateresa_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    items, section = [], ""
    for line in _pdf_text(raw).splitlines():
        s = line.replace("\u00a0", " ").strip()
        if not s:
            continue
        m = STE_LINE.match(s)
        if not m:
            if not s.startswith("("):
                section = s
            continue
        items.append((section, m, s))
    known = set()
    for _, m, _ in items:
        body = m.group("body")
        pre = _caps_prefix(body)
        if pre and pre != body and not pre.endswith("."):
            known.add(pre)
    known_l = sorted(known, key=len, reverse=True)
    rows = []
    for sec, m, s in items:
        body = m.group("body")
        prod = next((k for k in known_l if body.startswith(k + " ")), None) or _caps_prefix(body).split(" ")[0]
        wine = body[len(prod):] if prod and body.startswith(prod) else body
        if not _tidy(wine) or SKIP_RX.search(body):
            continue
        rows.append(_mk(venue_id, sec, wine, _smart_title(prod) if prod else None, parse_price(m.group("price")), s,
                        vintage=m.group("year") or 0))
    seen, out = set(), []
    for r in rows:                                     # 'voci doppie' (Paolo)
        k = (r.wine.lower(), (r.producer or "").lower(), r.vintage)
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


# ==========================================================================
# n1557 Quattro Mori: 'Denominazione  [Anno]  Azienda  Provenienza  36,00 €'
# ==========================================================================
QM_LINE = re.compile(r"^(?P<cols>\S.*?)\s+(?P<price>\d[\d.,]*)\s*€\s*$")


def b19_quattromori_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, glass = "", False
    for line in _pdf_text(raw).splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("•"):
            section = s.strip("• ").strip()
            glass = bool(GLASS_RX.search(section))
            continue
        m = QM_LINE.match(s)
        if not m or glass:
            continue
        cols = [c.strip() for c in re.split(r"\s{2,}", m.group("cols")) if c.strip()]
        year = None
        if len(cols) >= 2 and re.fullmatch(r"(?:19|20)\d{2}", cols[1]):
            year = cols.pop(1)
        if len(cols) < 3:
            continue
        wine, producer = cols[0], cols[1]
        if SKIP_RX.search(section + " " + wine):
            continue
        rows.append(_mk(venue_id, section, wine, producer, parse_price(m.group("price")), s, vintage=year or 0,
                        region=cols[2]))
    return _dedupe(rows)


# ==========================================================================
# n1553 Trattoria Torre di Pisa: 'PRODUCER - Region - Town, PR' then one or
# more 'Denomination “Label 2020”' lines, each followed by its grapes.
# The list prints no prices.
# ==========================================================================
TDP_PROD = re.compile(r"^(?P<prod>[^a-z]*?[A-ZÀ-Ý][^a-z]*?)(?:,\s*[^-]+?)?\s+-\s+.+$")
TDP_WINE = re.compile(r"\b(?:Doc|Docg|Igt|Igp|Aoc|Aop|Champagne|Franciacorta|Trento|Prosecco|Brut|Rosso|Bianco)\b|[“\"]|"
                      r"(?:19|20)\d{2}", re.I)
TDP_SECTIONS = re.compile(r"^(Bollicine|Vini bianchi|Vini rossi.*|Vini Rosati|Le mezze bottiglie.*|Vini da Dessert|"
                          r"Cocktails|Amari e Distillati|Whisky|Rum|Gin)$", re.I)


def b19_torredipisa_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, producer, pending, started = "", None, "", False
    for line in _pdf_text(raw).splitlines():
        s = _tidy(line.replace("\\", ""))
        if not s or re.fullmatch(r"\d{1,2}|\.|TRATTORIA TOSCANA|Indice", s) or "pag." in s:
            continue
        if TDP_SECTIONS.match(s):
            section, producer, pending, started = s, None, "", True
            continue
        if not started or re.search(r"cocktail|amari|distillat|whisk|\brum\b|\bgin\b", section, re.I):
            continue
        m = TDP_PROD.match(s)
        if m and " - " in s:
            producer, pending = m.group("prod").strip(" ,"), ""
            continue
        if not producer:
            continue
        if "%" in s or not TDP_WINE.search(s):
            pending = ""
            continue                                    # grapes line
        if pending and not re.search(r"[“\"]", pending) and re.search(r"[“\"]", s):
            wine, pending = pending + " " + s, ""
            rows.pop()
        else:
            wine, pending = s, s
        fmt = 375 if section.lower().startswith("le mezze") else None
        sec = "" if fmt else section
        rows.append(_mk(venue_id, sec, re.sub(r"[“”\"]", " ", wine).replace("  ", " "), _smart_title(producer), None,
                        s, vintage=0, fmt=fmt))
    return _dedupe(rows)


# ==========================================================================
# n1554 Ribot (Milano): '[Region]  Wine "Label"   2018   Producer' (no prices)
# ==========================================================================
RIBOT_REGION = re.compile(r"^(Valle d'Aosta|Valle d’Aosta|Alto Adige|Trentino(?: Alto Adige)?|Friuli|Veneto|Piemonte|"
                          r"Lombardia|Liguria|Toscana|Emilia(?: Romagna)?|Umbria|Marche|Lazio|Abruzzo|Molise|Campania|"
                          r"Puglia|Basilicata|Calabria|Sicilia|Sardegna|Francia|Spagna|Germania|Austria|Cile|"
                          r"Argentina|California|Usa|Australia|Nuova Zelanda|Portogallo|Slovenia)\b\s*")


def b19_ribot_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, fmt, skip = "", None, True
    for line in _pdf_text(raw).splitlines():
        s = line.strip()
        if not s or s in ("RIBOT",) or s.startswith("M I L A N O") or re.fullmatch(r"-\d+-", s):
            continue
        lead = len(line) - len(line.lstrip())
        parts = [p.strip() for p in re.split(r"\s{2,}", s) if p.strip()]
        if lead >= 18 and len(parts) == 1 and len(s) < 45 and not re.search(r"\d", s):
            section = s
            low = s.lower()
            skip = bool(re.search(r"cocktail|birr|distillat|amari|rum|whisk|grapp", low))
            fmt = 1500 if "magnum" in low else 375 if "mezze" in low else None
            if fmt:
                section = ""                           # mixed colours: the wine name decides
            continue
        if skip or len(parts) < 2:
            continue
        if lead < 3:
            m = RIBOT_REGION.match(parts[0])
            if m:
                parts[0] = parts[0][m.end():]
                if not parts[0]:
                    parts.pop(0)
        if len(parts) < 2:
            continue
        year = None
        if len(parts) >= 3 and re.fullmatch(r"(?:19|20)\d{2}|S\.?A\.?", parts[-2]):
            year = parts.pop(-2)
        if len(parts) != 2 or re.fullmatch(r"(?:19|20)\d{2}", parts[1]):
            continue
        wine, producer = parts
        rows.append(_mk(venue_id, section.replace("...", " ").split("Selezione")[0], wine.replace('"', ""),
                        producer, None, s, vintage=int(year) if year and year[0].isdigit() else 0, fmt=fmt))
    return _dedupe(rows)


# ==========================================================================
# n633 Le Cicale in Città: 'Wine “Label” 2023      55,00' then 'Producer, Town'
# then grapes / description. Apple juices, beers and the glass page skipped;
# wines repeated in two sections kept once (Paolo).
# ==========================================================================
CIC_LINE = re.compile(r"^(?P<wine>\S.*?)\s{3,}(?:(?P<year>(?:19|20)\d{2})\s+)?(?P<price>\d{1,4}[.,]\d{2})(?:\s+0)?\s*$")
CIC_COLOUR = re.compile(r"bianc|ross|ros[eèé]|bollicine|spumant|franciacorta|champagne|prosecco|trento|metodo classico", re.I)


def b19_cicale_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, skip, cur = "", False, None
    for line in _pdf_text(raw).replace("\ufeff", "").splitlines():
        s = line.strip()
        if not s:
            continue
        lead = len(line) - len(line.lstrip())
        m = CIC_LINE.match(s)
        if m:
            cur = None
            if skip or SKIP_RX.search(m.group("wine")):
                continue
            cur = [section, m.group("wine"), m.group("year"), parse_price(m.group("price")), s]
            continue
        if cur is not None:                      # producer line right after the wine
            sec, wine, year, price, rawl = cur
            parts = [p.strip() for p in s.split(",") if p.strip()]
            if len(parts) > 1 and re.fullmatch(r"(?i)az\.?\s*agr\.?|azienda agricola|societ[aà] agricola", parts[0]):
                parts.pop(0)
            producer = None if "%" in s else parts[0] if parts else None
            wine = re.sub(r"\(\s*\d+\s*bott\.?\s*\)", " ", wine)
            rows.append(_mk(venue_id, sec, wine.replace("“", " ").replace("”", " "), producer, price,
                            rawl + " / " + s, vintage=year or 0))
            cur = None
            continue
        if lead >= 12 and len(s) < 45:
            low = s.lower()
            if re.search(r"succo|birre|bicchiere", low):
                skip = True
            elif "vini naturali" in low or low == "francia":
                skip, section = False, ""
            elif CIC_COLOUR.search(low):
                skip, section = False, s
            elif re.search(r"marne|blancs|reims|aube|champagne", low):
                section = "Champagne"
            elif not skip and lead >= 20:
                section = ""                       # region heading: colour comes from the name
    seen, out = set(), []
    for r in rows:
        k = (r.wine.lower(), (r.producer or "").lower(), r.vintage)
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


# ==========================================================================
# n635 20Tre: table 'Vino | Produttore | Vitigni | Prezzo' ('30€', 'Su richiesta');
# wrapped cells are joined by column position. Glass pages, after-dinner
# drinks and spirits skipped (Paolo).
# ==========================================================================
VENTI_PRICE = re.compile(r"(?:(\d{1,4})\s*€|Su richiesta)\s*$")


def b19_ventitre_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, skip, pending = "", True, []
    for line in _pdf_text(raw).splitlines():
        if not line.strip():
            continue
        s = line.rstrip()
        if s.lstrip().startswith("�") or s.lstrip().startswith("\ufffd"):
            section = re.sub(r"^\W+", "", s.strip()).split("  ")[0]
            low = section.lower()
            skip = bool(re.search(r"calice|distillat|bevande|after dinner", low))
            section = re.split(r"\s(?=[A-Z]\S+ Wines|Sparkling)", section)[0]
            pending = []
            continue
        lead = len(s) - len(s.lstrip())
        pm = VENTI_PRICE.search(s)
        if not pm:
            if re.match(r"\s*Vino\s+Produttore", s):
                pending = []
            else:
                pending.append((lead, s.strip()))
            continue
        if skip:
            pending = []
            continue
        parts = [p for p in re.split(r"\s{2,}", s[:pm.start()].strip()) if p]
        if lead > 3 or len(parts) < 2:
            pending = []
            continue
        prod_col = s.index(parts[1], len(parts[0]))
        wine, producer = parts[0], parts[1]
        for pl, text in pending:
            if pl < 3:
                wine = text + " " + wine
            elif abs(pl - prod_col) <= 4:
                producer = text + " " + producer
        pending = []
        price = int(pm.group(1)) if pm.group(1) else None
        rows.append(_mk(venue_id, section, wine.replace("“", "").replace("”", ""), producer.strip("() "),
                        float(price) if price else None, s.strip(), vintage=0,
                        grapes=parts[2] if len(parts) > 2 else None))
    return _dedupe(rows)


# ==========================================================================
# n639 Les Rouges (Genova): '"Label" 23 [Rosato] di Producer (Town - PR)   34€'
# then the grapes. Section titles are images, so the colour comes from the
# grapes/name. Mead, 375/500 ml bottles and everything after the spirits
# pages are skipped (Paolo).
# ==========================================================================
LR_PRICE = re.compile(r"^(?P<body>.+?)\s+(?P<price>\d{2,4})\s*€\s*$")
LR_QUOTED = re.compile(r"^[\"“](?P<label>[^\"”“]+)[\"”“]\s*(?P<rest>.*)$")


def b19_lesrouges_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    cur = None

    def flush(grapes):
        if cur:
            wine, prod, yy, price, rawl, fmt = cur
            sec = section
            if sec.startswith("Vini Rossi"):
                sec = "Rosati" if re.search(r"rosat|ros[éèe]\b", wine + " " + (grapes or ""), re.I) else "Rossi"
            elif sec.startswith("Vini Bianchi"):
                sec = "Bianchi"
            if not re.search(r"idromel|mead", (grapes or "") + " " + wine + " " + section, re.I):
                rows.append(_mk(venue_id, sec, wine, prod, price, rawl, vintage=yy or 0, fmt=fmt,
                                grapes=grapes))

    section = ""
    text = re.sub("[\uf020-\uf0ff]", lambda c: chr(ord(c.group()) - 0xF000), _pdf_text(raw))   # symbol-font titles
    for line in text.splitlines():
        s = clean_space(line)
        if not s:
            continue
        if rows and re.match(r"(?i)distillati$|whisk", s.replace(" ", "")):
            break
        if re.fullmatch(r"Vini [\w ]+|Champagne|Idromele", s):
            if cur:
                flush(None)
                cur = None
            section = s
            continue
        m = LR_PRICE.match(s)
        if not m:
            if cur:
                flush(s)
                cur = None
            continue
        if cur:
            flush(None)
            cur = None
        body = m.group("body")
        if HALF_RX.search(body) or re.search(r"\b(?:375|500)\s*ml\b", body, re.I):
            continue
        body = re.sub(r"\(\s*[^()]*\)\s*$", "", body).strip()
        q = LR_QUOTED.match(body)
        if q:
            label, rest = q.group("label"), q.group("rest")
            pm = re.search(r"\b(?:di|de)\s+(?P<prod>.+)$", rest)
            if not pm:
                continue
            prod = pm.group("prod")
            pre = rest[:pm.start()]
        else:
            pm = re.search(r"\s(?:di|de)\s+(?P<prod>.+)$", body)
            if not pm:
                continue
            label, pre, prod = body[:pm.start()], "", pm.group("prod")
        ym = re.search(r"\b(\d{2})\b", pre)
        yy = (2000 + int(ym.group(1)) if int(ym.group(1)) < 40 else 1900 + int(ym.group(1))) if ym else None
        extra = _tidy(re.sub(r"\b\d{2}\b", " ", pre))
        fmt = 1000 if re.search(r"litro|100\s*cl", body, re.I) else 1500 if re.search(r"magnum|1[,.]5", body, re.I) else None
        extra = _tidy(re.sub(r"(?i)litro|100\s*cl", " ", extra))
        wine = _tidy(label + (" " + extra if extra else ""))
        cur = (wine, prod, yy, parse_price(m.group("price")), s, fmt)
    if cur:
        flush(None)
    return _dedupe(rows)


# ==========================================================================
# n919 El Volt (Ponte di Legno): three PDFs (Italy+Champagne, France, world)
# fetched with pdf_list. Columns: Producer | [Region] | Wine | Year | € price;
# the line after a wine holds its grapes and sometimes another vintage+price;
# producer cells are blank for the next wines of the same producer.
# Half bottles, 'formati speciali'/magnums and duplicates between the PDFs
# are dropped (Paolo).
# ==========================================================================
VOLT_TAIL = re.compile(r"\s*(?:(?P<year>(?:19|20)\d{2}|S\.?a\.?|SA)\s+)?€\s*(?P<price>\d[\d.,]*)(?:\s+\d{1,3})?\s*$")
VOLT_SECTIONS = {"champagne": "Champagne", "franciacorta": "Franciacorta", "trento doc": "Trento Doc",
                 "vini bianchi": "Vini Bianchi", "vini rosati": "Vini Rosati", "vini rossi": "Vini Rossi",
                 "vini da dessert": "Vini da Dessert", "francia rossi": "Rossi", "bianchi": "Bianchi",
                 "il resto del mondo": ""}


def b19_elvolt_pdfs(venue_id: str, raw: bytes) -> list[WineRow]:
    from collections import Counter
    from .roma import _pdf_blobs
    rows: list[WineRow] = []
    for pdf in _pdf_blobs(raw):
        section, skip = "", False
        for page in _pdf_text(pdf).split("\f"):
            lines = [l.rstrip() for l in page.splitlines()]
            starts = Counter()
            for l in lines:
                m = VOLT_TAIL.search(l)
                if m and l[:m.start()].strip():
                    head = l[:m.start()].rstrip()
                    parts = list(re.finditer(r"\S+(?: \S+)*", head))
                    if len(parts) >= 2 or (parts and parts[0].start() > 10):
                        starts[parts[-1].start()] += 1
            col = starts.most_common(1)[0][0] if starts else 20
            producer, last, expect_grape = None, None, False
            for l in lines:
                st = l.strip()
                if not st:
                    continue
                key = st.lower()
                lead = len(l) - len(l.lstrip())
                if lead >= 15 and key in VOLT_SECTIONS:
                    section, skip, producer, last = VOLT_SECTIONS[key], False, None, None
                    continue
                if lead >= 15 and (key in ("le mezze", "bottiglie") or key.startswith("formati speciali")):
                    skip, last = True, None
                    continue
                left, right = l[:max(col - 1, 0)], l[max(col - 1, 0):]
                lparts = [p for p in re.split(r"\s{2,}", left.strip()) if p]
                if lparts and len(left) - len(left.lstrip()) < 3 and not expect_grape:
                    producer = lparts[0]
                elif lparts and len(left) - len(left.lstrip()) < 3 and expect_grape and last is not None \
                        and last.producer and len(lparts[0]) < 25:
                    last.producer += " " + lparts[0]            # wrapped producer cell
                m = VOLT_TAIL.search(right)
                name = right[:m.start()].strip() if m else right.strip()
                if expect_grape:
                    expect_grape = False
                    if m and last is not None and m.group("year") and m.group("year")[0].isdigit():
                        rows.append(_mk(venue_id, last.section, last.wine, last.producer,
                                        parse_price(m.group("price")), st, vintage=int(m.group("year"))))
                    continue
                if not m:
                    continue
                if not name:
                    if last is not None and m.group("year") and m.group("year")[0].isdigit():
                        rows.append(_mk(venue_id, last.section, last.wine, last.producer,
                                        parse_price(m.group("price")), st, vintage=int(m.group("year"))))
                    continue
                if skip or not producer:
                    last = None
                    continue
                expect_grape = True
                if MAGNUM_RX.search(name) or HALF_RX.search(name):
                    last = None
                    continue
                y = m.group("year")
                last = _mk(venue_id, section, name, producer, parse_price(m.group("price")), st,
                           vintage=int(y) if y and y[0].isdigit() else 0)
                rows.append(last)
    seen, out = set(), []
    for r in rows:                                          # same wine in two PDFs (Paolo)
        k = (r.wine.lower(), (r.producer or "").lower(), r.vintage)
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


# ==========================================================================
# n1513 Terme San Giovanni (L'Olivo): 'Producer, Town' line, then
# '  2019   Label, Dosage, Sbo. 12/25, GRAPES        85 euro'. Sections from
# the letter-spaced titles ('I     ROSSI'); drinks, beer, cider, the glass
# page and spirits are skipped.
# ==========================================================================
TSG_WINE = re.compile(r"^\s{2,}(?P<year>(?:19|20)\d{2}|S\.A\.)\s{2,}(?P<body>\S.*?)\s{2,}(?P<price>\d{1,4})\s+euro\s*$")
TSG_TITLE = re.compile(r"^(I|GLI|LE|IL)\s{2,}\S")
TSG_COLOURS = {"RIFERMENTATI": "", "BIANCHI": "Bianchi", "ROSSI": "Rossi", "ROSATI": "Rosati", "ARANCIATI": "Aranciati",
               "SPUMANTI": "Spumanti", "CHAMPAGNE": "Champagne", "DOLCI": "Vini dolci"}


def _tsg_name(body: str) -> tuple[str, int | None]:
    parts = [p.strip() for p in body.split(",") if p.strip()]
    keep, fmt = [], None
    for p in parts:
        if re.match(r"(?i)sbo\.|\d{2}/\d{2}$", p):
            continue
        if re.search(r"(?i)\bmagnum\b", p):
            fmt = 1500
            continue
        if p.upper() == p and re.search(r"[A-Z]", p) and keep:
            break                                           # grapes in capitals
        keep.append(p)
    return ", ".join(keep), fmt


def b19_termesangiovanni_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, skip, producer = "", True, None
    for line in _pdf_text(raw).splitlines():
        s = line.strip()
        if not s:
            continue
        if TSG_TITLE.match(line):
            title = clean_space(s)
            skip = bool(re.search(r"BIRRE|SIDRI|CALICE|DISTILL|GRAPP|AMARI|ANALCOL|OSSIDATIVI", title))
            sec = next((v for k, v in TSG_COLOURS.items() if k in title), None)
            if "GRANDI FORMATI" in title:
                sec = ""
            section = sec if sec is not None else ("Rossi" if "TOSCANI" in title else section)
            producer = None
            continue
        if re.search(r"\|\s*\d+$|^\d+\s*\|", s):
            if re.search(r"DISTILL|GRAPPE|AMARI|WH ?I ?S ?KY|BIRRE|ANALCOL|SIDRI|CALICE", s.replace(" ", "")):
                skip = True
            continue
        if skip:
            continue
        m = TSG_WINE.match(line)
        if m:
            if not producer:
                continue
            name, fmt = _tsg_name(m.group("body"))
            if not name or SKIP_RX.search(name):
                continue
            y = m.group("year")
            rows.append(_mk(venue_id, section, name, producer, parse_price(m.group("price")), s,
                            vintage=int(y) if y[0].isdigit() else 0, fmt=fmt))
            continue
        if line[:1] != " " and not s.isupper() and "euro" not in s:
            producer = s.split(",")[0].strip()
        elif line[:1] != " " and s.upper() in TSG_COLOURS:
            section = TSG_COLOURS[s.upper()]
    return _dedupe(rows)


# ==========================================================================
# n641 Ristorante Giotto (Hotel Bristol Palace): A3 pages in two columns
# (read one half at a time): 'Wine  DOC   Producer  115,00 €' + grapes.
# 'Glass 12,00 €' lines are by-the-glass prices (Paolo: dropped).
# ==========================================================================
def _halves(raw: bytes, width: float = 1191, height: float = 850, pages: int = 30) -> list[str]:
    out = []
    for pg in range(1, pages + 1):
        left = _pdf_text(raw, first=pg, last=pg, crop=(0, 0, width / 2 - 5, height))
        right = _pdf_text(raw, first=pg, last=pg, crop=(width / 2 - 5, 0, width / 2 + 10, height))
        if not left.strip() and not right.strip():
            if pg > 1:
                break
        out += [left, right]
    return out


GIO_LINE = re.compile(r"^(?P<body>\S.*?)\s+(?P<price>\d{1,4},\d{2})\s*€\s*$")


def b19_giotto_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section = ""
    for half in _halves(raw, pages=8):
        section = ""                       # imposed pages: a half may continue another page's section
        for line in half.splitlines():
            st = line.strip()
            if not st or st.lower().startswith("glass"):
                continue
            if st.startswith("(") and rows and rows[-1].grapes is None and rows[-1].venue_id == venue_id:
                rows[-1].grapes = st.strip("()")
                continue
            lead = len(line) - len(line.lstrip())
            m = GIO_LINE.match(st)
            if not m:
                if lead > 20 and st.isupper() and re.search(r"VINI|SPUMANTI|CHAMPAGNE|DESSERT", st):
                    section = st.split("/")[0].strip()
                continue
            parts = [p for p in re.split(r"\s{2,}", m.group("body")) if p]
            if len(parts) < 2:
                continue
            wine, producer = " ".join(parts[:-1]), parts[-1]
            fmt = 375 if re.search(r"0[,.]375", producer) else None
            producer = re.sub(r"\s*\(.*$", "", producer)
            if SKIP_RX.search(section + " " + wine):
                continue
            rows.append(_mk(venue_id, section, wine.replace("“", "").replace("”", ""), producer,
                            parse_price(m.group("price")), st, vintage=0, fmt=fmt))
    return _dedupe(rows)


# ==========================================================================
# n624 I Tre Merli: one <table> per region/colour (h2 region, h3 colour),
# rows 'Wine | millNN or year | Producer | 26,00'. Half bottles dropped (Paolo),
# big formats kept with their size.
# ==========================================================================
def _colour_of(h3: str, wine: str) -> str:
    if "&" in h3 and re.search(r"(?i)rosat|ros[ée]\b", h3):
        return "Rosati" if re.search(r"(?i)rosat|ros[ée]\b|cerasuolo|chiaretto", wine) else "Rossi"
    if re.search(r"(?i)bianchi & spumanti", h3):
        return "Spumanti" if re.search(r"(?i)brut|spumante|metodo|franciacorta|trento|prosecco|champagne", wine) else "Bianchi"
    return h3


def b19_tremerli_html(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows: list[WineRow] = []
    for t in soup.find_all("table"):
        h2 = t.find_previous(["h1", "h2"])
        h3 = t.find_previous("h3")
        h2t = h2.get_text(" ", strip=True) if h2 else ""
        h3t = h3.get_text(" ", strip=True) if h3 else ""
        if "0,375" in h2t or re.search(r"(?i)piccoli formati", h2t):
            continue
        big = bool(re.search(r"(?i)grandi formati", h2t))
        for tr in t.find_all("tr"):
            cells = [td.get_text(" ", strip=True) for td in tr.find_all(["td", "th"])]
            if len(cells) < 4 or not re.search(r"\d", cells[-1]):
                continue
            wine, year, producer, price = cells[0], cells[1], cells[2], cells[-1]
            ym = re.search(r"(?:mill)?\s*((?:19|20)\d{2}|\d{2})\b", year)
            vintage = None
            if ym:
                y = int(ym.group(1))
                vintage = y if y > 1900 else (2000 + y if y < 40 else 1900 + y)
            sec = "Bollicine" if re.search(r"(?i)bollicine", h2t) else _colour_of(h3t, wine)
            fmt = None
            if big:
                fm = re.search(r"(\d+[,.]\d+)\s*lt", wine)
                fmt = int(float(fm.group(1).replace(",", ".")) * 1000) if fm else 1500
            rows.append(_mk(venue_id, sec, wine, _smart_title(producer) if producer.isupper() else producer,
                            parse_price(price), " | ".join(cells), vintage=vintage or 0, fmt=fmt,
                            region=h2t if not big else None))
    return _dedupe(rows)


# ==========================================================================
# Shared: visible text lines of an HTML page (scripts/styles removed).
# ==========================================================================
def _html_lines(html: str | bytes) -> list[str]:
    soup = _soup(html)
    for t in soup(["script", "style", "noscript"]):
        t.decompose()
    return [clean_space(l) for l in soup.get_text("\n").splitlines() if clean_space(l)]


# ==========================================================================
# n627 Ippogrifo: one page per region linked from the index (x_link_pages);
# 'Wine "Label" anno 2019 cantina Producer' then '€40,00'.
# ==========================================================================
IPPO_LINE = re.compile(r"^(?P<wine>.+?)\s+anno\s+(?P<year>[\d/ ]+|s\.?a\.?|n\.?v\.?)?\s*cantina\s+(?P<prod>.+)$", re.I)


def b19_ippogrifo_pages(venue_id: str, raw: bytes) -> list[WineRow]:
    from .region_extra import _blob_pages
    rows: list[WineRow] = []
    for page in _blob_pages(raw):
        lines = _html_lines(page["html"])
        section, cur = "", None
        for ln in lines:
            m = IPPO_LINE.match(ln)
            if m:
                cur = m
                continue
            if cur is not None and re.fullmatch(r"€\s*\d[\d.,]*", ln):
                y = re.match(r"(?:19|20)\d{2}", (cur.group("year") or "").strip())
                if not SKIP_RX.search(section + " " + cur.group("wine")):
                    rows.append(_mk(venue_id, section, cur.group("wine").replace('"', " "), cur.group("prod"),
                                    parse_price(ln), cur.group(0) + " " + ln, vintage=int(y.group(0)) if y else 0))
                cur = None
                continue
            cur = None
            if ln.isupper() and 4 < len(ln) < 60 and not ln.startswith("VINI DEL") and "VIEW" not in ln:
                section = ln
    return _dedupe(rows)


# ==========================================================================
# n631 La Locanda in Centro: 'Wine D.o.c.g.' / '€ 22,00' / 'Producer - Cl 75 -
# 13% vol.'; the same wines appear under several tabs (kept once); the house
# wine (fiasco) and beers are skipped (Paolo).
# ==========================================================================
def b19_locanda_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    rows: list[WineRow] = []
    section, house = "", False
    i = 0
    while i < len(lines):
        ln = lines[i]
        if ln.startswith("——"):
            section = ln.strip("— ").strip()
            i += 1
            continue
        if ln.startswith("Vino della Locanda"):
            house = True
        if (i + 2 < len(lines) and re.fullmatch(r"€\s*\d[\d.,]*", lines[i + 1])
                and re.search(r"(?i)\bcl\.?\s*\d", lines[i + 2])):
            prod_line = lines[i + 2]
            producer = re.split(r"\s+[-–]\s+(?=cl)|\s*[-–]?\s*cl\.?\s*\d", prod_line, flags=re.I)[0].strip(" -–")
            fm = re.search(r"(?i)cl\.?\s*(\d+)", prod_line)
            fmt = int(fm.group(1)) * 10 if fm else None
            wine = re.sub(r"^[A-Z][\w ]+:\s*", lambda m: m.group(0) if len(m.group(0)) > 25 else "", ln)
            if not house and not SKIP_RX.search(section + " " + ln) and fmt not in (375, 500):
                rows.append(_mk(venue_id, section, wine.rstrip("*"), producer or None, parse_price(lines[i + 1]),
                                " / ".join(lines[i:i + 3]), vintage=0, fmt=fmt))
            i += 3
            continue
        i += 1
    seen, out = set(), []
    for r in rows:
        k = (r.wine.lower(), (r.producer or "").lower(), r.vintage, r.format_ml)
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


# ==========================================================================
# n634 Cocò sul Mare: 'CHAMPAGNE' / 'REGION' / 'Producer' / 'Label · 100 €'.
# ==========================================================================
COCO_ITEM = re.compile(r"^(?P<wine>.+?)\s*·\s*(?P<price>\d[\d.,]*)\s*€\s*$")
COCO_MAIN = {"CHAMPAGNE", "BOLLE ITALIA", "BOLLE ESTERE", "BIANCHI", "BIANCHI ESTERI", "ROSSI", "ROSSI ESTERI",
             "ROSÈ", "ROSATI", "DOLCI", "VINI DOLCI"}


def b19_coco_html(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, producer, started = "", None, False
    for ln in _html_lines(raw):
        if ln == "WINE LIST":
            started = True
            continue
        if not started:
            continue
        if ln.startswith("+39") or ln == "Cookie":
            break
        m = COCO_ITEM.match(ln)
        if m:
            if producer:
                rows.append(_mk(venue_id, section, m.group("wine").replace("“", "").replace("”", ""), producer,
                                parse_price(m.group("price")), producer + " / " + ln, vintage=0))
            continue
        if ln.upper() == ln:
            if ln in COCO_MAIN:
                section = ln.title()
            producer = None
            continue
        producer = ln
    return _dedupe(rows)


# ==========================================================================
# n636 Santamonica: <p class="vino"> '"Label" Denomination - Producer (IGT 2022)
# 12% - Uve ... - [bottle icon] € 37, [glass icon] € 11'. Only the bottle
# price is kept; beers skipped (Paolo).
# ==========================================================================
def b19_santamonica_html(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows: list[WineRow] = []
    for p in soup.select("p.vino"):
        sec_el = p.find_previous("div", class_="sez-titolo")
        section = sec_el.get_text(" ", strip=True) if sec_el else ""
        if SKIP_RX.search(section):
            continue
        price = None
        for sp in p.select("span.prezzo-nowrap"):
            path = sp.find("path")
            if path is not None and path.get("fill-rule") == "evenodd":     # bottle icon
                price = parse_price(sp.get_text(" ", strip=True))
        if price is None:
            continue
        name_el = p.select_one("span.vino-nome")
        label = name_el.get_text(" ", strip=True).replace('"', "").strip() if name_el else ""
        txt = clean_space(p.get_text(" ", strip=True))
        after = txt[len(name_el.get_text(" ", strip=True)):] if name_el else txt
        head = re.split(r"\(|\s\d+(?:[.,]\d+)?\s?%|\s-\s*Uve|€", after)[0]
        m = re.match(r"^(?P<den>.*?)\s+-\s+(?P<prod>[^-]+?)\s*$", head.strip()) or \
            re.match(r"^(?P<den>)-\s+(?P<prod>[^-]+?)\s*$", head.strip())
        den, prod = (m.group("den"), m.group("prod")) if m else (head, None)
        if not prod and " - " in label:
            label, prod = label.rsplit(" - ", 1)
        nums = " ".join(x.get_text(" ", strip=True) for x in p.select("span.num-inline"))
        ym = re.search(r"\b(?:19|20)\d{2}\b", re.sub(r"(?i)sbocc\w*\.?\s*[\d/-]+|d[ée]g\w*\.?\s*[\d/-]+", "", nums))
        combined = _tidy(label + " " + den)
        if not prod and " - " in combined:
            combined, prod = combined.rsplit(" - ", 1)
        rows.append(_mk(venue_id, section, combined, prod, price, txt[:300],
                        vintage=int(ym.group(0)) if ym else 0))
    return _dedupe(rows)


# ==========================================================================
# n638 Locanda Pesciolino: 'Wine “Producer”' / '€' / '58' / 'Denomination, place,
# vol., year, sbocc.'. 'I Vini del Mese' (repeats the list), half bottles,
# dessert wines by the glass, spirits and alcohol-free skipped (Paolo).
# ==========================================================================
PESC_QUOTE = re.compile(r"^(?P<wine>.*?)\s*(?:“|``|\"|”)\s*(?P<prod>[^“”`\"]+?)\s*(?:”|``|\"|“)\s*$")
PESC_MAIN = {"bollicine": "Bollicine", "bianchi": "Bianchi", "rossi": "Rossi", "rosati": "Rosati",
             "rosé": "Rosati", "rosè": "Rosati", "vini dolci": "Vini dolci", "dessert": "Vini dolci",
             "vini dall'estero": ""}


def b19_pesciolino_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    rows: list[WineRow] = []
    section, skip, started = "", True, False
    i = 0
    while i < len(lines):
        ln = lines[i]
        low = ln.lower()
        if low in PESC_MAIN:
            section, skip, started = PESC_MAIN[low], False, True
            i += 1
            continue
        if low.startswith("i vini del mese"):
            skip = True
        elif re.search(r"distillat|grappe|amari|liquori|mezze bottiglie|piccoli formati|al bicchiere|al calice", low) \
                and len(ln) < 40:
            skip = True
        if started and not skip and i + 2 < len(lines) and lines[i + 1] == "€" and re.fullmatch(r"\d[\d.,]*", lines[i + 2]):
            desc = lines[i + 3] if i + 3 < len(lines) else ""
            m = PESC_QUOTE.match(ln)
            wine, prod = (m.group("wine"), m.group("prod")) if m else (ln, None)
            if wine.isupper():
                wine, prod = _smart_title(wine), _smart_title(prod) if prod else prod
            years = YEAR_RX.findall(re.sub(r"(?i)sbocc\w*\.?\s*(?:19|20)\d{2}", "", desc + " " + wine))
            fmt = 1500 if re.search(r"(?i)magnum", ln + desc) else None
            if not SKIP_RX.search(ln + " " + desc) and not HALF_RX.search(ln + " " + desc):
                rows.append(_mk(venue_id, section, re.sub(r"(?i)^magnum\s+", "", wine), prod,
                                parse_price(lines[i + 2]), " / ".join(lines[i:i + 4]),
                                vintage=int(years[0]) if years else 0, fmt=fmt))
            i += 3
            continue
        i += 1
    return _dedupe(rows)


# ==========================================================================
# n643 Enoteca Bonanni: two WordPress posts (spumanti, champagne) fetched with
# pages_crawl; numbered entries 'N)' / 'Producer, Region' / 'Wine' / '€ 23,80'.
# Shop prices; magnums kept as 1.5 l.
# ==========================================================================
def b19_bonanni_pages(venue_id: str, raw: bytes) -> list[WineRow]:
    from .region_extra import _blob_pages
    rows: list[WineRow] = []
    for page in _blob_pages(raw):
        section = "Champagne" if "champagne" in page.get("url", "").lower() else "Spumanti"
        soup = _soup(page["html"])
        body = soup.select_one(".entry-content") or soup
        lines = _html_lines(str(body))
        norm: list[str] = []
        for ln in lines:
            if norm and (ln.startswith(",") or len(norm[-1]) == 1 or norm[-1] == "€"):
                norm[-1] = (norm[-1] + ("" if len(norm[-1]) == 1 or ln.startswith(",") else " ") + ln)
            else:
                norm.append(ln)
        entries, cur = [], None
        for ln in norm:
            if re.fullmatch(r"\d{1,3}\)", ln):
                cur = []
                entries.append(cur)
            elif cur is not None:
                cur.append(ln)
        for e in entries:
            pidx = [i for i, l in enumerate(e) if re.fullmatch(r"€\s*\d[\d.,]*", l)]
            if not pidx or pidx[0] < 1:
                continue
            header = " ".join(e[:pidx[0] - 1])
            producer = header.split(",")[0].strip() if "," in header else (header or None)
            if producer and re.search(r"(?i)^piemonte|^veneto|^toscana|^lombardia|^trentino|^italia|^prosecco", producer):
                producer = None                                  # a region heading, not a producer
            prev = None
            for i in pidx:
                name = e[i - 1].replace("’61", "61").replace("'61", "61")
                if re.fullmatch(r"€\s*\d[\d.,]*", name):
                    continue
                fmt = 1500 if re.search(r"(?i)magnum", name) else None
                wine = _tidy(re.sub(r"(?i)\bmagnum\b", " ", name)) or prev or name
                if not fmt:
                    prev = wine
                if SKIP_RX.search(name) or re.search(r"(?i)confezion|cofanett|astuccio", name):
                    continue
                rows.append(_mk(venue_id, section, wine, producer, parse_price(e[i]), header + " / " + name + " " + e[i],
                                vintage=0, fmt=fmt))
    return _dedupe(rows)


# ==========================================================================
# n697 Osterietta (San Donato Milanese): tabs (Champagne, Bollicine italiane,
# Vini bianchi, ...) of '.prodotto-right' cards: <h4>WINE ... – PRODUCER</h4>,
# grapes, notes, <span>90€</span>. Producer after the last dash or closing
# quote, else a producer learnt from other cards (or a repeated ending).
# Magnums and the small-bottle tabs are dropped (Paolo: no magnums).
# ==========================================================================
def _learn_tail_producer(titles: list[str]) -> tuple[set, dict]:
    from collections import Counter
    known = set()
    for t in titles:
        m = re.search(r"\s[–-]\s+(?P<p>[^–-]+)$", t) or re.search(r"[”“\"]\s+(?P<p>[^”“\"]+)$", t)
        if m and len(m.group("p").split()) <= 5:
            known.add(m.group("p").strip())
    tails = Counter()
    for t in titles:
        toks = t.split()
        for n in (1, 2, 3):
            if len(toks) > n:
                tails[" ".join(toks[-n:])] += 1
    return known, tails


def _tail_producer(t: str, known: set, tails) -> tuple[str, str | None]:
    m = re.search(r"\s[–-]\s+(?P<p>[^–-]+)$", t) or re.search(r"[”“\"]\s+(?P<p>[^”“\"]+)$", t)
    if m and len(m.group("p").split()) <= 5:
        return t[:m.start()].strip(" –-"), m.group("p").strip()
    for k in sorted(known, key=len, reverse=True):
        if t.endswith(" " + k):
            return t[:-len(k)].strip(" –-"), k
    toks = t.split()
    for n in (3, 2):
        if len(toks) > n + 1 and tails[" ".join(toks[-n:])] >= 2 and not YEAR_RX.search(" ".join(toks[-n:])):
            return " ".join(toks[:-n]), " ".join(toks[-n:])
    return t, None


OST_SUFFIX = ["GUIBORAT", "BILLECART-SALMON", "DEUTZ", "LAURENT-PERRIER", "LAURENT PERRIER", "GASTON CHIQUET",
              "MAISON RUINART", "JACQUESSON", "MOET&CHANDON", "LOUIS ROEDERER", "MONTEROSSA", "FERRARI", "CERETTO",
              "QUERCIABELLA", "MAISON ANSELMET", "SANDRO FAY", "ELENA WALCH", "DOMÌNI VENETI", "ALLEGRINI", "BERTANI",
              "MATTEO CORREGGIA", "ODDERO", "VIETTI", "TENUTA SAN GUIDO", "TENUTE LUCE", "GAJA", "TENUTA ORNELLAIA",
              "DE LADOUCETTE", "YARDEN", "SAN LEONARDO", "PERRIER-JOUËT", "VEUVE FOURNY & FILS", "PASCAL AGRAPART",
              "R. POUILLON & FILS", "MAISON HENRIOT"]
OST_PREFIX = {"KRUG": "Krug", "FOR ENGLAND": "Contratto", "FRANCIACORTA DOCG EXTRA BRUT ” ALMA": "Bellavista",
              "FRANCIACORTA RISERVA DOCG – VITTORIO MORETTI": "Bellavista", "MONTEVERTINE": "Montevertine",
              "FOSSO DI CORSANO – TERENZUOLA": "Terenzuola", "HEBO – PETRA": "Petra", "PINOT NERO TRENTINO D.O.C. VIGNA CANTANGHEL": "Maso Cantanghel",
              "ROSSO DELLE DOLOMITI I.G.T. ” TERRE DI SAN LEONARDO": "Tenuta San Leonardo"}


def b19_osterietta_html(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    tabs = {a.get("href", "")[1:]: a.get_text(" ", strip=True) for a in soup.select('a[href^="#tab-"]')}
    items = []
    for h in soup.select(".prodotto-right h4"):
        tab = h.find_parent("div", id=lambda x: bool(x) and x.startswith("tab-"))
        section = tabs.get(tab.get("id"), "") if tab else ""
        right = h.find_parent(class_="prodotto-right")
        price_el = right.find("span", recursive=False) if right else None
        title = clean_space(h.get_text(" ", strip=True))
        items.append((section, title, price_el.get_text(" ", strip=True) if price_el else ""))
    known, tails = _learn_tail_producer([t for _, t, _ in items])
    rows: list[WineRow] = []
    for section, title, price in items:
        if re.search(r"(?i)piccol", section) or MAGNUM_RX.search(title) or SKIP_RX.search(title):
            continue
        vintage = 0
        ym = YEAR_RX.search(title)
        if ym:
            vintage = int(ym.group(0))
        pre = next((k for k in OST_PREFIX if title.startswith(k)), None)
        suf = next((k for k in OST_SUFFIX if title.endswith(" " + k)), None)
        if pre:
            prod = OST_PREFIX[pre]
            wine = re.sub(r"^(KRUG|HEBO|FOSSO DI CORSANO)\s+–\s+(?:PETRA|TERENZUOLA)?", r"\1 ", title) if pre != "KRUG" \
                else title.split("–", 1)[1]
            wine = re.sub(r"\s+–\s+(?:PETRA|TERENZUOLA|VITTORIO MORETTI)", " ", wine)
        elif suf:
            wine, prod = title[:-len(suf)].strip(" –-"), suf
        else:
            wine, prod = _tail_producer(title, known, tails)
        prod = re.sub(r"\s*\(.*$|,.*$", "", prod or "").strip() or None
        rows.append(_mk(venue_id, "" if "mondo" in section.lower() else section,
                        _smart_title(wine.replace("”", " ").replace("“", " ").replace('"', " ")),
                        _smart_title(prod) if prod else None, parse_price(price), title + " " + price, vintage=vintage))
    return _dedupe(rows)


# ==========================================================================
# n1515 Il Sorpasso (Laveno-Mombello): 'PRODUCER | wine | grape | 2019' / '€' / '26'
# under region and colour headings (BOLLE, BIANCHI, ROSATI, ROSSI, DOLCI).
# ==========================================================================
SORP_MAIN = {"BOLLE": "Bollicine", "BOLLICINE": "Bollicine", "BIANCHI": "Bianchi", "ROSATI": "Rosati",
             "ROSSI": "Rossi", "DOLCI": "Dolci"}


def b19_sorpasso_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    rows: list[WineRow] = []
    section, region = "", None
    for i, ln in enumerate(lines):
        if ln in SORP_MAIN:
            section = SORP_MAIN[ln]
            continue
        if ln.isupper() and "|" not in ln and len(ln) < 25 and ln not in ("ITA", "ENG"):
            region = ln.title()
            continue
        if "|" not in ln or i + 2 >= len(lines) or lines[i + 1] != "€" or not re.fullmatch(r"\d[\d.,]*", lines[i + 2]):
            continue
        parts = [p.strip() for p in ln.split("|") if p.strip()]
        if len(parts) < 2:
            continue
        year = None
        if re.fullmatch(r"(?:19|20)\d{2}|s\.?\s?a\.?", parts[-1], re.I):
            year = parts.pop()
        producer, wine = parts[0], parts[1]
        grapes = parts[2] if len(parts) > 2 else None
        if SKIP_RX.search(ln):
            continue
        rows.append(_mk(venue_id, section, _smart_title(wine.lower()), _smart_title(producer.lower()),
                        parse_price(lines[i + 2]), ln + " € " + lines[i + 2],
                        vintage=int(year) if year and year[0].isdigit() else 0, grapes=grapes, region=region))
    return _dedupe(rows)


# ==========================================================================
# n1550 Antica Osteria Cavallini: TablePress table 'Tipologia / Etichetta |
# Cantina | Regione' with <h5> section rows (the price column is empty: the
# site publishes no prices). Half-bottle sections give 375 ml.
# ==========================================================================
def b19_cavallini_html(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows: list[WineRow] = []
    for t in soup.select("table.tablepress"):
        section, fmt = "", None
        for tr in t.select("tbody tr"):
            tds = tr.find_all("td")
            if not tds:
                continue
            h5 = tds[0].find("h5")
            if h5:
                section = h5.get_text(" ", strip=True)
                fmt = 375 if "MEZZE" in section.upper() else None
                section = re.sub(r"(?i)\s*mezze bottiglie", "", section)
                continue
            if len(tds) < 3 or not tds[1].get_text(strip=True):
                continue
            first = tds[0]
            parts = [clean_space(x) for x in first.get_text("\n").split("\n") if clean_space(x)]
            wine = parts[0] if parts else ""
            extra = " ".join(parts[1:])
            producer = clean_space(tds[1].get_text(" ", strip=True))
            price = parse_price(tds[3].get_text(" ", strip=True)) if len(tds) > 3 else None
            if SKIP_RX.search(section + " " + wine):
                continue
            f = 1500 if re.search(r"(?i)magnum|1[,.]5\s*lt", wine + " " + extra) else fmt
            y = re.findall(r"(?:19|20)\d{2}", re.sub(r"(?i)sboccatura\s+\w+\s+\d{4}", "", wine))
            rows.append(_mk(venue_id, section, wine.replace("“", "").replace("”", ""), producer, price,
                            " | ".join([wine, extra, producer]), vintage=int(y[0]) if y else 0, fmt=f,
                            region=clean_space(tds[2].get_text(" ", strip=True)) or None))
    return _dedupe(rows)


# ==========================================================================
# n1552 Osteria del Treno (English page): 'Wine ’23 “Label”' / 'Producer' /
# '35 €' under RED/WHITE/SPARKLING/DESSERT WINES (the list is printed twice);
# stops at the spirits and house-wine (carafe) part.
# ==========================================================================
TRENO_MAIN = {"RED WINES": "Reds", "WHITE WINES": "Whites", "SPARKLING WINES": "Sparkling",
              "DESSERT WINES": "Dessert wines", "ROSÉ WINES": "Rosé", "ROSE WINES": "Rosé"}


def b19_treno_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    rows: list[WineRow] = []
    section = None
    for i, ln in enumerate(lines):
        if ln in TRENO_MAIN:
            section = TRENO_MAIN[ln]
            continue
        if section and (ln in ("GRAPPE", "HOUSE WINE", "WHISKY") or ln.startswith("LiQUORS")):
            section = None
            continue
        if not section:
            continue
        inline = re.fullmatch(r"(?P<t>.+?)\s+(?P<p>\d[\d.,]*)\s*€", ln)
        if inline and not re.fullmatch(r"\d[\d.,]*\s*€", ln):
            t = inline.group("t")
            cut = None
            for m in re.finditer(r"[’‘']\d{2}\b|”|\)", t):
                cut = m.end()
            if not cut or cut >= len(t) - 2:
                continue
            wine, producer = t[:cut], t[cut:].strip(" -–")
            if SKIP_RX.search(wine) or HALF_RX.search(wine):
                continue
            sec = "Rosé" if section == "Whites" and re.search(r"(?i)rosato|rosé|rosè", wine) else section
            rows.append(_mk(venue_id, sec, wine.replace("“", "").replace("”", ""), producer,
                            parse_price(inline.group("p")), ln, vintage=0))
            continue
        if i + 2 >= len(lines) or not re.fullmatch(r"\d[\d.,]*\s*€", lines[i + 2]):
            continue
        if re.fullmatch(r"\d[\d.,]*\s*€", ln) or re.fullmatch(r"\d[\d.,]*\s*€", lines[i + 1]):
            continue
        wine, producer = ln, lines[i + 1]
        if SKIP_RX.search(wine) or HALF_RX.search(wine):
            continue
        rows.append(_mk(venue_id, section, wine.replace("“", "").replace("”", "").replace("(vivace)", "vivace"),
                        producer, parse_price(lines[i + 2]), " / ".join(lines[i:i + 3]), vintage=0))
    return _dedupe(rows)


# ==========================================================================
# n1555 28 Posti (Milano): blocks 'Producer' / 'WINE' / 'REGION' / '(grapes)' /
# '60 €'; a block with one extra leading line starts a new section
# (Bollicine, Bollicine estere, Bianchi, ...). Calici excluded.
# ==========================================================================
def b19_28posti_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    try:
        lines = lines[lines.index("CARTA DEI VINI") + 1:]
    except ValueError:
        pass
    rows: list[WineRow] = []
    section, block = "", []
    for ln in lines:
        if not re.fullmatch(r"\d[\d.,]*\s*€", ln):
            block.append(ln)
            continue
        price, b, block = parse_price(ln), block, []
        gi = next((k for k in range(len(b) - 1, -1, -1) if b[k].startswith("(")), None)
        if gi is None or gi < 3:
            continue
        head = [h for h in b[:gi - 3] if h != "€"]
        if head:
            section = head[-1]
        producer, wine, region, grapes = b[gi - 3], b[gi - 2], b[gi - 1], b[gi].strip("()")
        if re.search(r"(?i)calic|bicchier|glass|sidr|birr", section) or SKIP_RX.search(wine) \
                or re.search(r"(?i)sidro", grapes):
            continue
        rows.append(_mk(venue_id, section, _smart_title(wine), producer, price, " / ".join(b + [ln]),
                        vintage=0, grapes=grapes, region=region.title()))
    return _dedupe(rows)


# ==========================================================================
# n1558 Alla Cadrega (Milano, English page): 'Wine' / '23,00 €' /
# '[Type -] Region - [Organic Wine -] Producer' under REDS/WHITES/ROSÉ & BUBBLES
# /HALF BOTTLES headings; glasses, beers and spirits skipped.
# ==========================================================================
def b19_cadrega_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    rows: list[WineRow] = []
    section, fmt, seen = None, None, set()
    for i, ln in enumerate(lines):
        up = ln.upper()
        if re.fullmatch(r"(REDS|WHITES|ROSÉ & BUBBLES|HALF BOTTLES|WINES BY THE GLASS|BEERS|COCKTAILS|SOFT DRINKS|"
                        r"COFFEE SHOP|DIGESTIFS.*|WHISKY.*|OUR MENU)\b.*", up):
            nxt = lines[i + 1] if i + 1 < len(lines) else ""
            if re.fullmatch(r"(REDS|WHITES|ROSÉ|HALF|WINES BY|BEERS|COCKTAILS|SOFT|COFFEE|DIGESTIFS|WHISKY).*", nxt.upper()):
                continue                                          # the tab index, not the list
            section = ("Rossi" if up.startswith("REDS") else "Bianchi" if up.startswith("WHITES")
                       else "Rosé e bollicine" if up.startswith("ROS") else "half" if up.startswith("HALF") else None)
            fmt = 375 if section == "half" else None
            continue
        if not section or i + 2 >= len(lines) or not re.fullmatch(r"\d[\d.,]*\s*€", lines[i + 1]):
            continue
        parts = [p.strip() for p in lines[i + 2].split(" - ")]
        producer = parts[-1] if len(parts) >= 2 else None
        kind = " ".join(parts[:-1]).lower()
        sec = section
        if section == "half":
            sec = "Rossi" if "red" in kind else "Bianchi" if "white" in kind else "Rosati" if "ros" in kind else ""
        elif "sparkling" in kind and section == "Rosé e bollicine":
            sec = "Bollicine"
        elif "rosé" in kind or "rose wine" in kind:
            sec = "Rosati"
        elif "sweet" in kind:
            sec = "Dolci" if section != "Rossi" else section
        if SKIP_RX.search(ln):
            continue
        rows.append(_mk(venue_id, sec, ln.replace('"', " ").replace("“", " ").replace("”", " "), producer,
                        parse_price(lines[i + 1]), " / ".join(lines[i:i + 3]), vintage=0, fmt=fmt))
    return _dedupe(rows)


# ==========================================================================
# n625 Enoteca Salvadori: WooCommerce Store API (fetcher woo_store). Names
# 'WINE 2022-PRODUCER LT. 0,75'; producer from the 'Cantina-Marca' attribute.
# Only wine categories and in-stock products (Paolo: no spirits, food, gifts,
# sold-out items).
# ==========================================================================
SALV_CATS = {"Spumanti": "Spumanti", "Champagne": "Champagne", "Bianchi": "Bianchi", "Rosè": "Rosati",
             "Rossi": "Rossi", "Vini da Dessert": "Vini da dessert"}


def b19_salvadori_woo(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    for p in json.loads(raw)["products"]:
        cats = p.get("categories") or []
        sec = next((SALV_CATS[c] for c in SALV_CATS if c in cats), None)
        if not sec or p.get("in_stock") is False or "Idee Regalo" in cats:
            continue
        name = clean_space(p.get("name") or "")
        attrs = p.get("attributes") or {}
        if re.search(r"(?i)confezion|cassett|astuccio|\bkit\b|box", name) or SKIP_RX.search(name):
            continue
        fmt_txt = " ".join(attrs.get("Formato") or []) + " " + name
        m = re.search(r"(?i)(?:lt\.?|l)\s*(\d+[,.]\d+)|(\d+[,.]\d+)\s*l\b", fmt_txt)
        fmt = None
        if m:
            litres = float((m.group(1) or m.group(2)).replace(",", "."))
            fmt = int(round(litres * 1000))
            if fmt < 700 and fmt != 500 and fmt != 375:
                continue
        producer = (attrs.get("Cantina-Marca") or [None])[0]
        wine = re.sub(r"(?i)[-\s]*\blt\.?\s*\d+[,.]\d+.*$", "", name)
        if producer:
            wine = re.sub(r"(?i)\s*-\s*" + re.escape(producer).replace(r"\-", "[- ]") + r"\s*$", "", wine)
        if re.search(r"\S-\S", wine):
            head, tail = wine.rsplit("-", 1)
            if len(tail.split()) <= 4 and not re.search(r"(?i)\b(doc|docg|igt|igp|aoc)\b|\d", tail):
                wine = head
                if not producer or producer.lower().startswith("prod "):
                    producer = _smart_title(tail.strip().lower())
        y = YEAR_RX.search(wine)
        try:
            price = int(p["price"]) / 10 ** int(p.get("minor", 2)) if p.get("price") else None
        except (TypeError, ValueError):
            price = None
        rows.append(_mk(venue_id, sec, _smart_title(wine.strip(" -").lower()),
                        producer.replace("-", " ") if producer else None, price, name,
                        vintage=int(y.group(0)) if y else 0, fmt=fmt,
                        region=(attrs.get("Regioni") or [None])[0]))
    return _dedupe(rows)


# ==========================================================================
# n642 Econegozio La Formica: Shopify collection 'lenoteca' (fetcher shopify).
# Titles 'Vino bianco Pico, La Biancara di Angiolino Maule – 0,75 cl'; producer
# = vendor. Beers, cider, vermouth, spirits and bag-in-box dropped (Paolo).
# ==========================================================================
def b19_formica_shop(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    for p in json.loads(raw)["products"]:
        title = clean_space(p.get("title") or "")
        tags = [t.lower() for t in p.get("tags") or []]
        typ = (p.get("type") or "").lower()
        if (not typ.startswith("vin") or any(t in tags for t in ("birre", "liquore", "sidro"))
                or re.search(r"(?i)birra|sidro|vermouth|bag ?in ?box|\bbib\b|amaro|grappa|\bgin\b|liquore|mirto|"
                             r"lattina|\b33 cl|\b50 cl", title) or SKIP_RX.search(title)):
            continue
        var = [v for v in p.get("variants") or [] if v.get("available") is not False]
        if not var:
            continue
        vendor = clean_space(p.get("vendor") or "") or None
        fmt = 1500 if re.search(r"(?i)magnum|1[,.]5\s*l", title) else None
        wine = re.sub(r"\s*[-–]?\s*\b0?[,.]?75\s*(?:cl|lt|l)\b.*$", "", title, flags=re.I)
        wine = re.sub(r"(?i)^vino\s+(?:(?:bianco|rosso|rosato|spumante)\s+(?!di\s))?"
                      r"(?:(?:frizzante|rifermentato|dolce)\s+)?", "", wine).strip(" ,-–")
        wine = re.sub(r"(?i)\s+di\s+franco$", "", wine)
        if vendor:
            vm = None
            for vm in re.finditer(r"(?i)(?:,|\s[–-]|\s)\s*(?:di\s+)?(?:az\.?\s*agr\.?\s*)?" + re.escape(vendor[:5]), wine):
                pass
            if vm and vm.start() > 0:
                wine = wine[:vm.start()]
        wine = re.sub(r"(?i),?\s*(?:az\.?\s*agr\.?|di)\s*$", "", wine).strip(" ,-–\"")
        if not wine:
            wine = vendor or title
        if "bolle" in tags or "metodo classico" in tags or re.search(r"(?i)spumante|champagne", title):
            sec = "Bollicine"
        elif "vini dolci" in tags or "dolce" in typ:
            sec = "Vini dolci"
        elif "vini rosati" in tags:
            sec = "Rosati"
        elif "vini rossi" in tags or re.search(r"(?i)^vino rosso", title):
            sec = "Rossi"
        elif "vini bianchi" in tags or re.search(r"(?i)^vino bianco", title):
            sec = "Bianchi"
        elif "vini rifermentati e ancestrali" in tags:
            sec = "Rifermentati"
        else:
            sec = ""
        rows.append(_mk(venue_id, sec, wine.replace('"', "").replace("“", "").replace("”", ""), vendor,
                        parse_price(var[0].get("price")), title, vintage=0, fmt=fmt))
    return _dedupe(rows)


REGION_IMPORTERS = {
    "b19_formica_shop": b19_formica_shop,
    "b19_salvadori_woo": b19_salvadori_woo,
    "b19_cadrega_html": b19_cadrega_html,
    "b19_28posti_html": b19_28posti_html,
    "b19_treno_html": b19_treno_html,
    "b19_cavallini_html": b19_cavallini_html,
    "b19_sorpasso_html": b19_sorpasso_html,
    "b19_osterietta_html": b19_osterietta_html,
    "b19_bonanni_pages": b19_bonanni_pages,
    "b19_pesciolino_html": b19_pesciolino_html,
    "b19_santamonica_html": b19_santamonica_html,
    "b19_coco_html": b19_coco_html,
    "b19_locanda_html": b19_locanda_html,
    "b19_ippogrifo_pages": b19_ippogrifo_pages,
    "b19_tremerli_html": b19_tremerli_html,
    "b19_giotto_pdf": b19_giotto_pdf,
    "b19_termesangiovanni_pdf": b19_termesangiovanni_pdf,
    "b19_elvolt_pdfs": b19_elvolt_pdfs,
    "b19_lesrouges_pdf": b19_lesrouges_pdf,
    "b19_ventitre_pdf": b19_ventitre_pdf,
    "b19_cicale_pdf": b19_cicale_pdf,
    "b19_ribot_pdf": b19_ribot_pdf,
    "b19_torredipisa_pdf": b19_torredipisa_pdf,
    "b19_allalunga_pdf": b19_allalunga_pdf,
    "b19_santateresa_pdf": b19_santateresa_pdf,
    "b19_quattromori_pdf": b19_quattromori_pdf,
    "b19_pellico_pdf": b19_pellico_pdf,
    "b19_brunello_pdf": b19_brunello_pdf,
    "b19_marinetta_pdf": b19_marinetta_pdf,
    "b19_vizio_pdf": b19_vizio_pdf,
    "b19_parravicini_pdf": b19_parravicini_pdf,
    "b19_clandestina_pdf": b19_clandestina_pdf,
}
REGION_FETCHERS: dict = {}
