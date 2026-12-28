"""Importers for Paolo's batch 08 (Emilia-Romagna outside the provincial
capitals: Imola, Piacenza, Reggio Emilia, Parma and Modena provinces).
Sources are in sources_b08.json (ids ``n<census>_<slug>``).

Every importer has the usual signature ``fn(venue_id, raw) -> list[WineRow]``
and is registered in ``REGION_IMPORTERS`` under a ``b08_`` name. Paolo's
per-venue notes (skip glasses, half bottles, magnums, beer, spirits, house
wine...) are applied in each importer; pipeline.keep_row removes the rest.
"""
from __future__ import annotations

import json
import re
import subprocess
import tempfile

from .model import WineRow
from .producers import guess as _guess_producer
from .shops import _soup
from .textutil import clean_space, find_vintage, parse_price

YEAR = r"(?:19[4-9]\d|20[0-3]\d)"
YEAR_RX = re.compile(rf"(?<!\d){YEAR}(?!\d)")
GLASS_RX = re.compile(r"calice|calici|al bicchiere|by the glass|mescita|sbicchier|coravin", re.I)
SKIP_RX = re.compile(r"birr|beer|cocktail|distillat|spirit|liquor|liquori|amar[io]\b|grapp|whisk|\brum\b|\bgin\b|"
                     r"vodka|cognac|armagnac|calvados|analcol|alcohol.?free|zero alcol|sake|sidr|cider|cidre|"
                     r"vermouth|aromatizzat|soft drink|acqua|caff[eè]|\btea\b|bibite|vino della casa|vini della casa|"
                     r"sfuso|degustazion", re.I)
HALF_RX = re.compile(r"0[,.]375|37[,.]5\s*cl|\b375\s*ml|mezz[ae]\b|mezzine|half", re.I)
BIG_RX = re.compile(r"magnum|1[,.]5\s*l|150\s*cl|jeroboam|doppio magnum|\b3\s*l\b|grandi formati|formati speciali", re.I)
EURO_RX = re.compile(r"€\.?\s*(\d{1,4}(?:[.,]\d{3})*(?:[.,]\d{1,2})?)|(\d{1,4}(?:[.,]\d{1,2})?)\s*€")


# ==========================================================================
# Shared helpers
# ==========================================================================
def _pdftext(raw: bytes, *args: str) -> str:
    """pdftotext with extra flags (default -layout); damaged input -> ''."""
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(raw)
        f.flush()
        out = subprocess.run(["pdftotext", *(args or ("-layout",)), f.name, "-"], capture_output=True, check=False)
    return out.stdout.decode("utf-8", errors="replace")


def _pages(raw: bytes) -> int:
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(raw)
        f.flush()
        out = subprocess.run(["pdfinfo", f.name], capture_output=True, check=False).stdout.decode("utf-8", "replace")
    m = re.search(r"Pages:\s+(\d+)", out)
    return int(m.group(1)) if m else 0


def _page_size(raw: bytes) -> tuple[float, float]:
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(raw)
        f.flush()
        out = subprocess.run(["pdfinfo", f.name], capture_output=True, check=False).stdout.decode("utf-8", "replace")
    m = re.search(r"Page size:\s+([\d.]+) x ([\d.]+)", out)
    return (float(m.group(1)), float(m.group(2))) if m else (595.0, 842.0)


def _halves(raw: bytes) -> list[str]:
    """Landscape 2-up pages: text of the left half, then the right half, page by page."""
    w, h = _page_size(raw)
    out = []
    for p in range(1, _pages(raw) + 1):
        for x in (0, int(w / 2)):
            out.append(_pdftext(raw, "-layout", "-f", str(p), "-l", str(p), "-x", str(x), "-y", "0",
                                "-W", str(int(w / 2) + 1), "-H", str(int(h) + 1)))
    return out


def _tidy(s: str | None) -> str:
    return clean_space(re.sub(r"^[\s,;:–—\-|·•*.]+|[\s,;:–—\-|·•*]+$", "", s or ""))


def _no_year(s: str) -> str:
    return _tidy(YEAR_RX.sub(" ", s))


def _price(s: str | None) -> float | None:
    """'1.200,00' / '1200.00' / '85' / '85,-' / '€ 32,50' -> float."""
    if not s:
        return None
    t = re.sub(r"(?i)€|eur[o]?\b", "", s).strip().rstrip(",-").strip()
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?", t):
        return float(t.split(",")[0].replace(".", "") + "." + (t.split(",")[1] if "," in t else "0"))
    if re.fullmatch(r"\d{1,4}", t):
        return float(t)
    if re.fullmatch(r"\d{1,4}[.,]\d{1,2}", t):
        return float(t.replace(",", "."))
    return parse_price(t)


def _cells(line: str, gap: int = 2) -> list[str]:
    return [c.strip() for c in re.split(r"\s{%d,}" % gap, line.strip()) if c.strip()]


def _short_year(s: str) -> int | None:
    """'25' -> 2025, '98' -> 1998 (lists that print two-digit vintages)."""
    if not re.fullmatch(r"\d{2}", s or ""):
        return None
    y = int(s)
    return 2000 + y if y <= 30 else 1900 + y


def _sec_kind(s: str) -> str | None:
    """A heading that names a wine type -> that heading, else None."""
    t = s.lower()
    if re.search(r"champagne|bollicin|spumant|metodo classico|franciacorta|trento ?doc|sparkling|frizzant|"
                 r"alta langa|cr[eé]mant|rifermentat|rosat|ros[eéè]\b|bianch|ross[io]\b|dolc|passit|dessert|"
                 r"meditazione|orange|macerat|fortificat|ossidativ|vini? (?:fermi|tranquill|naturali)|lambrusc", t):
        return s
    return None


def _row(vid, section, wine, producer, price, raw, vintage=None, fmt=750, glass=None, region=None,
         grapes=None) -> WineRow:
    wine = _tidy(wine)
    producer = _tidy(producer) or None
    flags = []
    if not producer:
        flags.append("producer_missing")
    if price is None and glass is None:
        flags.append("price_missing")
    if vintage is None:
        vintage = find_vintage(wine)
    if vintage:
        wine = _tidy(re.sub(rf"\s*(?<!\d){vintage}(?!\d)\.?", " ", wine)).replace(" ,", ",").replace("( )", "") \
            or wine
        wine = _tidy(re.sub(r"\(\s*\)|\s[-–]\s*$", " ", wine))
    return WineRow(venue_id=vid, section=clean_space(section or ""), wine=wine, producer=producer, vintage=vintage,
                   format_ml=fmt, price_bottle=price, price_glass=glass, region=region, grapes=grapes,
                   raw=clean_space(raw)[:400], flags=flags)


def _cap(s: str | None) -> str | None:
    """'CANTINA TERLANO' -> 'Cantina Terlano' (only all-caps text is changed)."""
    if not s or s != s.upper():
        return s
    return re.sub(r"\b(D|L|Dell|Dall|Nell|Sull)'(\w)", lambda m: m.group(1) + "'" + m.group(2).upper(),
                  " ".join(w.capitalize() if len(w) > 1 or w.isalpha() else w for w in s.lower().split()))


def _dedupe(rows: list[WineRow]) -> list[WineRow]:
    seen, out = set(), []
    for r in rows:
        k = (r.wine.lower(), (r.producer or "").lower(), r.vintage, r.format_ml, r.price_bottle)
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def _strip_trail_year(name: str) -> tuple[str, int | None]:
    m = re.search(rf"[,\s]*\b({YEAR})\.?\s*$", name)
    if m:
        return _tidy(name[:m.start()]), int(m.group(1))
    return name, find_vintage(name)


# ==========================================================================
# 988 Osteria San Pietro (Ozzano): landscape 2-up PDF; per wine
# "Name ... 13% vol.   € 18.00" then "Label - Producer - Town (Bo)".
# ==========================================================================
_PROV = re.compile(r"\s*\([A-Z][A-Za-z]\)\s*$")
_PRODUCER_WORD = re.compile(r"^(?:Tenuta|Tenute|Cantina|Cantine|Fattoria|Podere|Poderi|Az\.|Azienda|Castello|Villa|"
                            r"Agricola|Vigneti|Corte)\b", re.I)


def _sanpietro_producer(line: str) -> tuple[str | None, str | None]:
    """'Label - Producer - Town (Bo)' -> (producer, label)."""
    line = re.sub(r"\s*\([A-Z][A-Za-z]\)(?=\s+[-–])", "", _PROV.sub("", line))
    parts = [p.strip() for p in re.split(r"\s+[-–]\s+", line) if p.strip()]
    if len(parts) >= 3:
        return parts[-2], " ".join(parts[:-2])
    if len(parts) == 2:
        if _PRODUCER_WORD.search(parts[1]):
            return parts[1], parts[0]
        return parts[0], None
    return (parts[0] if parts else None), None


def b08_sanpietro_pdf(vid: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, skip = "", False
    for half in _halves(raw):
        lines = [l for l in half.splitlines() if l.strip()]
        i = 0
        while i < len(lines):
            line = lines[i].strip()
            i += 1
            if re.fullmatch(r"(?:Vini|Le bollicine)\s+[\w ]+|Vini [\w ]+", line) and len(line) < 40:
                section = line
                skip = bool(re.search(r"aromatizzat|mescita|calice", line, re.I))
                continue
            if re.match(r"Birr", line):
                skip = True
                section = line
                continue
            if skip or not re.search(r"\d+(?:[,.]\d)?\s*%\s*(?:vol|Bio)", line):
                continue
            if re.search(r"\(litro\)|125\s*ml|\(½", line) or GLASS_RX.search(line):
                continue
            m = re.search(r"€\s*(\d+(?:[.,]\d{1,2})?)\s*$", line)
            name = line[:m.start()] if m else line
            price = _price(m.group(1)) if m else None
            look = [re.sub(r"\s+MAGNUM\s*€.*", "", la) for la in lines[i:i + 3]]
            if price is None:
                for la in look[:2]:
                    mm = re.fullmatch(r"\s*€\s*(\d+(?:[.,]\d{1,2})?)\s*", la)
                    if mm:
                        price = _price(mm.group(1))
                        break
            prod_line = next((la.strip() for la in look if _PROV.search(la.strip()) and "€" not in la), None)
            if price is None or "(litro)" in " ".join(look[:2]):
                continue
            if price and price >= 1000 and re.search(r"€\s*\d{4}\s*$", line):
                price = price / 100                      # '€ 3200' = 32.00 with the point lost
            producer, label = _sanpietro_producer(prod_line or "")
            fmt = 500 if re.search(r"50\s*cl", name) else 750
            name = re.sub(r"-\s*50\s*cl\.?", " ", name)
            name = re.sub(r"\s*\d+(?:[,.]\d)?\s*%\s*(?:vol\.?)?", " ", name)
            name = re.sub(r"\((?:novità|a Km zero)\)|\bBio\b", " ", name, flags=re.I)
            wine = _tidy(re.sub(r"\s+-\s+", " ", f"{name} {label}" if label else name))
            rows.append(_row(vid, section, wine, producer, price, line + " | " + (prod_line or ""), fmt=fmt))
            for la in lines[i:i + 3]:
                mg = re.search(r"MAGNUM\s*€\s*(\d+(?:[.,]\d{1,2})?)", la)
                if mg:
                    rows.append(_row(vid, section, wine, producer, _price(mg.group(1)), la, fmt=1500))
    return _dedupe(rows)


# ==========================================================================
# Generic table reader: one wine per line, cells split by runs of spaces:
# "wine [vintage] producer [€] price" (order configurable). Lines with one
# cell and no price are headings: wine-type headings set the section, the
# rest are regions (ignored) or, with header_producer, the producer.
# ==========================================================================
PRICE_CELL = re.compile(r"^(?:€\.?\s*)?(\d{1,4}(?:\.\d{3})*(?:[.,]\d{1,2})?)\s*(?:€|euro)?[.,]?$", re.I)
VINT_CELL = re.compile(rf"^(?:{YEAR}|'?\d{{2}}|s\.?\s?a\.?|n\.?v\.?|sa|mv)$", re.I)


def _table(vid: str, lines, *, order: str = "wp", gap: int = 2, skip_sec=None, stop_rx=None, start_rx=None,
           header_producer: bool = False, skip_line=None, sec_rx=None, keep_magnum: bool = True,
           keep_half: bool = False, min_price: float = 5, two_digit_year: bool = False,
           neutral_rx=None, region_after=None, producer_rx=None) -> list[WineRow]:
    rows: list[WineRow] = []
    section, skipping, producer_h = "", False, None
    started = start_rx is None
    for line in lines:
        if not line.strip():
            continue
        if not started:
            started = bool(start_rx.search(line))
            if not started:
                continue
        if stop_rx and stop_rx.search(line):
            break
        cells = _cells(line, gap)
        if len(cells) == 1 and not PRICE_CELL.match(cells[0]) and not re.search(r"€\s*\d", cells[0]):
            h = cells[0]
            if neutral_rx and neutral_rx.search(h):
                section, skipping, producer_h = "", False, None
                continue
            if re.fullmatch(r"\d{1,3}|pag\.?\s*\d+", h, re.I):
                continue
            if (sec_rx.search(h) if sec_rx else _sec_kind(h)) and len(h) < 60:
                section, producer_h = h, None
                skipping = bool(skip_sec and skip_sec.search(h))
                continue
            if skip_sec and skip_sec.search(h) and len(h) < 60:
                skipping = True
                section = h
                continue
            if region_after and re.search(region_after[0], section or "") and len(h) < 40:
                section = region_after[1]
            if header_producer and len(h) < 60 and not re.search(r"[,.;:]\s*\w+.*[,.;:]", h) \
                    and (producer_rx is None or producer_rx.search(h)):
                producer_h = h
            continue
        if skipping or (skip_line and skip_line.search(line)):
            continue
        # price = last cell
        last = cells[-1]
        m = PRICE_CELL.match(last)
        if not m:
            m2 = re.search(r"€\.?\s*(\d{1,4}(?:[.,]\d{1,2})?)\s*$", last)
            if not m2:
                continue
            cells[-1] = last[:m2.start()].strip()
            if not cells[-1]:
                cells.pop()
            price = _price(m2.group(1))
        else:
            cells.pop()
            price = _price(m.group(1))
        if cells and cells[-1] in ("€", "€.", "euro"):
            cells.pop()
        cells = [re.sub(r"\s*€\.?$", "", c).strip() for c in cells if c.strip() not in ("€", "€.")]
        if not cells or price is None or price < min_price:
            continue
        vintage = None
        rest = []
        for c in cells:
            if VINT_CELL.match(c) and vintage is None:
                if re.fullmatch(YEAR, c):
                    vintage = int(c)
                elif two_digit_year and re.fullmatch(r"'?\d{2}", c):
                    vintage = _short_year(c.lstrip("'"))
                else:
                    vintage = 0
                continue
            rest.append(c)
        if not rest:
            continue
        if len(rest) == 1:
            wine, producer = rest[0], producer_h
        elif order == "wp":
            wine, producer = " ".join(rest[:-1]), rest[-1]
        else:
            wine, producer = " ".join(rest[1:]), rest[0]
        text = line.strip()
        if not keep_half and HALF_RX.search(text):
            continue
        fmt = 1500 if re.search(r"magnum|1[,.]5\s*l", text, re.I) else 750
        if re.search(r"\b500\s*ml|\b50\s*cl|0[,.]5\s*l\b", text, re.I):
            fmt = 500
            wine = re.sub(r"\s*\b(?:500\s*ml|50\s*cl|0[,.]5\s*l)\b\.?", " ", wine, flags=re.I)
        if re.search(r"\b1\s*litro\b|\b1\s*l\b", text, re.I):
            fmt = 1000
            wine = re.sub(r"\s*\b1\s*(?:litro|l)\b", " ", wine, flags=re.I)
        if fmt == 1500 and not keep_magnum:
            continue
        if re.search(r"jeroboam|\b3\s*l\b", text, re.I):
            continue
        wine = re.sub(r"(?i)\s*-?\s*magnum\b", " ", wine)
        if vintage == 0:
            vintage = None
        elif vintage is None:
            wine, vintage = _strip_trail_year(wine)
        rows.append(_row(vid, section, wine, producer, price, text, vintage=vintage, fmt=fmt))
    return _dedupe(rows)


# ==========================================================================
# Venue configs for the table reader
# ==========================================================================
def _layout_lines(raw: bytes) -> list[str]:
    return _pdftext(raw).splitlines()


def b08_castellaccio_pdf(vid: str, raw: bytes) -> list[WineRow]:
    """1002 Il Castellaccio: 'Wine vintage   Producer   € 20,00'; half bottles skipped."""
    return _table(vid, _layout_lines(raw), order="wp", skip_sec=re.compile(r"mezze|birra", re.I),
                  sec_rx=re.compile(r"^(?:Gli|I|Le)\s.*(?:Spumant|Champagne|Bianch|Rosat|Ross|Dessert)", re.I))


def b08_nidopicchio_pdf(vid: str, raw: bytes) -> list[WineRow]:
    """1003 Nido del Picchio: producer headings or a producer column; 'Sbicchierando' skipped."""
    return _table(vid, _layout_lines(raw), order="wp", header_producer=True,
                  skip_sec=re.compile(r"sbicchier|calic", re.I),
                  neutral_rx=re.compile(r"^(?:Spagna|Francia|Germania)$"),
                  sec_rx=re.compile(r"^(?:Spumanti|Vini |Champagne$|Bollicine$|Metodo Classico|Sbicchier)", re.I))


def b08_scandiano_pdf(vid: str, raw: bytes) -> list[WineRow]:
    """1014 Osteria in Scandiano: 'Wine 25   Producer € 23,00' (two-digit vintages in the name)."""
    rows = _table(vid, _layout_lines(raw), order="wp", gap=2,
                  skip_sec=re.compile(r"grandi formati|mezze|bicchiere", re.I),
                  stop_rx=re.compile(r"Vini al bicchiere del mese", re.I),
                  sec_rx=re.compile(r"^(?:Gli|I|Le)\s.*(?:Champagne|Bianch|Rosat|Ross|Bollicin|Formati|Mezze)|^Rosé$", re.I),
                  region_after=(r"^I Rosati$", "I Rossi"))
    out = []
    for r in rows:
        m = re.search(r"\s(\d{2})(?=\s*(?:\(|$))", r.wine)
        if m and r.vintage is None:
            r.vintage = _short_year(m.group(1))
            r.wine = _tidy(r.wine[:m.start()] + " " + r.wine[m.end():])
        out.append(r)
    return out


def b08_stelladoro_pdf(vid: str, raw: bytes) -> list[WineRow]:
    """1041 Stella d'Oro: 'Wine 'vintage   Producer   price'; half bottles skipped."""
    rows = _table(vid, _layout_lines(raw), order="wp", skip_sec=re.compile(r"mezze", re.I),
                  sec_rx=re.compile(r"^(?:Vini Dolci|\W*Bollicine|Franciacorta|Champagne|Cr[ée]mant|"
                                    r"I Frizzanti|I Prestigiosi|Le Riserve)", re.I),
                  neutral_rx=re.compile(r"^(?:I Bianchi|I Cru|I Rossi)", re.I))
    for r in rows:
        ys = re.findall(r"(?<![\d/])'\s?(\d{2}|\d{4})\b|\b((?:19|20)\d{2})\b", r.raw)
        ys = {int(a) if len(a) == 4 else _short_year(a) for a, b in ys for a in [a or b]}
        if len(ys) == 1:
            r.vintage = ys.pop()
        elif len(ys) > 1:
            r.vintage = None                        # several vintages on one line
        w = re.sub(r"\bRis\s?\.?\s?'?\s*(?:\d{2,4})?\b", " ", r.wine)
        w = re.sub(r"'\s?\d{2,4}\b|\b(?:19|20)\d{2}\b|\s/\s?\d{2,4}|/\s*'?\s*$|\s'\s", " ", w)
        w = re.sub(r"\s*\.\s*'|\s'(?=\s|$)|sboccatura\s*'?", " ", w)
        r.wine = _tidy(re.sub(r"[\"“”]", " ", w).replace(" /", " ").replace("''", " "))
    return rows


def b08_fornio_pdf(vid: str, raw: bytes) -> list[WineRow]:
    """1042 Osteria di Fornio: 'Wine   Producer   € 35.00' after the glass pages."""
    rows = _table(vid, _layout_lines(raw), order="wp", start_rx=re.compile(r"^SPUMANTI\s*$"),
                  skip_sec=re.compile(r"CALICE"),
                  sec_rx=re.compile(r"^(?:SPUMANTI|FRANCIACORTA|TRENTINO|CHAMPAGNE|VINI [A-Z]|FERMI|IL NOSTRO)"))
    for r in rows:
        if r.producer and _REGION_RX.fullmatch(r.producer):
            r.region, r.producer = r.producer, None
            r.flags.append("producer_missing")
    return rows


_REGION_RX = re.compile(r"(?:Emilia[- ]Romagna|Trentino(?: Alto Adige)?|Alto Adige|Abruzzo|Piemonte|Toscana|Veneto|"
                        r"Sicilia|Sardegna|Francia|Lombardia|Friuli(?: Venezia Giulia)?|Campania|Puglia|Marche|"
                        r"Umbria|Lazio|Molise|Liguria|Calabria|Basilicata|Valle d.A[go]?sta|Slovenia|Austria|"
                        r"Germania|Spagna|Trento|Borgogna|Bordeaux|Champagne)\.?", re.I)



def b08_sensi_pdf(vid: str, raw: bytes) -> list[WineRow]:
    """998 Locanda Sensi: UPPERCASE producer headings, 'Wine   vintage|s.a.   price'; glasses,
    beer, large and small formats skipped."""
    rows = _table(vid, _layout_lines(raw), order="wp", header_producer=True,
                  skip_sec=re.compile(r"CALICE|BIRRE|GRANDI FORMATI|PICCOLI FORMATI"),
                  start_rx=re.compile(r"^\s{30,}CHAMPAGNE\s*$"), neutral_rx=re.compile(r"ATHLETES"),
                  producer_rx=re.compile(r"^[A-Z0-9][A-Z0-9 '&.,\-ÀÈÉÌÒÙÜÖ’\"“”()]+$"),
                  sec_rx=re.compile(r"^(?:SPUMANTI|VINI [A-Z]|CHAMPAGNE$|GRANDI FORMATI|PICCOLI FORMATI|LES ATHLETES|"
                                    r"VINI AL CALICE)"))
    for r in rows:
        r.producer = _cap(r.producer)
    return rows



# ==========================================================================
# 999 Del Voltone: caps columns 'PRODUCER   WINE   vintage   price'; the
# producer is printed once, extra vintages of a wine sit on their own line.
# ==========================================================================
_VOLT_SEC = re.compile(r"^(?:BOLLICINE|BIANCHI|ROSSI(?: FRIZZANTI| FERMI)?|ROSE|DESSERT|CHAMPAGNE)$")


def b08_voltone_pdf(vid: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    lines = _layout_lines(raw)
    start = next((i for i, l in enumerate(lines) if l.strip() == "COLLI PIACENTINI" and i > 50), 0)
    section, producer, wine = "", None, None
    big = False
    for line in lines[start:]:
        if not line.strip():
            continue
        spans = [(m.start(), m.group()) for m in re.finditer(r"\S+(?: \S+)*", line)]
        texts = [t for _, t in spans]
        if len(texts) == 1:
            t = texts[0]
            if _VOLT_SEC.match(t):
                section = t
            elif t == "GRANDI FORMATI":
                big = True
            elif spans[0][0] == 0:                  # region heading: new producers follow
                producer = None
            continue
        m_price = re.fullmatch(r"\d{1,4}(?:[.,]\d{1,2})?", texts[-1])
        if not m_price or len(texts) < 2:
            continue
        vt = texts[-2]
        mv = re.fullmatch(rf"(?:.*\s)?({YEAR}|SA|S\.A\.|MV)", vt)
        if not mv:
            continue
        lead = vt[:mv.start(1)].strip()
        cells = [(c, t) for c, t in spans[:-2]] + ([(spans[-2][0], lead)] if lead else [])
        price = _price(texts[-1])
        vintage = int(mv.group(1)) if mv.group(1).isdigit() else None
        fmt_txt = " ".join(t for _, t in cells)
        fmt = 1500 if "MAGNUM" in fmt_txt else 3000 if "JEROBOAM" in fmt_txt else 750
        names = [(c, t) for c, t in cells if not re.fullmatch(r"(?:-\s*)?(?:MAGNUM|JEROBOAM)\s*\d?[,.]?\d*\s*L?|\d+\s*CL", t)]
        if names:
            if names[0][0] <= 4 and len(names) >= 2:
                producer = names[0][1]
                names = names[1:]
            elif names[0][0] <= 4:
                producer, names = names[0][1], []
            if names:
                wine = " ".join(t for _, t in names)
        if not wine or not producer:
            continue
        w = re.sub(r"\s*-?\s*(?:MAGNUM|JEROBOAM)\s*\d?[,.]?\d*\s*L?\b", " ", wine)
        if re.search(r"\d+\s*CL\b|0[,.]375", w) or price < 8:
            continue
        rows.append(_row(vid, section or ("GRANDI FORMATI" if big else ""), _cap(_tidy(w)), _cap(producer), price,
                         line.strip(), vintage=vintage, fmt=fmt))
    return _dedupe(rows)



# ==========================================================================
# 1000 Osteria La Fratta: 'LABEL, DENOMINATION, PRODUCER, 2023   € 20';
# the large-format pages (from 'I GRANDI FORMATI' to 'ROSATI') are skipped.
# ==========================================================================
def _mixcap(s: str) -> str:
    s = clean_space(s)
    return _cap(s.upper()) if (s == s.upper() or s == s.lower()) else s


def b08_fratta_pdf(vid: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, skipping = "", False
    for line in _layout_lines(raw)[30:]:
        t = line.strip()
        if not t:
            continue
        if "€" not in t:
            if re.fullmatch(r"I GRANDI FORMATI", t):
                skipping = True
            elif re.fullmatch(r"ROSATI", t):
                skipping, section = False, "Rosati"
            elif _sec_kind(t) and len(t) < 50 and len(line) - len(line.lstrip()) >= 15 \
                    and not re.match(r"(?i)uve|affin|vino|regione", t):
                section = t
            elif section == "Rosati" and re.fullmatch(r"[A-Z ’']{4,30}", t):
                section = "Rossi"                       # the red pages carry only region headings
            continue
        if skipping:
            continue
        m = re.search(r"€\s*([\d ]{1,6}(?:[.,]\d{1,2})?)\s*$", t)
        if not m:
            continue
        price = _price(m.group(1).replace(" ", ""))
        body = t[:m.start()]
        body = re.sub(r"(?<!\d)((?:19|20)\s?\d\s?\d)\s?(\d)(?!\d)", lambda mm: re.sub(r"\s", "", mm.group(0)), body)
        if re.search(r"\(\s*(?:3|1[,.]5|6)\s*L\s*\)|magnum|0[,.]375", body, re.I):
            continue
        fields = [f.strip() for f in body.split(",") if f.strip()]
        vintage = None
        if fields and re.fullmatch(YEAR, fields[-1].replace(" ", "")):
            vintage = int(fields.pop().replace(" ", ""))
        elif fields:
            mv = re.search(rf"\s({YEAR})\s*$", fields[-1])
            if mv:
                vintage = int(mv.group(1))
                fields[-1] = fields[-1][:mv.start()].strip()
        if len(fields) < 2 or price is None or price < 8:
            continue
        fields = [f for f in fields if not re.fullmatch(r"(?i)s\.?\s?a\.?", f)]
        producer = _mixcap(fields[-1])
        wine = " ".join(_mixcap(f) for f in fields[:-1])
        rows.append(_row(vid, section, wine, producer, price, t, vintage=vintage))
    return _dedupe(rows)



# ==========================================================================
# 989 La Scuderia (Dozza): 'Wine name        Producer' line, a description,
# then '€ 17,00'; the 0.375 offers are skipped.
# ==========================================================================
def b08_scuderia_pdf(vid: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, cur = "", None
    pending_euro = False

    def flush(price):
        nonlocal cur
        if cur and price:
            w, p, t = cur
            m = re.search(r"[‘’']\s?(\d{2})\b", w)
            vin = _short_year(m.group(1)) if m else None
            w = re.sub(r"[‘’']\s?\d{2}\b|[“”\"]", " ", w)
            rows.append(_row(vid, section, w, p, price, t, vintage=vin))
        cur = None

    for line in _layout_lines(raw):
        t = line.strip()
        if not t:
            continue
        if pending_euro:
            pending_euro = False
            m = re.match(r"(\d{1,4}[.,]\d{2})\b", t)
            if m:
                flush(_price(m.group(1)))
                continue
        if re.fullmatch(r"Vini [\w ]+|Frizzanti e Spumanti|[\w ]*Passiti[\w ]*", t) and len(t) < 45:
            section = t if t.startswith("Vini") else f"{section.split(' –')[0]} – {t}"
            cur = None
            continue
        if HALF_RX.search(t):
            continue
        cells = _cells(line, 3)
        if "€" not in t and len(cells) == 2 and len(cells[1]) < 35 and cells[1][0].isupper() \
                and not re.search(r"[.,;]$", cells[0]):
            cur = (cells[0], cells[1], t)
            continue
        m = re.search(r"€\s*(\d{1,4}[.,]\d{2})\s*$", t)
        if m:
            flush(_price(m.group(1)))
        elif t.endswith("€"):
            pending_euro = True
    return _dedupe(rows)



# ==========================================================================
# 990 Semplice (Imola): 'Producer, Wine, 2019.   118' with the category in
# a left column; the 'FORMATI SPECIALI' block (halves, magnums) is skipped.
# ==========================================================================
def b08_semplice_pdf(vid: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    head, label, skipping = "", "", True
    for line in _layout_lines(raw):
        t = line.strip()
        if not t:
            continue
        indent = len(line) - len(line.lstrip())
        if indent >= 25 and re.fullmatch(r"[A-ZÉÈ0-9 ,'’]+", t):
            if re.search(r"FORMATI|MAGNUM|JÉROBOAM|MEZZINE", t):
                skipping = True
            elif _sec_kind(t) or t in ("CHAMPAGNE", "ALTRE BOLLICINE"):
                head, label, skipping = t, "", False
            continue
        if skipping:
            continue
        m = re.match(r"^\s*([A-ZÉÈ][A-ZÉÈ ]{2,}?)\s{2,}(?=\S)", line)
        body = line
        if m and m.group(1).strip() == m.group(1).strip().upper() and not re.search(r",", m.group(1)):
            label = m.group(1).strip()
            body = line[m.end():]
        mp = re.search(r"\s(\d{2,4})\s*$", body)
        if not mp or "," not in body:
            continue
        price = float(mp.group(1))
        txt = re.sub(r"[^\w\s,.'’&\-“”\"/()°àèéìòùâêîôûäëïöüçÀÈÉÌÒÙ]", " ", body[:mp.start()]).strip()
        parts = [p.strip() for p in txt.rstrip(". ").split(",") if p.strip()]
        if len(parts) < 2:
            continue
        vintage = None
        last = parts[-1].rstrip(".")
        my = re.fullmatch(rf"({YEAR})\.?|s\.a\.?|s\.a", last, re.I)
        if my:
            vintage = int(my.group(1)) if my.group(1) else None
            parts = parts[:-1]
        else:
            mm = re.search(rf"\s({YEAR})\.?$", last)
            if mm:
                vintage = int(mm.group(1))
                parts[-1] = last[:mm.start()]
        if len(parts) < 2:
            continue
        producer, wine = parts[0], " ".join(parts[1:])
        sec = f"{head} {label}".strip()
        rows.append(_row(vid, sec, wine, producer, price, t, vintage=vintage))
    return _dedupe(rows)



# ==========================================================================
# 1016 Mavalà (Reggiolo): two columns per page, 'Name   price' then
# 'Producer · grapes · 12.5°'; categories open with 'VINI BIANCHI  85 etichette'.
# ==========================================================================
def b08_mavala_pdf(vid: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, skipping = "", False
    for half in _halves(raw):
        lines = [l.strip() for l in half.splitlines() if l.strip()]
        for i, t in enumerate(lines):
            mh = re.match(r"^(BOLLICINE|VINI BIANCHI|VINI ROSSI|ROSATI E DOLCI|D ?I ?S ?T ?I ?L ?L ?A ?T ?I)\b.*etichett", t)
            if mh:
                section = mh.group(1).title()
                skipping = section.startswith("D")
                continue
            if skipping:
                continue
            m = re.fullmatch(r"(.+?)\s{2,}(\d{1,4}(?:[.,]\d{1,2})?)", t)
            if not m or i + 1 >= len(lines) or "·" not in lines[i + 1]:
                continue
            name, price = m.group(1), _price(m.group(2))
            if re.search(r"(?i)mystery|cofanetto|\bgin\b|grappa|liquor|acquavite|rum\b", name):
                continue
            producer = _tidy(lines[i + 1].split("·")[0])
            grapes = _tidy(lines[i + 1].split("·")[1]) if lines[i + 1].count("·") >= 2 else None
            fmt = 1500 if re.search(r"(?i)magnum", name) else 750
            wine = re.sub(r"(?i)\s*-?\s*magnum\b", " ", name)
            wine = re.sub(r"^(?:Francia|Austria|Germania|Spagna|Chile|Cile|Argentina|Nuova Zelanda|Portogallo|"
                          r"California|Paesi Bassi)\s+-\s+", "", wine)
            if producer and wine.lower().startswith(producer.lower() + " - "):
                wine = wine[len(producer) + 3:]
            wine, vintage = _strip_trail_year(_tidy(wine))
            if vintage:
                wine = _tidy(re.sub(r"\s+-\s*$", "", wine))
            rows.append(_row(vid, section, wine.replace(" - ", " "), producer, price,
                             t + " | " + lines[i + 1], vintage=vintage, fmt=fmt, grapes=grapes))
    return _dedupe(rows)



# ==========================================================================
# 1015 Badessa (natural wines): 'NAME   m.c.   Producer   32' then grapes,
# 'Town, PROV' and notes; a 'magnum' note marks the large bottle (skipped).
# Letter-spaced names ('AM B R A') are taken from the raw text ('AMBRA').
# ==========================================================================
def _squash(s: str) -> str:
    return re.sub(r"[\W_]+", "", s).lower()


def b08_badessa_pdf(vid: str, raw: bytes) -> list[WineRow]:
    names = {}
    for l in _pdftext(raw, "-raw").splitlines():
        l = clean_space(l)
        if l and len(l) < 60:
            names.setdefault(_squash(l), l)
    rows: list[WineRow] = []
    section, cur, skipping = "", None, False

    def flush():
        nonlocal cur
        if cur and not cur.get("skip"):
            rows.append(_row(vid, section, cur["wine"], cur["producer"], cur["price"], cur["raw"], fmt=cur["fmt"]))
        cur = None

    for line in _layout_lines(raw):
        t = line.strip()
        if not t:
            continue
        indent = len(line) - len(line.lstrip())
        if indent >= 10 and len(_cells(t)) == 1 and t[:4] == t[:4].upper() \
                and len(t) < 70 and not re.search(r"\d", t) and _sec_kind(t):
            flush()
            section = t
            skipping = bool(re.search(r"CALICE", t))
            continue
        m = re.match(r"^(\S.*?)\s{2,}(?:(m\.\s?[cfm]\.?(?:\s*\+\s*m\.\s?[cfm]\.?)*|ancestrale)\s{2,})?(\S.*?)\s{2,}(\d{1,4})\s*$", line)
        if m and not skipping and indent < 5:
            flush()
            nm, prod = m.group(1), m.group(3)
            mm = re.search(r"\s((?:m\.\s?[cfm]\.?\s*[-+]?\s*)+)(?=[A-Z])", prod)
            if mm:
                nm, prod = nm + " " + prod[:mm.start()], prod[mm.end():]
            prod = re.sub(r"^(?:m\.\s?[cfm]\.?\s*(?:[-+]\s*)?)+", "", prod.strip())
            nm = re.sub(r"\s*(?:m\.\s?[cfm]\.?\s*[-+]?\s*)+$", "", nm)
            nm = names.get(_squash(nm), nm)
            nm = re.sub(r"\s*'\s*", "'", nm)
            cur = {"wine": _mixcap(nm), "producer": _tidy(prod), "price": float(m.group(4)), "raw": t,
                   "fmt": 750}
            continue
        if cur:
            if re.search(r"(?i)magnum|1[,.]5\s*l", t):
                cur["skip"] = True
            elif re.search(r"(?i)0[,.]375|37[,.]5\s*cl", t):
                cur["skip"] = True
            elif re.search(r"(?i)0[,.]5\s*litri|50\s*cl", t):
                cur["fmt"] = 500
    flush()
    return _dedupe(rows)



# ==========================================================================
# Producer printed at the end of the name ('... Albana Secco Tre Monti 2022'):
# a tail repeated on several lines of the same list is taken as the producer,
# else a producer known from other lists (producers.py).
# ==========================================================================
_WINE_WORDS = set("""doc docg dop igt igp bio biologico superiore riserva classico secco sangiovese albana passito
romagna di del della dei d o c g brut frizzante spumante pignoletto trebbiano merlot cabernet sauvignon chardonnay
rosso bianco rosato metodo pas dose dosè extra dry nature pinot nero noir blanc blancs noirs de cuvee cuvée
lambrusco malvasia gutturnio barbera bonarda ortrugo predappio modigliana brisighella marzeno oriolo imola colli
bolognesi piacentini mezzina magnum anfora macerato e grasparossa sorbara salamino reggiano emilia d.o.c. d.o.c.g.
""".split()) | {"sangiove", "forli", "forlì", "terrano", "collina", "stramature", "uve", "vino"}


def _tail_split(names: list[str]) -> list[tuple[str, str | None]]:
    from collections import Counter
    toks = [_no_year(n).split() for n in names]
    cnt: Counter = Counter()
    for t in toks:
        for k in range(1, min(4, len(t) - 1) + 1):
            cnt[" ".join(t[-k:]).lower()] += 1
    out = []
    for n, t in zip(names, toks):
        prod = None
        for k in range(min(4, len(t) - 1), 0, -1):
            tail = t[-k:]
            if cnt[" ".join(tail).lower()] >= 2 and tail[0].lower().strip(".,") not in _WINE_WORDS \
                    and tail[0][:1].isupper() and tail[0].lower() not in ("il", "la", "le", "lo", "i", "gli") \
                    and not any(w.lower().strip(".,") in ("doc", "docg", "igt", "igp", "dop", "aoc", "di", "del")
                                for w in tail):
                prod = " ".join(tail)
                break
        if prod:
            wine = " ".join(t[:-len(prod.split())])
        else:
            wine, prod = " ".join(t), _guess_producer(n)
            if prod and wine.lower().endswith(prod.lower()):
                wine = wine[:-len(prod)]
        out.append((_tidy(wine), prod))
    return out


# ==========================================================================
# 991 Hostaria 900 (Imola): TablePress tables 'Name Producer 2022 | | 18'
# (whites, reds, sparkling); half bottles ('Mezzina') and repeats skipped.
# ==========================================================================
def b08_hostaria900(vid: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    items = []
    for tab in soup.select("table.tablepress"):
        n = sum(1 for _ in tab.find_all("tr"))
        first = " ".join(td.get_text(" ", strip=True) for td in tab.find_all("td")[:30]).lower()
        sec = "Bollicine" if n < 20 and ("brut" in first or "metodo" in first) else \
            "Rossi" if "sangiovese" in first[:300] or "cabernet" in first[:200] else "Bianchi"
        for tr in tab.find_all("tr"):
            tds = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
            if len(tds) < 2:
                continue
            price = _price(tds[-1])
            name = clean_space(" ".join(tds[:-1]))
            if not name or price is None or re.search(r"(?i)mezzina|0[,.]375", name):
                continue
            items.append((sec, name, price))
    splits = _tail_split([n for _, n, _ in items])
    rows = []
    for (sec, name, price), (wine, prod) in zip(items, splits):
        s2 = "Passiti" if re.search(r"(?i)passito", name) else sec
        rows.append(_row(vid, s2, wine, prod, price, name, vintage=find_vintage(name)))
    seen, out = set(), []
    for r in rows:                                          # the list repeats some wines
        k = (r.wine.lower(), (r.producer or "").lower(), r.vintage)
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out



# ==========================================================================
# HTML text helpers
# ==========================================================================
def _html_lines(raw: bytes, root_sel: str | None = None) -> list[str]:
    soup = _soup(raw)
    for t in soup(["script", "style", "noscript"]):
        t.decompose()
    root = soup.select_one(root_sel) if root_sel else None
    root = root or soup
    return [clean_space(l) for l in root.get_text("\n").splitlines() if clean_space(l)]


def b08_bellaria(vid: str, raw: bytes) -> list[WineRow]:
    """1001 Trattoria Bellaria: 'Wine – Producer – € 15,00 (calice € 4,00)' under type headings;
    the glass price of the passiti is dropped."""
    rows, section = [], ""
    for t in _html_lines(raw):
        m = re.fullmatch(r"(.+?)\s+[–-]\s+(.+?)\s+[–-]\s+€?\s*(\d{1,4},\d{2})\s*€?(?:\s*\(.*\))?", t)
        if not m:
            if len(t) < 40 and _sec_kind(t):
                section = t
            continue
        rows.append(_row(vid, section, m.group(1), m.group(2), _price(m.group(3)), t))
    return _dedupe(rows)



def b08_cattivelli(vid: str, raw: bytes) -> list[WineRow]:
    """1004 Antica Trattoria Cattivelli: nested menu categories (ms-menu-items); titles
    'Wine, ..., Producer' / 'Wine - Producer' or the producer in the description. Beer, house wine
    and the half-bottle category are skipped."""
    soup = _soup(raw)
    names = {c.get("data-category"): c.select_one(".ms-menu-category-title").get_text(" ", strip=True)
             for c in soup.select(".ms-menu-category[data-category]") if c.select_one(".ms-menu-category-title")}
    rows = []
    for a in soup.select("a.ms-menu-item"):
        path = [names.get(p.get("data-category"), "") for p in a.find_parents("div", class_="ms-menu-items")][::-1]
        if any(re.search(r"(?i)birr|casa|mezze", x) for x in path):
            continue
        ti = a.select_one(".ms-menu-item-title")
        pr = a.select_one(".ms-menu-item-price")
        if not ti or not pr:
            continue
        title = ti.get_text(" ", strip=False).replace("\xa0", " ").strip()
        desc = a.select_one(".ms-menu-item-description")
        desc = clean_space(desc.get_text(" ", strip=True)) if desc else ""
        price = _price(pr.get_text(strip=True))
        producer = None
        if "\t" in title:
            title, producer = title.rsplit("\t", 1)
        elif re.search(r"\s[-–]\s", title):
            title, producer = re.split(r"\s[-–]\s(?=[^-–]*$)", title, maxsplit=1)
        elif desc and len(desc) < 45 and not re.search(r"\d|%|mesi|uve|vitigno|\bcon\b", desc, re.I):
            producer = desc
        elif "," in title:
            title, producer = title.rsplit(",", 1)
        title = clean_space(title)
        if producer:
            producer = clean_space(producer)
            while True:
                m = re.match(r"(?i)((?:extra\s+)?brut(?:\s+nature)?|magnum|pas\s?dos[eèé]|dosaggio zero|"
                             r"met\.\s*\S+|metodo classico|extra dry|nature)\s+", producer)
                if not m:
                    break
                title += ", " + m.group(1)
                producer = producer[m.end():]
        fmt = 1500 if re.search(r"(?i)magnum", title) else 500 if re.search(r"0[,.]5\s*lt?", title, re.I) else 750
        wine = re.sub(r"(?i),?\s*magnum|\s*0[,.]5\s*lt?\b", "", title)
        sec = " ".join(x for x in path if x and x != "LISTA VINI")
        rows.append(_row(vid, sec, wine.strip(" ,"), producer, price, f"{title} | {desc} | {price}",
                         vintage=find_vintage(wine), fmt=fmt))
    return _dedupe(rows)



def b08_biscione(vid: str, raw: bytes) -> list[WineRow]:
    """1005 Biscione: 'Name' / '[2019] – Producer [– Magnum 1,5 Lt.]' / description / '20,00';
    alcohol-free, house wine, by-the-glass and sold-out ('ESAURITO') entries skipped."""
    lines = _html_lines(raw)
    try:
        a = lines.index("Vino della casa")
        b = lines.index("Le Orfanelle", a)
    except ValueError:
        return []
    heads = set(lines[a:b + 1]) | {"Vini alcohol-free"}
    body = lines[b + 1:]
    rows, section, cur = [], "", None

    def flush():
        nonlocal cur
        if cur and cur.get("price") and not cur.get("out"):
            rows.append(_row(vid, cur["sec"], cur["wine"], cur["producer"], cur["price"], cur["raw"],
                             vintage=cur["vintage"], fmt=cur["fmt"]))
        cur = None

    sub = ""
    top = ""
    for i, t in enumerate(body):
        if t.startswith("Le annate indicate") and i > 5:
            break
        if t in heads:
            flush()
            if re.match(r"(?i)(?:spumanti|vini|vino|grandi|le orfanelle)", t):
                top, sub = t, ""
            else:
                sub = t
            section = f"{top} {sub}".strip()
            continue
        m = re.match(r"^(?:(\d{4})\s+)?(?:(\d[\d,.]*\s*(?:ml|lt?|cl)\.?)\s+)?[–-]\s+(.+)$", t, re.I)
        if m and i > 0:
            flush()
            prod = m.group(3)
            fmt_txt = (m.group(2) or "") + " " + prod
            prod = re.split(r"\s+[–-]\s+", prod)[0]
            fmt = 1500 if re.search(r"(?i)magnum|1[,.]5\s*lt", fmt_txt) else 3000 if re.search(r"(?i)\b3\s*lt", fmt_txt) \
                else 375 if re.search(r"0[,.]375|37[,.]5", fmt_txt) else 500 if re.search(r"500\s*ml|0[,.]50?\s*lt", fmt_txt, re.I) \
                else 750
            cur = {"wine": _tidy(re.sub(r"[“”\"]", " ", body[i - 1])), "producer": prod, "vintage": int(m.group(1)) if m.group(1) else None,
                   "fmt": fmt, "sec": section, "raw": f"{body[i - 1]} | {t}", "price": None,
                   "out": bool(re.search(r"(?i)alcohol|bicchiere|casa", section) or re.search(r"(?i)biscione", prod))
                   or fmt == 375}
            continue
        if cur and re.fullmatch(r"\d{1,4},\d{2}", t):
            if cur["price"] is None:
                cur["price"] = _price(t)
            else:
                cur["out"] = True               # two prices = the by-the-glass block
            continue
        if cur and t == "ESAURITO":
            cur["out"] = True
        if cur and re.search(r"(?i)37[,.]5\s*cl", t):
            cur["out"] = True
    flush()
    return _dedupe(rows)



# ==========================================================================
# Shops whose titles carry the producer: a producer known from other lists,
# else a head or tail repeated on several titles of the same shop.
# ==========================================================================
def _strip_name(name: str, prod: str) -> str:
    m = re.search(r"(?i)(?<!\w)" + r"\W+".join(map(re.escape, prod.split())) + r"(?!\w)", name)
    return _tidy(name[:m.start()] + " " + name[m.end():]) if m else name


def _split_producers(names: list[str]) -> list[tuple[str, str | None]]:
    from collections import Counter
    toks = [_no_year(n).split() for n in names]
    head: Counter = Counter()
    for t in toks:
        for k in range(1, min(3, len(t) - 1) + 1):
            head[" ".join(t[:k]).lower()] += 1
    tails = _tail_split(names)
    out = []
    for n, t, (tw, tp) in zip(names, toks, tails):
        g = _guess_producer(n)
        if g:
            out.append((_strip_name(n, g), g))
            continue
        hp = None
        for k in range(min(3, len(t) - 1), 0, -1):
            h = t[:k]
            if head[" ".join(h).lower()] >= 2 and h[0].lower().strip(".,“”\"") not in _WINE_WORDS \
                    and h[0][:1].isupper() and not GENERIC_HEAD.search(" ".join(h)) \
                    and not any(w.lower() in ("doc", "docg", "igt", "igp", "dop") for w in h):
                hp = " ".join(h)
                break
        if tp and not GENERIC_HEAD.search(tp):
            out.append((_strip_name(n, tp), tp))
        elif hp:
            out.append((_strip_name(n, hp), hp))
        else:
            out.append((n, None))
    return out


GENERIC_HEAD = re.compile(r"(?i)^(?:champagne|franciacorta|prosecco|barolo|barbaresco|brunello|chianti|amarone|"
                          r"valpolicella|lambrusco|alto adige|trento|trentodoc|metodo|vino|igt|doc|docg|toscana|"
                          r"bolgheri|langhe|etna|sicilia|rosso|bianco|alta langa|valdobbiadene|colli|cuv[ée]e|brut|"
                          r"extra|blanc|rosé|rose|pinot|gutturnio|ortrugo|malvasia|sangiovese|nebbiolo|barbera|"
                          r"montepulciano|primitivo|verdicchio|greco|fiano|falanghina|chardonnay|sauvignon|"
                          r"vermentino|merlot|cabernet|bourgogne|chablis|cremant|crémant|magnum|75 cl|cl\b)")


def _shop_fmt(name: str) -> int:
    if re.search(r"(?i)magnum|1[,.]5\s*lt?\b|150\s*cl", name):
        return 1500
    if re.search(r"(?i)0[,.]375|37[,.]5\s*cl|375\s*ml", name):
        return 375
    if re.search(r"(?i)\b3\s*lt?\b|jeroboam", name):
        return 3000
    if re.search(r"(?i)0[,.]5\s*lt?\b|50\s*cl|500\s*ml", name):
        return 500
    return 750


def _clean_shop_name(name: str) -> str:
    name = re.sub(r"(?i)\s*\b(?:magnum|astucciat[ao]|in cassetta|cassetta|75\s*cl|cl\s?75|1[,.]5\s*lt?|0[,.]75\s*lt?|"
                  r"0[,.]375\s*lt?|37[,.]5\s*cl|150\s*cl|3\s*lt)\b\.?", " ", name)
    return _tidy(name)


def _woo_blob_rows(vid: str, raw: bytes, keep_cat, skip_name=None, skip_fmt=()) -> list[WineRow]:
    prods = json.loads(raw)["products"]
    items = []
    for p in prods:
        cats = p.get("categories") or []
        name = clean_space(p["name"])
        if not keep_cat(cats) or (skip_name and skip_name.search(name)):
            continue
        fmt = _shop_fmt(name)
        if fmt in skip_fmt:
            continue
        price = int(p["price"]) / 10 ** int(p.get("minor") or 2) if p.get("price") else None
        items.append((cats, name, fmt, price))
    split = _split_producers([_clean_shop_name(n) for _, n, _, _ in items])
    rows = []
    for (cats, name, fmt, price), (wine, prod) in zip(items, split):
        sec = " / ".join(c for c in cats if not re.fullmatch(r"(?i)vin[oi]", c)) or "Vini"
        rows.append(_row(vid, sec, wine, prod, price, f"{name} | {', '.join(cats)} | {price}", fmt=fmt))
    return _dedupe(rows)


def b08_lafonte(vid: str, raw: bytes) -> list[WineRow]:
    """1076 La Fonte (Carpi/Correggio): WooCommerce Store API (woo_store fetcher); wine categories
    only (no bulk wine, spirits, beer, drinks or food); producer from the title."""
    return _woo_blob_rows(
        vid, raw,
        keep_cat=lambda cats: any(re.search(r"(?i)^vin|spumant|champagne|franciacorta|lambrusco|prosecco|metodo", c)
                                  for c in cats) and not any(re.search(r"(?i)sfus|liquor|birr|bibit|acqua", c) for c in cats),
        skip_name=re.compile(r"(?i)sfuso|bag in box|\bbib\b|confezione|cofanetto|damigiana"))


def b08_barolino(vid: str, raw: bytes) -> list[WineRow]:
    """1078 Il Barolino (Carpi): take-away shop (WooCommerce Store API); magnums and gift packs skipped."""
    return _woo_blob_rows(
        vid, raw, keep_cat=lambda cats: any(re.search(r"(?i)^vin|bollicin|champagne|rossi|bianchi|rosati", c) for c in cats),
        skip_name=re.compile(r"(?i)confezion|cofanett|astucc|box|regalo|cassetta"), skip_fmt=(1500, 3000))


def b08_busseto(vid: str, raw: bytes) -> list[WineRow]:
    """1057 Enoteca Busseto: Shopify (vendor = the shop); producer from the title; beer, gin,
    spirits and food skipped by the shared Shopify filters."""
    from .shops import _shopify_products, _is_not_wine, _looks_like_wine, _section_from_words
    prods = []
    for p in _shopify_products(raw):
        title = clean_space(p["title"])
        ptype, tags = p.get("type") or "", p.get("tags") or []
        if isinstance(tags, str):
            tags = [t.strip() for t in tags.split(",")]
        if _is_not_wine(title, ptype) or re.search(r"(?i)\bgin\b|birr|grapp|whisk|rum\b|liquor|amaro|vermouth|"
                                                   r"distillat|olio|aceto|confezion|cofanett", f"{title} {ptype}"):
            continue
        if not _looks_like_wine(ptype, " ".join(tags), title, (p.get("body") or "")[:200]):
            continue
        v = (p.get("variants") or [{}])[0]
        price = parse_price(v.get("price") or "") or None
        prods.append((title, ptype, tags, price))
    split = _split_producers([_clean_shop_name(re.sub(r"\(\s*75\s*cl\s*\)", "", t)) for t, _, _, _ in prods])
    rows = []
    for (title, ptype, tags, price), (wine, prod) in zip(prods, split):
        sec = _section_from_words(ptype)
        if sec == "Vini":
            sec = _section_from_words(title, " ".join(tags))
        rows.append(_row(vid, sec, wine, prod, price, f"{title} | {ptype} | {price}", fmt=_shop_fmt(title)))
    return _dedupe(rows)



def b08_bottegapesce(vid: str, raw: bytes) -> list[WineRow]:
    """1018 La Bottega del Pesce: 'PRODUCER WINE' (caps) / '€ 85,00' / grapes, under
    'Champagne' + '23 etichette' headings; the producer is split off the name."""
    lines = _html_lines(raw)
    items, section = [], ""
    for i, t in enumerate(lines):
        if i + 1 < len(lines) and re.fullmatch(r"\d+ etichette", lines[i + 1]):
            section = t
            continue
        m = re.fullmatch(r"€\s*(\d{1,4}(?:[.,]\d{2})?)", t)
        if m and i > 0 and section and not re.search(r"€|etichette", lines[i - 1]):
            items.append((section, lines[i - 1], _price(m.group(1))))
    split = _split_producers([_cap(n) for _, n, _ in items])
    rows = []
    for (sec, name, price), (wine, prod) in zip(items, split):
        rows.append(_row(vid, sec, wine, prod, price, f"{name} | {price}", vintage=find_vintage(name),
                         fmt=_shop_fmt(name)))
    return _dedupe(rows)



def b08_riservadelre(vid: str, raw: bytes) -> list[WineRow]:
    """1020 Riserva del Re: menu page; per wine 'Name' / '€' / '15,00' / 'Producer' under
    'IL LAMBRUSCO', 'VINI ROSSI', 'BIANCHI FRIZZANTI', 'BIANCHI FERMI'; glasses, half bottles and
    rows without a producer skipped."""
    lines = [l for l in _html_lines(raw) if l != "€"]
    try:
        start = lines.index("IL LAMBRUSCO")
    except ValueError:
        return []
    rows, section = [], "Lambrusco"
    i = start + 1
    while i < len(lines) - 2:
        t = lines[i]
        if re.fullmatch(r"(?:VINI ROSSI|BIANCHI FRIZZANTI|BIANCHI FERMI|ROSATI|BOLLICINE|SPUMANTI|VINI DOLCI)", t):
            section = t
            i += 1
            continue
        if re.search(r"(?i)calic|mezze|No Result Found|^DOLCI$|^DESSERT", t):
            break
        m = re.fullmatch(r"€?\s*(\d{1,4}(?:[.,]\d{2})?)", lines[i + 1])
        if m and not re.fullmatch(r"€?\s*\d", t):
            prod = lines[i + 2]
            if re.fullmatch(r"€?\s*\d{1,4}(?:[.,]\d{2})?", prod) or len(prod) > 45 or re.search(r"\|", prod) \
                    or prod == prod.upper() and len(prod) > 6:
                i += 2
                continue
            if prod.startswith("Rigorosamente") and i + 3 < len(lines):
                prod = lines[i + 3]
                i += 1
            rows.append(_row(vid, section, t, _cap(prod), _price(m.group(1)), f"{t} | {lines[i + 1]} | {prod}"))
            i += 3
            continue
        i += 1
    return _dedupe(rows)



def b08_favo(vid: str, raw: bytes) -> list[WineRow]:
    """1021 Il Favo: wine list in the menu page, no prices: 'Name 11,5% Vol.' + 'Producer (R.E.)'
    (one or two lines) under 'ROSSI' / 'FRIZZANTI' headings."""
    lines = _html_lines(raw)
    try:
        start = next(i for i, l in enumerate(lines) if l == "ROSSI")
    except StopIteration:
        return []
    rows, sec, sub, pend = [], "", "", None
    for t in lines[start:]:
        if t in ("Facebook", "Contatti"):
            break
        if re.fullmatch(r"ROSSI|ROSATI|BIANCHI|VINI", t):
            sec = t
            continue
        if re.fullmatch(r"FRIZZANTI|FERMI|DA DESSERT", t):
            sub = t
            continue
        m = re.search(r"\s\d{1,2}(?:[,.]\d)?\s*%\s*Vol\.?\s*(.*)$", t)
        if m:
            name = t[:m.start()]
            if m.group(1):
                rows.append((f"{sec} {sub}", name, m.group(1), t))
                pend = None
            else:
                pend = (f"{sec} {sub}", name, t)
            continue
        if pend and re.search(r"\([A-Z.]{2,5}\)\s*$", t):
            rows.append((pend[0], pend[1], t, pend[2] + " | " + t))
            pend = None
    out = []
    for sec, name, prod, raw_t in rows:
        prod = re.sub(r"\s*\([A-Z.]{2,5}\)\s*$", "", prod)
        out.append(_row(vid, sec.strip(), re.sub(r"[“”\"]", " ", name), prod, None, raw_t))
    return _dedupe(out)



def b08_cavazzone_pdf(vid: str, raw: bytes) -> list[WineRow]:
    """1019 Il Cavazzone: no prices; per wine '(metodo classico). “Label” Denomination' then
    'Producer, Town. Uve: ...'. The glass / half-bottle page, beer, spirits and magnums skipped."""
    rows, section, on = [], "", False
    lines = [l.strip() for l in _layout_lines(raw) if l.strip()]
    for i, t in enumerate(lines):
        mh = re.match(r"^(VINI [A-Z’' ]+?|I LAMBRUSCHI|MAGNUM[\w ’']*|BIRR\w*|DISTILLAT\w*|AMARI|GRAPP\w*)\s*(?:/|$)", t)
        if mh:
            section = mh.group(1).strip()
            on = section.startswith(("VINI", "I LAMB"))
            continue
        if t.startswith("MAGNUM"):
            on = False
        if not on or i + 1 >= len(lines) or "Uve:" not in lines[i + 1] or "“" not in t:
            continue
        name = re.sub(r"^\([^)]*\)\.?\s*", "", t)
        name = re.sub(r"[“”\"]", " ", name)
        prod = lines[i + 1].split(",")[0]
        rows.append(_row(vid, section, name, prod, None, f"{t} | {lines[i + 1]}"))
    return _dedupe(rows)



def b08_sanfaustino(vid: str, raw: bytes) -> list[WineRow]:
    """1043 Podere San Faustino: wines in the home page, 'Wine, az. Producer, Region € 24,00 – calice €7';
    'NON DISP', magnums and rows without a producer ('az.') skipped."""
    lines = _html_lines(raw)
    try:
        start = lines.index("Bollicine")
    except ValueError:
        return []
    rows, section = [], "Bollicine"
    for t in lines[start:]:
        if re.fullmatch(r"(?i)(?:I vini [\w ]+|Bollicine|Vini dolci.*|Passiti.*)", t) and len(t) < 40:
            section = t
            continue
        m = re.search(r"€\s*(\d{1,4}(?:,\d{2})?)", t)
        if not m or re.search(r"(?i)non disp|magnum|1[,.]5\s*l", t):
            continue
        head = t[:m.start()]
        mp = re.search(r"(?:^|[,\s])[Aa]z[.,]?\s+(.+?)(?:,|$)", head)
        if not mp:
            continue
        producer = mp.group(1)
        wine = head[:mp.start()]
        rows.append(_row(vid, section, re.sub(r"[‘’“”']", " ", wine).replace(" ,", ","), producer,
                         _price(m.group(1)), t))
    return _dedupe(rows)



def b08_servi(vid: str, raw: bytes) -> list[WineRow]:
    """1049 Osteria dei Servi Fuori le Mura (playfun QR list): 'Denomination “Label” Producer 2022/23 € 27,00'
    under UPPERCASE headings; 'al calice' blocks, house wines and rows without a producer skipped."""
    lines = _html_lines(raw)
    items, section, glass = [], "", False
    for t in lines:
        if re.fullmatch(r"BIRR\w*.*|DISTILLAT\w*.*|AMARI.*|GRAPP\w*.*", t):
            break
        if t == t.upper() and re.search(r"[A-Z]{4}", t) and "€" not in t:
            section, glass = t, False
            continue
        if t == "al calice":
            glass = True
            continue
        if t == "in bottiglia":
            glass = False
            continue
        m = re.search(r"€\s*(\d{1,4}(?:,\d{2})?)\s*$", t)
        if glass or not m or re.search(r"(?i)osteria dei servi|della casa", t):
            continue
        head = t[:m.start()].strip()
        vint = None
        mv = re.search(rf"\s({YEAR})(?:/\d{{2,4}})?\s*$|\ss/a\s*$", head)
        if mv:
            vint = int(mv.group(1)) if mv.group(1) else None
            head = head[:mv.start()].strip()
        head = re.sub(r"\s+Bio$|\s*\([^)]*\)\s*$", "", head)
        if "”" in head:
            wine, prod = head.rsplit("”", 1)
            prod = re.sub(r"\s*\([^)]*\)|\bBio\b", " ", prod).strip()
            items.append((section, _tidy(wine.replace("“", " ")), _tidy(prod) or None, vint, _price(m.group(1)), t))
        else:
            items.append((section, head, "?", vint, _price(m.group(1)), t))
    todo = [it[1] for it in items if it[2] == "?"]
    split = iter(_split_producers(todo))
    rows = []
    for sec, wine, prod, vint, price, t in items:
        if prod == "?":
            wine, prod = next(split)
        if prod:
            m2 = re.match(r"(?i)((?:brut|extra brut|pas dos[eé]|saten|ros[eè]|cantina|di|colli di)\s+)+", prod)
            if m2:
                wine, prod = f"{wine} {m2.group(0).strip()}", prod[m2.end():]
            wine = re.sub(r"(?i)\s+cantina$", "", wine)
        if not prod or prod.lower() in _WINE_WORDS or len(prod) < 3:
            continue
        rows.append(_row(vid, sec, wine, prod, price, t, vintage=vint))
    return _dedupe(rows)



_NPP_PRICE = re.compile(r"€\s*(\d{1,4}(?:[.,]\d{2})?)(?:\s*/\s*(\d{1,4}(?:[.,]\d{2})?))?\s*(?:\(.*\))?$")
_NPP_NOISE = re.compile(r"(?i)^(?:Regione:.*|Certificazione Bio|Agricoltura \w+|BIO|Vegan.*)$")


def _name_price_producer(vid: str, lines: list[str], *, stop_rx: str, heading_rx: str | None = None
                         ) -> list[WineRow]:
    """'Name' / '€ 30.00' / 'Producer (PROV)' blocks; an UPPERCASE line (or heading_rx) before a name
    is the section. '€30/65.00 ... anche magnum' gives the 750 price; magnum-only names are 1500."""
    rows, section, small = [], "", False
    for i, t in enumerate(lines):
        if re.search(stop_rx, t):
            break
        if re.search(r"(?i)piccoli formati|mezze bottiglie|al calice|al bicchiere", t):
            small = True
            continue
        m = _NPP_PRICE.fullmatch(t) if t.startswith("€") else None
        if small and not m and t == t.upper() and re.search(r"[A-Z]{3}", t):
            small = False
        if small:
            continue
        if not m or i == 0:
            if (heading_rx and re.fullmatch(heading_rx, t)) or (t == t.upper() and re.search(r"[A-Z]{3}", t)
                    and i + 1 < len(lines) and not lines[i + 1].startswith("€")):
                section = t
            continue
        name = lines[i - 1]
        if name.startswith("€") or _NPP_NOISE.match(name):
            continue
        prod = lines[i + 1] if i + 1 < len(lines) else ""
        if prod.startswith("€") or _NPP_NOISE.match(prod) or (i + 2 < len(lines) and lines[i + 2].startswith("€")) \
                or len(prod) > 50 or (prod == prod.upper() and not re.search(r"\([A-Z]{2}\)$", prod)):
            prod = ""
        prod = re.sub(r"\s*\([^)]*\)\s*$", "", prod)
        prod = re.sub(r"(?i)^(?:az\.?\s*agr\.?|azienda agricola|az\.\s*vitivinicola|società agricola|"
                      r"soc\.\s*agr\.?|maison|cantina)\s+", "", prod).strip() or None
        fmt, price = 750, _price(m.group(1))
        if re.search(r"(?i)\bmagnum\b", name) and not m.group(2):
            if "anche" in name.lower():
                pass
            else:
                fmt = 1500
        if re.search(r"(?i)\b(?:0[.,]375|37[.,]5\s*cl|mezza|1/2 bott)", name):
            continue
        mf = re.search(r"(?i)\(?0[.,]50\s*l\)?|\b50\s*cl\b", name)
        if mf:
            fmt, name = 500, name.replace(mf.group(0), " ")
        wine = re.sub(r"(?i)\s*\banche magnum\b|\s+magnum\b|\s*\(0[.,]75\s*l\)", "", name)
        wine = re.sub(r"[\"“”]", " ", wine)
        wine = re.sub(r"\s+BIO\s*$", "", wine)
        rows.append(_row(vid, section, wine, prod, price, f"{name} | {t} | {prod or ''}", fmt=fmt))
    return _dedupe(rows)


def b08_masticabrodo(vid: str, raw: bytes) -> list[WineRow]:
    """1051 Masticabrodo: html list 'Name' / '€ 30.00' / 'Producer (BS)' / 'Regione: ...'."""
    return [r for r in _name_price_producer(vid, _html_lines(raw), stop_rx=r"^(?:BIRRE|DISTILLATI|AMARI|GRAPPE)\b")
            if r.format_ml >= 750]  # Paolo: exclude the small formats


def b08_berso(vid: str, raw: bytes) -> list[WineRow]:
    """1053 Il Bersò: 'NAME 2022' / '€25.00' / 'Az. Producer (PV)' under 'Bollicine italiane' etc."""
    return _name_price_producer(vid, _html_lines(raw), stop_rx=r"(?i)^(?:birre|le birre|distillati|amari)\b",
                                heading_rx=r"(?:Bollicine|Vini|Champagne|Rosati|Dolci|Passiti)[\w ']*")



def b08_smorfia(vid: str, raw: bytes) -> list[WineRow]:
    """1075 La Smorfia: '“Label” Wine – Producer (Region)' / '€ 27,00' / grapes, under the section
    names listed in the page index; beer and cider skipped."""
    lines = _html_lines(raw)
    try:
        i0 = lines.index("Scegli la sezione")
    except ValueError:
        return []
    secs = []
    for t in lines[i0 + 1:]:
        if t.startswith("Prezzi") or t.startswith("Torna"):
            break
        secs.append(t)
    rows, section = [], ""
    for i, t in enumerate(lines[i0 + len(secs):], start=i0 + len(secs)):
        if t in secs:
            section = t
            continue
        if re.match(r"(?i)birre|sidro", section):
            continue
        m = re.fullmatch(r"€\s*(\d{1,4}(?:,\d{2})?)", t)
        if not m or not section:
            continue
        name = lines[i - 1]
        parts = re.split(r"\s*[–—]\s*", name, maxsplit=1)
        if len(parts) < 2:
            continue
        wine, prod = parts
        region = None
        mr = re.search(r"\s*\(([^)]*)\)\s*$", prod)
        if mr:
            region, prod = mr.group(1), prod[:mr.start()]
        fmt = 750
        if re.search(r"(?i)\bmagnum\b", wine) and "baby" not in wine.lower():
            fmt = 1500
        grapes = lines[i + 1] if i + 1 < len(lines) and "%" in lines[i + 1] else None
        rows.append(_row(vid, section, _tidy(re.sub(r"[“”\"]", " ", wine)), prod.strip(), _price(m.group(1)),
                         f"{name} | {t}", fmt=fmt, region=region))
    return _dedupe(rows)



def b08_lumira_pdf(vid: str, raw: bytes) -> list[WineRow]:
    """1082 La Lumira: 'Producer (Town)' heading + indented 'Wine 2022   euro 24,00' lines; from OLTRALPE
    on the producer follows ' – ' in the wine line. Half bottles (lt 0,375) skipped."""
    rows, section, producer = [], "", None
    for line in _layout_lines(raw):
        t = _tidy(line.replace("\u200b", " ").replace("\t", " "))
        if not t:
            continue
        m = re.search(r"euro\s*(\d{1,4}(?:,\d{2})?)\s*$", t)
        if not m:
            if line.startswith(" ") or len(t) > 70:
                continue
            if re.fullmatch(r"(?:Il Lambrusco|Le bollicine italiane|I vini bianchi italiani|I Vini Rossi italiani|"
                            r"I vini rosati.*|OLTRALPE|CHAMPAGNE|BIANCHI|ROSSI|VINI DA DESSERT|I vini dolci.*)", t,
                            re.I):
                section = "Champagne" if t == "CHAMPAGNE" else (section if t == "OLTRALPE" else t)
                producer = None
                continue
            if re.search(r"\([^)]+\)$", t):
                producer = re.sub(r"\s*\([^)]*\)$", "", t)
            continue
        name = t[:m.start()].strip()
        if re.search(r"(?i)\blt\s*0[,.]375|0[,.]375", name):
            continue
        prod = producer
        if producer is None or section in ("Champagne", "BIANCHI", "ROSSI", "VINI DA DESSERT"):
            parts = re.split(r"\s+[–-]\s+", name)
            if len(parts) >= 2:
                name, prod = " ".join(parts[:-1]), parts[-1]
            else:
                prod = None
        if not prod or re.search(r"(?i)magnum|1[,.]5\s*l", name):
            continue  # Paolo: exclude magnums and entries without a producer
        rows.append(_row(vid, section, re.sub(r"[“”]", "", name), prod, _price(m.group(1)), t))
    return _dedupe(rows)



def b08_longarola_pdf(vid: str, raw: bytes) -> list[WineRow]:
    """1055 Agriturismo Longarola: 'Wine – grapes   Producer   € 22' rows with a description line below,
    under centred 'Vini Bianchi Fermi'-style headings; glasses / beer pages skipped."""
    return _table(vid, _layout_lines(raw), gap=3,
                  sec_rx=re.compile(r"^(?:Vini|Bollicine|Champagne|Spumanti|Rosati|Passiti|Dolci)\b", re.I),
                  skip_sec=re.compile(r"(?i)calice|bicchiere|birr|distillat|amari"))



def b08_grimandi_pdf(vid: str, raw: bytes) -> list[WineRow]:
    """1083 Trattoria Grimandi: 'Label    26 euro' then 'Denomination (grapes) – PRODUCER' (may wrap to a
    third line), under centred headings. The glass pages before 'Per gli amanti delle bollicine' skipped."""
    lines = [l for l in _layout_lines(raw) if l.strip()]
    try:
        start = next(i for i, l in enumerate(lines) if "amanti delle bollicine" in l)
    except StopIteration:
        return []
    rows, section = [], "Bollicine"
    i = start + 1
    while i < len(lines):
        line = lines[i]
        t = _tidy(line)
        m = re.search(r"\s{3,}(\d{1,4}(?:[,.]\d{2})?)\s*euro\s*$", line)
        if not m:
            if line.startswith("     ") and len(t) < 60:
                section = t
            i += 1
            continue
        label = _tidy(line[:m.start()])
        desc = _tidy(lines[i + 1]) if i + 1 < len(lines) else ""
        j = i + 2
        if j < len(lines) and not re.search(r"euro\s*$", lines[j]) and not lines[j].startswith("     ") \
                and lines[j].strip() == lines[j].strip().upper() and len(lines[j].strip()) < 40:
            desc += " " + _tidy(lines[j])
            j += 1
        i = j
        if re.search(r"(?i)calic|birr|distill|grappa|amaro", section):
            continue
        parts = re.split(r"\s+[–-]\s+", desc)
        prod = None
        if len(parts) >= 2 and re.search(r"[A-Z]{3}", parts[-1]):
            prod = _cap(parts[-1]).replace("T. Di ", "Tenuta di ").replace("Fatt. ", "Fattoria ").replace(" E ", " e ")
            desc = " ".join(parts[:-1])
        if re.search(r"(?i)magnum", label + desc + section):
            continue  # Paolo: exclude the 23 magnums
        fmt = 750
        if re.search(r"(?i)0[,.]375|37[,.]5\s*cl|\bmezza\b", label + desc):
            continue
        label = re.sub(r"(?i)\s*-?\s*magnum", "", re.sub(r"[“”\"]", "", label))
        name = _tidy(f"{label} {re.sub(r'\s*\([^)]*\)', '', desc)}")
        rows.append(_row(vid, section, name, prod, _price(m.group(1)), f"{t} | {desc}", fmt=fmt))
    return _dedupe(rows)



def b08_bertinelli_pdf(vid: str, raw: bytes) -> list[WineRow]:
    """1045 Bertinelli: two-line entries 'Name   2019|Producer   60€' + 'Denomination/Uve   Producer';
    lowercase section headings ('vini bianchi del territorio'), region lines ('Toscana').
    The 'proposte al calice' block (up to the Coravin note) is skipped."""
    lines = [l for l in _layout_lines(raw) if l.strip()]
    try:
        start = next(i for i, l in enumerate(lines) if "Coravin" in l) + 1
    except StopIteration:
        start = 0
    rows, section, region = [], "", None
    for i in range(start, len(lines)):
        line = lines[i]
        cells = _cells(line, 2)
        m = re.fullmatch(r"(\d{1,4})\s*€", cells[-1]) if cells else None
        if not m:
            if len(cells) == 1 and not line.startswith(" "):
                t = cells[0]
                if t == t.lower() and re.match(r"vini|bollicine|passiti|dolci", t):
                    section, region = t, None
                elif len(t) < 30 and not t.startswith("Uve") and t[:1].isupper() and " - " not in t:
                    region = t
            continue
        name, mid = cells[0], cells[1:-1]
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        ncells = _cells(nxt, 2) if not re.search(r"\d\s*€\s*$", nxt) else []
        vintage, prod, desc = None, None, ""
        if mid:
            my = re.match(r"((?:19|20)\d\d)\s*(.*)$", mid[0])
            if my:
                vintage = int(my.group(1))
                mid = ([my.group(2)] if my.group(2) else []) + mid[1:]
        if mid:
            prod = mid[0]
        if ncells:
            tail = ncells[-1] if (nxt.startswith("   ") or len(ncells) >= 2) else None
            if tail and tail.startswith("("):
                tail = None
            if tail:
                prod = f"{prod} {tail}" if prod else tail
            if not nxt.startswith("   "):
                desc = ncells[0]
        if desc.startswith("Uve") or "Uve:" in desc:
            desc = desc.split("Uve:")[0].rstrip(" -")
        wine = _tidy(f"{name} {desc}".replace("*", ""))
        rows.append(_row(vid, section, re.sub(r"[“”]", "", wine), prod, float(m.group(1)), f"{line.strip()} | {nxt.strip()}",
                         vintage=vintage, region=region))
    return _dedupe(rows)



def b08_cerchio_pdf(vid: str, raw: bytes) -> list[WineRow]:
    """1054 Il Cerchio: 'Wine, Brut ‘16    € 48' + 'Producer - Town (BS) - grapes'; section headings
    (BOLLICINE, VINI BIANCHI, ...) and region headings (LOMBARDIA, FRANCIA ...). A price alone on a line
    belongs to the name on the next line."""
    lines = [_tidy(l) for l in _layout_lines(raw) if l.strip()]
    rows, section, region, pend = [], "", None, None
    for i, t in enumerate(lines):
        if re.fullmatch(r"€\s*\d{1,4}(?:[,.]\d{2})?", t):
            pend = t
            continue
        if pend and not re.search(r"€\s*\d", t):
            t, pend = f"{t} {pend}", None
        m = re.search(r"€\s*(\d{1,4}(?:[,.]\d{2})?)\s*$", t)
        if not m:
            if re.fullmatch(r"(?i)bollicine|champagne|vini [\w ]+|spumanti.*|rosati", t) and len(t) < 50:
                section, region = t, None
            elif t == t.upper() and re.search(r"[A-Z]{4}", t) and len(t) < 50:
                region = t.split(",")[0].title()
            continue
        if re.search(r"(?i)calice|bicchiere|birr|distill|amar|grapp", section):
            continue
        name = t[:m.start()].strip()
        vintage = None
        my = re.search(r"\s*[‘’'](\d\d)\b", name)
        if my:
            vintage = 2000 + int(my.group(1)) if int(my.group(1)) < 40 else 1900 + int(my.group(1))
            name = name[:my.start()] + name[my.end():]
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        prod = None
        if not re.search(r"€\s*\d", nxt):
            prod = re.split(r"\s+-\s+|,\s+", nxt)[0]
            prod = re.sub(r"(?i)^(?:s\.?c\.|soc\.\s*agr\.|az\.\s*agr\.|azienda agricola)\s+", "", prod).strip() or None
        if re.search(r"(?i)0[,.]375|37[,.]5\s*cl", name):
            continue
        if re.search(r"(?i)magnum|1[,.]5\s*l", name):
            continue  # Paolo: exclude the 2 magnums
        fmt = 750
        rows.append(_row(vid, section or "Vini", re.sub(r"[“”]", "", name).strip(" ,"), prod, _price(m.group(1)),
                         f"{t} | {nxt}", vintage=vintage, fmt=fmt, region=region))
    return _dedupe(rows)



def b08_stelladimare_pdf(vid: str, raw: bytes) -> list[WineRow]:
    """1044 Stella di Mare: blocks 'LABEL (caps)' / 'Denomination – Producer • grapes' / 'Region   € 44'
    under lowercase section headings ('bollicine', 'cremant francia', ...). Text paragraphs between
    blocks are ignored (a block starts at its UPPERCASE label)."""
    lines = [_tidy(l) for l in _layout_lines(raw) if l.strip()]
    rows, section, block = [], "", []
    for t in lines:
        m = re.search(r"€\s*(\d{1,4}(?:[,.]\d{2})?)\s*$", t)
        if m:
            region = t[:m.start()].strip() or None
            if region and re.search(r"•|–| - |%", region):
                block.append(region)
                region = None
            # label = first UPPERCASE line(s) of the block
            caps_idx = [k for k, b in enumerate(block) if re.sub(r"^bio\s*/\s*", "", b) ==
                        re.sub(r"^bio\s*/\s*", "", b).upper() and re.search(r"[A-Z]{3}", b)]
            if caps_idx and not re.search(r"(?i)calice|birr|distill|amar|grapp|mezzine|37[,.]5", section):
                k0 = caps_idx[0]
                k1 = k0
                while k1 + 1 in caps_idx:
                    k1 += 1
                label = " ".join(re.sub(r"^bio\s*/\s*", "", b) for b in block[k0:k1 + 1])
                rest = " ".join(block[k1 + 1:])
                if re.search(r"(?i)\bbirr|\bipa\b|\b33\s*cl\b|\blager\b", label + " " + rest):
                    break
                prod = None
                left = rest.split("•")[0]
                if "–" in left:
                    desc, prod = left.rsplit("–", 1)
                    prod = prod.strip()
                elif "•" in rest and not re.search(r"\d|%", left) and len(left.split()) <= 6:
                    prod, desc = left.strip(), ""
                else:
                    desc = left
                    if region and section.startswith("champ") and len(region.split()) <= 4 \
                            and not re.search(r"\d|%|\(", region):
                        prod = region
                desc = re.sub(r"\([^)]*\)|\b\d+\s*gr/L\b|\s+s\.a\.", " ", desc)
                if prod:
                    prod = re.sub(r"\s*\d+\s*gr/L$|\s+\d+\s*%.*$", "", prod).strip() or None
                name = _tidy(f"{_mixcap(label)} {desc}")
                fmt = 1500 if re.search(r"(?i)magnum", label + rest) else 750
                if not re.search(r"(?i)0[,.]375|37[,.]5\s*cl", label + rest):
                    rows.append(_row(vid, section, re.sub(r"[“”]", "", name), prod, _price(m.group(1)),
                                     " | ".join(block + [t]), fmt=fmt, region=region))
            block = []
            continue
        if (t == t.lower() and re.search(r"[a-z]{4}", t) and len(t) < 40 and "/" not in t) \
                or re.fullmatch(r"(?i)vini [a-z]+(?: [a-z]+)*", t) or re.search(r"(?i)mezzine|37[,.]5\s*cl", t):
            section, block = t, []
            continue
        block.append(t)
    return _dedupe(rows)



_VERANDA_MARK = re.compile(r"(?i)(?:\b(?:19|20)\d\d\b|D\.O\.C\.G\.|D\.O\.C\.|I\.G\.T\.|I\.G\.P\.|D\.O\.P\.|\bdocg?\b|\bigt\b|"
                           r"\bbrut\b|extra dry|\bdry\b|millesimato|metodo (?:classico|martinotti)|\bamabile\b|"
                           r"\bfrizzante\b|\bsecco\b|\bdolce\b|riserva|edizione|\(150 cl\.?\))")


def b08_veranda_pdf(vid: str, raw: bytes) -> list[WineRow]:
    """1056 La Veranda: 'Label Denomination D.O.C. 2024 Producer' + 'Grapes (Region)   € 26' under
    UPPERCASE headings; the producer is what follows the last appellation / vintage / style word."""
    lines = [_tidy(l) for l in _layout_lines(raw) if l.strip()]
    items, section = [], ""
    for i, t in enumerate(lines):
        m = re.search(r"€\s*(\d{1,4}(?:[,.]\d{2})?)\s*$", t)
        if not m:
            if t == t.upper() and re.search(r"[A-Z]{4}", t) and len(t) < 40:
                section = t
            continue
        if i == 0 or re.search(r"€\s*\d", lines[i - 1]) or re.search(r"(?i)calic|birr|distill|amar", section):
            continue
        name = lines[i - 1]
        mreg = re.search(r"\(([^)]*)\)", t[:m.start()])
        items.append((section, name, _price(m.group(1)), mreg.group(1) if mreg else None, t))
    todo = []
    for k, (sec, name, price, region, t) in enumerate(items):
        marks = list(_VERANDA_MARK.finditer(name))
        prod = None
        if marks:
            tail = name[marks[-1].end():].strip(" ,-")
            if tail and 1 <= len(tail.split()) <= 5 and tail[:1].isupper():
                prod = tail
                name = name[:marks[-1].end()]
        if prod is None:
            todo.append(k)
        items[k] = (sec, name, price, region, t, prod)
    split = _split_producers([items[k][1] for k in todo])
    for k, (w, p_) in zip(todo, split):
        sec, name, price, region, t, _ = items[k]
        items[k] = (sec, w, price, region, t, p_)
    rows = []
    for sec, name, price, region, t, prod in items:
        fmt = 1500 if re.search(r"(?i)150 cl|magnum", name) else 750
        if re.search(r"(?i)37[,.]5\s*cl|0[,.]375", name):
            continue
        name = re.sub(r"(?i)\s*\(150 cl\.?\)", "", name)
        rows.append(_row(vid, sec, name, prod, price, f"{name} | {t}", fmt=fmt, region=region))
    return _dedupe(rows)



def b08_nunziadeina(vid: str, raw: bytes) -> list[WineRow]:
    """1074 La Nunziadêina: full list after 'N voci in carta': 'Name' / 'PRODUCER · area · COUNTRY ·
    Tipologia · Annata 2024' / '113' (bottle price). The 'Best of' / glass block above it is skipped."""
    lines = _html_lines(raw)
    try:
        start = next(i for i, l in enumerate(lines) if re.fullmatch(r"\d+ voci in carta", l))
    except StopIteration:
        return []
    rows = []
    for i in range(start + 1, len(lines) - 1):
        meta = lines[i]
        parts = [p.strip() for p in meta.split("·")]
        if len(parts) < 3 or not re.fullmatch(r"\d{1,4}(?:[,.]\d{2})?", lines[i + 1]):
            continue
        name = lines[i - 1]
        prod, kind = parts[0], ""
        vintage = None
        rest = parts[1:]
        if rest and rest[-1].startswith("Annata"):
            mv = re.search(rf"{YEAR}", rest[-1])
            vintage = int(mv.group(0)) if mv else None
            rest = rest[:-1]
        if rest:
            kind = rest[-1]
            rest = rest[:-1]
        region = " · ".join(r.title() if r == r.upper() else r for r in rest) or None
        if re.search(r"(?i)distillat|grappa|birra|sidro|liquore", kind):
            continue
        fmt = 1500 if re.search(r"(?i)magnum", name) else (375 if re.search(r"(?i)0[,.]375|37[,.]5\s*cl", name) else 750)
        if fmt == 375:
            continue
        rows.append(_row(vid, kind, re.sub(r"(?i)\s*\bmagnum\b", "", name), _mixcap(prod), _price(lines[i + 1]),
                         f"{name} | {meta} | {lines[i + 1]}", vintage=vintage, fmt=fmt, region=region))
    return _dedupe(rows)



def b08_osteriapane(vid: str, raw: bytes) -> list[WineRow]:
    """1077 Osteria del Pane: 'PRODUCER (Town PR)' / '-Wine 2024' / ['1,5L'] / '22,00' / grapes, under
    short section headings ('Bollicine', ...). Half bottles and magnums are excluded (Paolo's note)."""
    lines = _html_lines(raw)
    rows, section, producer = [], "", None
    for i, t in enumerate(lines):
        if re.fullmatch(r"(?i)(?:lambrusc\w*|bollicine|bianchi|rossi|rosati|rosé|champagne|dolci|passiti|"
                        r"vini [\w ]+|spumanti|frizzanti|orange|macerati)", t):
            section, producer = t, None
            continue
        if re.fullmatch(r"[A-ZÀ-Ý0-9’'&.\- ]{3,}\s*\(.*\)", t):
            producer = _cap(re.sub(r"\s*\(.*\)$", "", t))
            continue
        if not t.startswith("-") or i + 1 >= len(lines):
            continue
        j = i + 1
        fmt = 750
        if re.fullmatch(r"(?i)(?:1[,.]5\s*l|0[,.]375\s*l?|0[,.]5\s*l|3\s*l|37[,.]5\s*cl|magnum)", lines[j]):
            fmt = 0
            j += 1
        if j >= len(lines) or not re.fullmatch(r"\d{1,4},\d{2}", lines[j]) or not fmt:
            continue
        if re.search(r"(?i)magnum|0[,.]375|37[,.]5\s*cl", t) or re.search(r"(?i)calic|birr|distill", section):
            continue
        name = re.sub(r"\s*\(rifermentato in bottiglia\)", "", t[1:]).strip()
        grapes = lines[j + 1] if j + 1 < len(lines) and not lines[j + 1].startswith("-") else None
        rows.append(_row(vid, section, name, producer, _price(lines[j]), f"{producer} | {t} | {lines[j]}",
                         grapes=grapes))
    return _dedupe(rows)



def _block_texts(raw: bytes) -> list[str]:
    """Text of each <p>/<h*>/<li>, joined without separators (for pages that split words in spans)."""
    soup = _soup(raw.decode("utf-8", "replace"))
    out = []
    for el in soup.find_all(["p", "h1", "h2", "h3", "h4", "h5", "h6", "li"]):
        t = re.sub(r"\s+", " ", el.get_text("")).strip()
        if t:
            out.append(t)
    return out


def b08_quattrochiacchiere(vid: str, raw: bytes) -> list[WineRow]:
    """1081 Quattro Chiacchiere: 'WINE "LABEL" Doc 2025 13% vol. € 24,00' + 'PRODUCER (REGION)' under
    BOLLICINE / VINI BIANCHI / VINI ROSSI; glasses skipped; items marked 'in arrivo, non disponibile'
    are kept (they are on the list)."""
    lines = _block_texts(raw)
    rows, section, pend = [], "", None
    for t in lines:
        if re.fullmatch(r"(?:BOLLICINE|VINI [A-Z ]+|ROSATI|CHAMPAGNE|PASSITI|DOLCI)", t):
            section, pend = t, None
            continue
        if re.search(r"(?i)calic|bicchiere", section):
            continue
        m = re.search(r"€\s*(\d{1,4}(?:,\d{2})?)\s*$", t)
        if m and section:
            pend = (t[:m.start()], _price(m.group(1)), t)
            continue
        mp = re.fullmatch(r"(.+?)\s*\(\s*([A-Z ]+?)\s*\)", t)
        if pend and mp and not re.search(r"(?i)arrivo|biologico", t) and mp.group(1) == mp.group(1).upper():
            name, price, raw_t = pend
            pend = None
            vint = None
            mv = re.search(rf"\b({YEAR})\b(?!\s*\d)", re.sub(r"sboccatura \S+", "", name))
            if mv:
                vint = int(mv.group(1))
            name = re.sub(r"(?i)\s*\d{1,2}(?:,\d)?\s*%\s*(?:vol\.?)?|\s*sboccatura \S+|\s*S\.A:?|\s*\bvsq\b", " ", name)
            name = re.sub(r"[\"“”]", " ", name)
            if vint:
                name = re.sub(rf"\b{vint}\b", " ", name)
            rows.append(_row(vid, section, _mixcap(_tidy(name)), _cap(re.sub(r"(?i)^az\.\s*ag\.\s*", "", mp.group(1))),
                             price, f"{raw_t} | {t}", vintage=vint, region=mp.group(2).title()))
    return _dedupe(rows)



def b08_morefood(vid: str, raw: bytes) -> list[WineRow]:
    """1079 More Food: wines in the menu page between 'Questa è la nostra selezione' and the rum list:
    'PRODUCER WINE (notes): € 32'. Headings are split into syllables ('FRAN','CIA',...) and are joined
    back. No producer column: the pipeline guesses it from the name (producer_from_name)."""
    lines = _html_lines(raw)
    try:
        start = next(i for i, l in enumerate(lines) if l.startswith("Questa è la nostra selezione"))
    except StopIteration:
        return []
    rows, section, frag, pend = [], "Bollicine", "", ""
    for t in lines[start:]:
        if re.fullmatch(r"[A-ZÀ-Ý’']{1,6}", t) or t == "<>":
            frag += t if t != "<>" else ""
            continue
        if frag:
            if re.fullmatch(r"(?:I|LE)?(?:RUM|WHISKY|GRAPPE|AMARI|DISTILLATI)", frag):
                break
            if len(frag) > 3:
                section = {"ROSSIMOSSI": "Rossi mossi", "ROSSIFERMI": "Rossi fermi", "FERMI": "Bianchi fermi",
                           "VINIDAFAVOLA": "Vini da favola", "ALTALANGA": "Alta Langa"}.get(frag, frag.title())
            frag = ""
        m = re.search(r":?\s*€\s*(\d{1,4}(?:,\d{1,2})?)", t)
        if not m:
            if (t.isupper() and " " in t) or (pend and len(pend) < 120):
                pend = f"{pend} {t}".strip() if t[:1].isalpha() else pend
            continue
        name = f"{pend} {t[:m.start()]}".strip() if pend and not pend.startswith("(") else t[:m.start()]
        pend = ""
        if re.search(r"(?i)calic|mezza|0[,.]375", name):
            continue
        name = re.sub(r"\s*\((?:[^()]*)\)?\s*$", "", name.split(" (")[0] if " (" in name else name)
        name = re.sub(r"(?i)\s*(?:pinot|chardonnay)\s+\w+\s+\d+%.*$", "", name).strip(" :*")
        name = re.sub(r"\s+\d+%.*$", "", name).strip(" :*")
        name = re.sub(r"^(?:PROSECCO|BIANCHI)\s+(?=[A-Z])", "", name)
        if len(name) < 4:
            continue
        rows.append(_row(vid, section, _cap(name) if name.isupper() else name, None, _price(m.group(1)), t))
    return _dedupe(rows)



def b08_galgano(vid: str, raw: bytes) -> list[WineRow]:
    """1006 Enoteca Galgano: WooCommerce Store API (woo_store fetcher); titles 'Producer: Wine “Label”'.
    Grappe, wine boxes and products without a price are skipped."""
    rows = []
    for p in json.loads(raw)["products"]:
        cats = p.get("categories") or []
        name = clean_space(p["name"])
        if not any(re.fullmatch(r"(?i)vini|bianchi|rossi|rosati|aromatici|bollicine|spumanti|champagne|dolci|"
                                r"passiti|lambrusc\w*", c) for c in cats) \
                or any(re.search(r"(?i)grapp|box|distill|liquor", c) for c in cats) or ":" not in name:
            continue
        price = int(p["price"]) / 10 ** int(p.get("minor") or 2) if p.get("price") else None
        if not price:
            continue
        prod, wine = [x.strip() for x in name.split(":", 1)]
        fmt = _shop_fmt(name)
        sec = " / ".join(c for c in cats if c.lower() != "vini") or "Vini"
        rows.append(_row(vid, sec, re.sub(r"[“”]", "", wine), prod, price, f"{name} | {', '.join(cats)} | {price}",
                         fmt=fmt))
    return _dedupe(rows)



def _poscells(line: str, gap: int = 2) -> list[tuple[int, str]]:
    return [(m.start(), m.group(0)) for m in re.finditer(r"\S+(?: {1,%d}\S+)*" % (gap - 1), line)]


def b08_serafini_pdf(vid: str, raw: bytes) -> list[WineRow]:
    """992 Casa Serafini: 4 columns 'Wine | Producer | 2021 | € 80' with the grapes on the next line.
    The text is out of order (Paolo's caveat): long producer names wrap into the grape line, the
    price can sit alone on the line above or below, and a name can sit alone above its grape line.
    Each wine line takes the nearest unused lone price. Centred headings = section / region."""
    lines = [l.replace("\t", "    ") for l in _layout_lines(raw) if l.strip()]
    lone = re.compile(r"^\s{20,}(?:S\.A\.|(?:19|20)\d\d)?\s*€\s*(\d{1,4})\s*$")
    used: set[int] = set()
    rows, section, region = [], "", None
    yr = re.compile(r"^(?:S\.A\.|(?:19|20)\d\d)$")
    for i, line in enumerate(lines):
        cells = _poscells(line)
        if not cells or lone.match(line):
            continue
        if cells[0][0] >= 8:
            t = _tidy(line)
            if t == t.upper() and re.search(r"[A-Z]{4}", t) and "€" not in t:
                if re.search(r"(?i)bollicine|vini|champagne|rosati|dolci|passiti|calic|orange|macerati", t):
                    section, region = t, None
                else:
                    region = t.title()
            continue
        mp = re.search(r"€\s*(\d{1,4})\s*$", line)
        text = [c for c in cells if not re.fullmatch(r"(?:S\.A\.|(?:19|20)\d\d)?\s*€\s*\d+", c[1]) and not yr.match(c[1])]
        has_year = any(yr.match(c[1]) or re.match(r"(?:19|20)\d\d\s*€", c[1]) for c in cells)
        grape_line = "%" in text[0][1] if text else True
        name = prod = None
        prod_col = None
        if not grape_line and len(text) >= 2 and (mp or has_year):
            name, prod, prod_col = text[0][1], text[1][1], text[1][0]
        elif not grape_line and len(text) >= 2 and not mp:
            # a name + producer line whose year/price are elsewhere
            near = [k for k in (i + 1, i - 1, i + 2) if 0 <= k < len(lines) and k not in used and lone.match(lines[k])]
            if not near:
                continue
            name, prod, prod_col = text[0][1], text[1][1], text[1][0]
        elif grape_line and mp and len(text) >= 2 and i > 0:
            prev = _poscells(lines[i - 1])
            if len(prev) == 1 and prev[0][0] <= 2 and "%" not in prev[0][1] and "€" not in lines[i - 1]:
                name, prod, prod_col = prev[0][1], text[1][1], text[1][0]
            elif len(prev) == 2 and prev[0][0] <= 2 and "%" not in lines[i - 1] and "€" not in lines[i - 1] \
                    and not re.search(r"\d{4}", lines[i - 1]):
                name, prod, prod_col = prev[0][1], prev[1][1], None
        elif grape_line and mp and len(text) == 1 and i > 0:
            prev = _poscells(lines[i - 1])
            if len(prev) == 2 and prev[0][0] <= 2 and "%" not in lines[i - 1] and "€" not in lines[i - 1] \
                    and not re.search(r"\d{4}", lines[i - 1]):
                name, prod = prev[0][1], prev[1][1]
        elif not grape_line and len(text) == 1 and mp:
            name = text[0][1]
        if not name:
            continue
        price = None
        if mp:
            price = float(mp.group(1))
        else:
            for k in (i + 1, i - 1, i + 2):
                if 0 <= k < len(lines) and k not in used:
                    m2 = lone.match(lines[k])
                    if m2:
                        price, _ = float(m2.group(1)), used.add(k)
                        break
        if price is None:
            continue
        my = re.search(r"\b((?:19|20)\d\d)\b", " ".join(c[1] for c in cells if c not in text))
        if prod_col is not None:
            for k in (i + 1, i + 2):
                if k < len(lines) and not lone.match(lines[k]):
                    pc = [c for c in _poscells(lines[k]) if abs(c[0] - prod_col) <= 4]
                    if pc and not re.search(r"€|\d{4}|%", pc[0][1]) and _poscells(lines[k])[0][0] <= 2 \
                            and "%" in _poscells(lines[k])[0][1] + " %" and len(_poscells(lines[k])) >= 2:
                        prod = f"{prod} {pc[0][1]}"
                    break
        if re.search(r"(?i)calic", section):
            continue
        fmt = 1500 if re.search(r"(?i)magnum", name) else 750
        rows.append(_row(vid, section, re.sub(r"[‘“”]|’(?=\s|$)", "", name).strip(), prod, price,
                         line.strip(), vintage=int(my.group(1)) if my else None, fmt=fmt, region=region))
    return _dedupe(rows)



def b08_romani(vid: str, raw: bytes) -> list[WineRow]:
    """1050 Romani: the shared dash_price_text reader ('Wine – Producer € 24'), minus the two dessert
    wines sold by the glass (Paolo's note); 'cl 50' bottles get format 500 and the producer from the name."""
    from .region_lombardia import dash_price_text
    out = []
    for r in dash_price_text(vid, raw):
        if r.producer and re.fullmatch(r"(?i)calice|al calice", r.producer.strip()):
            continue
        if r.producer and re.fullmatch(r"(?i)cl\.?\s*50", r.producer.strip()):
            wine, prod = _split_producers([r.wine])[0]
            r.wine, r.producer, r.format_ml = wine, prod, 500
        out.append(r)
    return out


REGION_IMPORTERS = {
    "b08_sanpietro_pdf": b08_sanpietro_pdf,
    "b08_castellaccio_pdf": b08_castellaccio_pdf,
    "b08_nidopicchio_pdf": b08_nidopicchio_pdf,
    "b08_scandiano_pdf": b08_scandiano_pdf,
    "b08_stelladoro_pdf": b08_stelladoro_pdf,
    "b08_fornio_pdf": b08_fornio_pdf,
    "b08_sensi_pdf": b08_sensi_pdf,
    "b08_voltone_pdf": b08_voltone_pdf,
    "b08_fratta_pdf": b08_fratta_pdf,
    "b08_scuderia_pdf": b08_scuderia_pdf,
    "b08_semplice_pdf": b08_semplice_pdf,
    "b08_mavala_pdf": b08_mavala_pdf,
    "b08_badessa_pdf": b08_badessa_pdf,
    "b08_hostaria900": b08_hostaria900,
    "b08_bellaria": b08_bellaria,
    "b08_cattivelli": b08_cattivelli,
    "b08_biscione": b08_biscione,
    "b08_lafonte": b08_lafonte,
    "b08_barolino": b08_barolino,
    "b08_busseto": b08_busseto,
    "b08_bottegapesce": b08_bottegapesce,
    "b08_riservadelre": b08_riservadelre,
    "b08_favo": b08_favo,
    "b08_cavazzone_pdf": b08_cavazzone_pdf,
    "b08_sanfaustino": b08_sanfaustino,
    "b08_servi": b08_servi,
    "b08_masticabrodo": b08_masticabrodo,
    "b08_berso": b08_berso,
    "b08_smorfia": b08_smorfia,
    "b08_lumira_pdf": b08_lumira_pdf,
    "b08_longarola_pdf": b08_longarola_pdf,
    "b08_grimandi_pdf": b08_grimandi_pdf,
    "b08_bertinelli_pdf": b08_bertinelli_pdf,
    "b08_cerchio_pdf": b08_cerchio_pdf,
    "b08_stelladimare_pdf": b08_stelladimare_pdf,
    "b08_veranda_pdf": b08_veranda_pdf,
    "b08_nunziadeina": b08_nunziadeina,
    "b08_osteriapane": b08_osteriapane,
    "b08_quattrochiacchiere": b08_quattrochiacchiere,
    "b08_morefood": b08_morefood,
    "b08_galgano": b08_galgano,
    "b08_serafini_pdf": b08_serafini_pdf,
    "b08_romani": b08_romani,
}
REGION_FETCHERS: dict = {}
