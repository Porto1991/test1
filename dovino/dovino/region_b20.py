"""Batch 20 of Paolo's new venues (December 2026): Milan, Florence, Lombardy, Tuscany, Liguria.
Sources are in sources_b20.json (ids ``n<census>_<slug>``); importer / fetcher names are prefixed ``b20_``.

Every importer has the usual signature ``fn(venue_id, raw) -> list[WineRow]``. PDFs whose plain pdftotext
output is unusable (letter-spaced words, columns) are read with pdfplumber, which the CI installs; the word
positions let us cut columns by x. Paolo's notes (skip glasses, magnums, spirits, food) are applied here,
pipeline.keep_row removes the rest.
"""
from __future__ import annotations

import io
import re

from . import producers as _producers
from .model import WineRow
from .region_centro_sud import _pages, _pdf_raws
from .roma import _is_wine_word
from .region_extra import _is_glass, _mk, _price, _skip, _tidy, _upper
from .shops import _soup
from .textutil import clean_space

YEAR = r"(?:19[4-9]\d|20[0-3]\d)"
SECTIONS = [
    (re.compile(r"bollicin|spumant|sparkling|champagne|metodo classico|franciacorta|bulles|frizzant", re.I), "Bollicine"),
    (re.compile(r"rosat|ros[eéè]\b|orange|macerat", re.I), "Rosati"),
    (re.compile(r"dolc|dessert|passit|sweet|liquoros|moscato", re.I), "Dolci"),
    (re.compile(r"bianc|white", re.I), "Bianchi"),
    (re.compile(r"ross[io]|red\b|reds", re.I), "Rossi"),
]


def _sec_of(text: str) -> str | None:
    for rx, name in SECTIONS:
        if rx.search(text):
            return name
    return None


def _squash(s: str) -> str:
    """'B O L L I C I N E' / 'ITAL IA' -> 'BOLLICINE' / 'ITALIA' (headers with letter spacing)."""
    return re.sub(r"\s+", "", s)


def _tail_producer(text: str, min_words: int = 1) -> tuple[str, str | None]:
    """'Barolo Lecinquevigne Damilano' -> ('Barolo Lecinquevigne', 'Damilano'): the longest known producer
    (dovino/producers.json) that ends the name; a one-word producer must not be a wine word."""
    toks = text.split()
    table = _producers._table()
    for k in range(min(5, len(toks) - 1), min_words - 1, -1):
        part = toks[-k:]
        key = _producers._n(" ".join(part))
        if key in table and (k > 1 or (len(key) >= 4 and not _is_wine_word(part[0])
                                       and key not in _producers.GENERIC and part[0][:1].isupper())):
            return _tidy(" ".join(toks[:-k])), table[key]
    return text, None


# ==========================================================================
# pdfplumber helpers
# ==========================================================================
def _plumber_pages(raw: bytes, x_tol: float = 3) -> list[list[str]]:
    """Text of each page in layout mode (columns kept as runs of spaces), without blank lines."""
    import pdfplumber                                   # installed by the workflow
    out = []
    try:
        with pdfplumber.open(io.BytesIO(raw)) as pdf:
            for pg in pdf.pages:
                t = pg.extract_text(layout=True, x_tolerance=x_tol) or ""
                out.append([l.rstrip() for l in t.splitlines() if l.strip()])
    except Exception:                                   # noqa: BLE001  (damaged file -> no rows, guard keeps old list)
        return []
    return out


def _plumber_cells(raw: bytes, x_tol: float = 2, gap: float = 7, y_tol: float = 3,
                   crop: tuple[float, float] | None = None) -> list[list[list[tuple[float, str]]]]:
    """Pages -> lines -> cells (x0, text): words closer than `gap` points are one cell.
    `crop` = (x_from, x_to) as fractions of the page width (two-column pages)."""
    import pdfplumber
    pages = []
    try:
        with pdfplumber.open(io.BytesIO(raw)) as pdf:
            for pg in pdf.pages:
                if crop:
                    pg = pg.crop((pg.width * crop[0], 0, pg.width * crop[1], pg.height))
                words = pg.extract_words(x_tolerance=x_tol, y_tolerance=y_tol)
                lines: list[list[dict]] = []
                for w in sorted(words, key=lambda w: (round(w["top"]), w["x0"])):
                    if lines and abs(lines[-1][0]["top"] - w["top"]) <= y_tol:
                        lines[-1].append(w)
                    else:
                        lines.append([w])
                plines = []
                for ws in lines:
                    ws.sort(key=lambda w: w["x0"])
                    cells: list[list] = []
                    for w in ws:
                        if cells and w["x0"] - cells[-1][2] < gap:
                            cells[-1][1] += " " + w["text"]
                            cells[-1][2] = w["x1"]
                        else:
                            cells.append([w["x0"], w["text"], w["x1"]])
                    plines.append([(c[0], c[1]) for c in cells])
                pages.append(plines)
    except Exception:                                   # noqa: BLE001
        return []
    return pages


# ==========================================================================
# 1561 Pacifico (Milan): NAME | vintage | PRODUCER | REGION | price, grapes below
# ==========================================================================
PAC_ROW = re.compile(rf"^\s*(?P<name>\S.*?)\s+(?P<year>{YEAR}|N\.\s?V\.|\d{{2,3}}\^)\s+(?P<mid>\S.*?)\s+"
                     r"(?P<price>\d{2,5})\s*$")
PAC_SUB = {"ITALIA", "FRANCIA", "SARDEGNA", "INTERNAZIONALI", "ITALIAROSÉ", "FRANCIAROSÉ", "ITALIAROSE", "FRANCIAROSE"}
PAC_REGIONS = ("LOMBARDIA", "CHAMPAGNE", "ABRUZZO", "SARDEGNA", "VENETO", "TOSCANA", "UMBRIA", "BORGOGNA",
               "PIEMONTE", "TRENTINO", "TRENITNO", "CAMPANIA", "SICILIA", "FRIULI", "ALTO ADIGE", "MARCHE", "PUGLIA",
               "LAZIO", "LIGURIA", "CALABRIA", "BASILICATA", "MOLISE", "VALLE D’AOSTA", "EMILIA", "BORDEAUX",
               "LOIRA", "RODANO", "ALSAZIA", "JURA", "LANGUEDOC", "PROVENZA", "GERMANIA", "AUSTRIA", "SPAGNA",
               "PORTOGALLO", "SLOVENIA", "USA", "CALIFORNIA", "AUSTRALIA", "NUOVA ZELANDA", "CILE", "ARGENTINA",
               "SUD AFRICA", "LIBANO", "GRECIA", "OREGON", "FRIULI V. G.", "BEAUJOLAIS", "CHABLIS", "FRANCIA", "ITALIA",
               "SPAGNA", "SLOVENIA", "CROAZIA", "ISTRIA", "WASHINGTON", "SAVOIA", "SANTA BARBARA")


def b20_pacifico_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, magnum, pending = "?", False, None
    last: WineRow | None = None
    prod_col = None
    for page in _plumber_pages(raw):
        for line in page:
            sq = _squash(line).upper()
            if sq in ("INDICE",) or re.fullmatch(r"\d{1,2}", line.strip()):
                continue
            if "GRANDIFORMATI" in sq:
                magnum = True
                continue
            m = PAC_ROW.match(line)
            prod = reg = None
            if m:
                mid = m.group("mid").strip()
                reg = next((r for r in PAC_REGIONS if mid.endswith(" " + r)), None)
                if reg:
                    prod = mid[: -len(reg)].strip()
                elif len(re.split(r"\s{2,}", mid)) >= 2:
                    prod, reg = re.split(r"\s{2,}(?=\S+$|[^\s].*$)", mid, maxsplit=1)[0], re.split(r"\s{2,}", mid)[-1]
                else:
                    m = None
            if not m:
                if last is not None and prod_col and len(line) > prod_col and not re.search(r"\s\d{2,5}\s*$", line) and line[prod_col - 1] == " " \
                        and line[prod_col:].strip() and _upper(line[prod_col:]) and line[:prod_col].rstrip() != line.rstrip():
                    last.producer = _tidy(f"{last.producer} {line[prod_col:].strip()}")
                    line = line[:prod_col]
                    if last.grapes is None:
                        last.grapes = _tidy(line) or None
                    continue
                if sq in PAC_SUB:
                    magnum = False
                    continue
                if _upper(line) and line.strip() and len(line.strip()) < 60:
                    s = "Bianchi" if sq.startswith("BIANCHI") else _sec_of(sq)
                    if s and sq in ("BOLLICINE", "BIANCHIEROSÈ", "BIANCHIEROSÉ", "ROSSI", "BIANCHI", "ROSATIEORANGE",
                                    "VINIDOLCI", "VINIDADESSERT"):
                        section, pending = s, None
                        continue
                    pending = line.strip()
                    continue
                if last is not None and last.grapes is None:
                    last.grapes = _tidy(line) or None
                continue
            name = m.group("name").strip()
            grapes = None
            if not _upper(name) and pending:
                name, grapes = pending, name
            pending = None
            prod_col = m.start("mid")
            fmt = 1500 if magnum else None
            last = _mk(venue_id, section, name, prod, line.strip(), _price(m.group("price")),
                       year=m.group("year"), region=reg.title() if reg else None, grapes=grapes, fmt=fmt)
            rows.append(last)
    return rows


# ==========================================================================
# 1565 Il Marchese (Milan): 'NAME (GRAPES) – PRODUCER (REGION)   price', extra vintages on '2015   170' lines
# ==========================================================================
PRICE_END = re.compile(r"^(?P<body>.*?\S)\s+(?:€\s*)?(?P<price>\d{1,3}(?:\.\d{3})*(?:,\d{2})?|\d{1,5})\s*(?:€)?\s*$")


def _dash_split(body: str) -> tuple[str, str | None]:
    """'WINE – PRODUCER' at the last spaced dash (en dash or hyphen)."""
    masked = re.sub(r"\([^()]*\)", lambda x: "x" * len(x.group(0)), body)
    m = list(re.finditer(r"\s[–—-]\s|^[–—-]\s", masked))
    if not m:
        return body, None
    i = m[-1]
    return body[:i.start()], body[i.end():]


def _parens(s: str) -> tuple[str, list[str]]:
    groups = re.findall(r"\(([^()]*)\)", s)
    return clean_space(re.sub(r"\([^()]*\)", " ", s)), groups


def b20_marchese_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, skip, pending, last = "?", False, "", None
    for page in _plumber_pages(raw):
        for line in page:
            t = line.strip()
            if re.fullmatch(r"(?:VINI .*|LE BOLLE|I GRANDI FORMATI)", t):
                skip = "FORMATI" in t
                section = _sec_of(t.replace("LE BOLLE", "BOLLICINE")) or section
                pending = ""
                continue
            if skip or t.startswith(("(*)", "Tutti i vini")):
                continue
            m = PRICE_END.match(line)
            if not m:
                pending = clean_space(pending + " " + t)
                continue
            body = clean_space(pending + " " + m.group("body"))
            if pending.endswith(")") and not re.search(r"\s[–—-]\s", body):
                body = f"{pending} – {m.group('body').strip()}"         # 'WINE (GRAPES)' / 'PRODUCER  40'
            pending = ""
            price = _price(m.group("price"))
            if re.fullmatch(YEAR, body) and last is not None:        # another vintage of the wine above
                rows.append(_mk(venue_id, last.section, re.sub(YEAR, "", last.wine).strip(), last.producer,
                                t, price, year=body, region=last.region, grapes=last.grapes))
                continue
            if "*" in body:
                continue                                            # marked as momentarily unavailable
            wine, prod = _dash_split(body)
            wine, g1 = _parens(wine)
            region = None
            if prod:
                prod, g2 = _parens(prod)
                region = g2[-1].title() if g2 else None
            year_m = re.search(YEAR, wine)
            last = _mk(venue_id, section, re.sub(rf"\s*{YEAR}\s*", " ", wine), prod, t, price,
                       year=year_m.group(0) if year_m else "", region=region,
                       grapes=g1[0].title() if g1 else None)
            rows.append(last)
    return rows


# ==========================================================================
# 1566 Giannino (Milan): two columns; 'Wine Producer2024   price' (regular), then 'DOC · grapes' (italic);
# region headers in a script font. Producer printed inside the name: taken from the end when known.
# ==========================================================================
def _font_lines(raw: bytes, cols: int = 1, x_tol: float = 2, y_tol: float = 2.5):
    """Pages -> columns -> lines; a line is a list of words with fontname / size (pdfplumber)."""
    import pdfplumber
    out = []
    try:
        with pdfplumber.open(io.BytesIO(raw)) as pdf:
            for pg in pdf.pages:
                words = pg.extract_words(x_tolerance=x_tol, y_tolerance=y_tol, extra_attrs=["fontname", "size"])
                n = cols
                def _starts_cell(w):
                    return not any(abs(o["top"] - w["top"]) <= y_tol and 0 <= w["x0"] - o["x1"] < 12
                                   for o in words if o is not w)
                if cols == 2 and sum(1 for w in words if pg.width * 0.45 < w["x0"] < pg.width * 0.6
                                     and re.search(r"[^\W\d]{3}", w["text"]) and _starts_cell(w)) < 4:
                    n = 1                                   # nothing starts in the right half: one column
                columns = [[] for _ in range(n)]
                for w in words:
                    columns[min(n - 1, int(w["x0"] / (pg.width / n)))].append(w)
                pcols = []
                for ws in columns:
                    lines: list[list[dict]] = []
                    for w in sorted(ws, key=lambda w: (w["top"], w["x0"])):
                        if lines and abs(lines[-1][0]["top"] - w["top"]) <= y_tol:
                            lines[-1].append(w)
                        else:
                            lines.append([w])
                    pcols.append([sorted(l, key=lambda w: w["x0"]) for l in lines])
                out.append(pcols)
    except Exception:                                   # noqa: BLE001
        return []
    return out


def b20_giannino_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section = "?"
    for page in _font_lines(raw, cols=2):
        sizes = [round(w["size"], 1) for col in page for l in col for w in l if "Regular" in w["fontname"]]
        if not sizes:
            continue
        body_size = max(set(sizes), key=sizes.count)
        head = " ".join(w["text"] for col in page for l in col for w in l if w["size"] > body_size + 0.5
                        and "Tangerine" not in w["fontname"] and "Garamond" not in w["fontname"])
        hs = _squash(head).upper()
        if "CALICE" in hs:
            continue                                    # by-the-glass page
        if hs:
            section = "Bianchi" if hs.startswith("VINIBIANCHI") else _sec_of(hs) or section
        for col in page:
            text, price, fmt = [], None, None
            for line in col:
                fonts = {("I" if "Italic" in w["fontname"] else "R") for w in line}
                lt = " ".join(w["text"] for w in line)
                if re.fullmatch(r"(\d+(?:,\d)?)\s*cl", lt):
                    fmt = round(float(lt.split()[0].replace(",", ".")) * 10)
                    continue
                if any(w["size"] > body_size + 0.6 or w["size"] < body_size - 2.5 for w in line):
                    continue                            # headers, region names, footer
                if fonts == {"I"}:
                    info = " ".join(w["text"] for w in line)
                    if text and price is not None:
                        if re.search(r"magnum|1,5\s*l", info, re.I):
                            fmt = 1500
                        if fmt == 750:
                            fmt = None
                        body = clean_space(" ".join(text))
                        m = re.search(rf"\s*({YEAR}|s\.a\.)\s*$", body, re.I)
                        year = m.group(1) if m else ""
                        name = body[:m.start()] if m else body
                        name, prod = _tail_producer(name)
                        grapes = info.split("·")[-1].strip() if "·" in info else None
                        rows.append(_mk(venue_id, section, name, prod, body, price, year=year, grapes=grapes,
                                        fmt=fmt))
                        text, price, fmt = [], None, None
                    elif text:
                        continue                        # grapes wrapped on a second line
                    continue
                words = [w["text"] for w in line]
                if re.fullmatch(r"(\d+(?:,\d)?)\s*cl", " ".join(words)):
                    fmt = round(float(words[0].replace(",", ".")) * 10)
                    continue
                if len(words) == 1 and _upper(words[0]) and _sec_of(words[0]):
                    section = _sec_of(words[0])
                    continue
                if len(words) > 1 and re.fullmatch(r"\d{2,4}", words[-1]) and not re.fullmatch(YEAR, words[-1]):
                    if price is not None and text:      # the previous wine had no grapes line
                        body = clean_space(" ".join(text))
                        m = re.search(rf"\s*({YEAR}|s\.a\.)\s*$", body, re.I)
                        name, prod = _tail_producer(body[:m.start()] if m else body)
                        rows.append(_mk(venue_id, section, name, prod, body, price, year=m.group(1) if m else ""))
                        text = []
                    price = _price(words[-1])
                    words = words[:-1]
                text += words
    return rows


# ==========================================================================
# 1563 PanEVO (Westin Palace, Milan): 'WINE, PRODUCER, REGION, 2021   price' in capitals, wrapped,
# then '(GRAPES)'. Glass pages ('Vini al Calice') skipped.
# ==========================================================================
IT_REGIONS = {"PIEMONTE", "LOMBARDIA", "VENETO", "TOSCANA", "SICILIA", "SARDEGNA", "CAMPANIA", "PUGLIA", "LAZIO",
              "MARCHE", "UMBRIA", "ABRUZZO", "MOLISE", "CALABRIA", "BASILICATA", "LIGURIA", "VALLE D’AOSTA",
              "VALLE D'AOSTA", "TRENTINO", "ALTO ADIGE", "TRENTINO ALTO ADIGE", "TRENTINO-ALTO ADIGE",
              "FRIULI VENEZIA GIULIA", "FRIULI", "EMILIA ROMAGNA", "EMILIA-ROMAGNA", "FRANCE", "FRANCIA",
              "CHAMPAGNE", "BORGOGNA", "BOURGOGNE", "BORDEAUX", "ALSACE", "ALSAZIA", "LOIRA", "LOIRE", "RHÔNE",
              "RODANO", "SPAGNA", "SPAIN", "GERMANIA", "GERMANY", "AUSTRIA", "PORTOGALLO", "PORTUGAL", "SLOVENIA",
              "USA", "CALIFORNIA", "NAPA VALLEY", "AUSTRALIA", "NEW ZEALAND", "NUOVA ZELANDA", "ARGENTINA",
              "CILE", "CHILE", "SUD AFRICA", "SOUTH AFRICA", "LIBANO", "GRECIA", "ITALIA", "ITALY", "OREGON",
              "VALTELLINA", "ALTO-ADIGE", "LANGHE", "ETNA", "BOLGHERI", "CHIANTI", "MONTALCINO"}


def _comma_fields(body: str) -> tuple[str, str | None, str | None, str]:
    """'WINE, PRODUCER, REGION, 2021' -> (wine, producer, region, '2021')."""
    body = re.sub(rf"\s+({YEAR}|SA|S\.A\.|NV)$", r", \1", body.strip().rstrip(","))
    parts = [p.strip() for p in re.split(r",\s*(?![^()]*\))", body) if p.strip()]
    year = ""
    if parts and re.fullmatch(rf"{YEAR}(?:/{YEAR})?|SA|S\.A\.|NV", parts[-1]):
        year = parts.pop()[:4]
    region = None
    while len(parts) > 2 and re.sub(r"\s*\(.*\)", "", parts[-1]).upper() in IT_REGIONS:
        region = region or parts[-1].title()
        parts.pop()
    if len(parts) == 2 and parts[-1].upper() in IT_REGIONS and region is None:
        region = parts.pop().title()
    producer = parts.pop() if len(parts) > 1 else None
    return ", ".join(parts), producer, region, year


def b20_panevo_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section = "?"
    cur: list[str] | None = None
    price = None

    def flush():
        nonlocal cur
        if cur:
            wine, prod, region, year = _comma_fields(" ".join(cur))
            wine = clean_space(wine.replace("“", "\"").replace("”", "\"")).strip()
            rows.append(_mk(venue_id, section, wine, prod, " ".join(cur), price, year=year, region=region))
        cur = None

    for page in _plumber_pages(raw):
        if any("Calice" in l for l in page[:4]):
            continue
        for line in page:
            t = clean_space(line)
            if t.startswith("(") or "⟶" in t or re.fullmatch(r"\d+\s*KM", t) or re.fullmatch(r"\d{1,2}", t):
                flush()
                continue
            m = PRICE_END.match(line)
            if m and re.fullmatch(YEAR, m.group("price")):
                m = None                                # 'PIEMONTE, 2023': the wrapped end of a wine
            if m and _upper(m.group("body")):
                flush()
                cur, price = [clean_space(m.group("body"))], _price(m.group("price"))
                continue
            if cur is not None and _upper(t):
                cur.append(t)
                continue
            flush()
            if not _upper(t):
                s2 = "Bianchi" if re.match(r"(?i)bianchi", t) else _sec_of(t)
                if s2:
                    section = "Bollicine" if re.search(r"(?i)champagne|bollicine", t) else s2
    flush()
    return rows


# ==========================================================================
# 1568 Beefbar Milano: PRODUCER line, then 'Wine ― (grapes)   2015   350'; big formats skipped (Paolo)
# ==========================================================================
BEEF_ROW = re.compile(rf"^(?P<body>\S.*?)\s+(?P<year>{YEAR}(?:\s*\(sb\.?\s*\d+\))?|S\.\s?A\.|{YEAR}(?:\s*-\s*{YEAR})+)"
                      r"\s+(?P<price>\d{2,5})\s*$")
BIG_FMT = re.compile(r"\b(?:1[,.]5|3|6|9|12|15)\s?L\b|magnum|jeroboam", re.I)


def b20_beefbar_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, producer = "?", None
    for page in _plumber_pages(raw):
        indents = [len(l) - len(l.lstrip()) for l in page if BEEF_ROW.match(l.strip())]
        ind = min(indents) if indents else None
        for line in page:
            t = clean_space(line)
            m = BEEF_ROW.match(t)
            if not m:
                if ind is None:
                    head = t.upper()
                    if "DEL MONDO" in head:
                        section = "Vini del mondo"
                    elif "CHAMPAGNE" in head or "BOLLICINE" in head:
                        section = "Bollicine"
                    elif "ROSE" in head.split():
                        section = "Rosati"
                    else:
                        section = ("Bianchi" if "BIANCHI" in head else _sec_of(head)) or section
                    continue
                if t.startswith("("):
                    if rows and rows[-1].grapes is None:
                        rows[-1].grapes = t.strip("() ")
                    continue
                if "DEL MONDO" in t.upper():
                    section = "Vini del mondo"
                    continue
                if _upper(t) and abs((len(line) - len(line.lstrip())) - ind) <= 2:
                    producer = t.title() if t.isupper() else t
                continue
            body = m.group("body")
            if BIG_FMT.search(body):
                continue
            wine, _, grapes = body.partition("―") if "―" in body else body.partition(" – ")
            year = m.group("year")
            year = re.match(rf"{YEAR}|S\.\s?A\.", year).group(0)
            rows.append(_mk(venue_id, section, wine, producer, t, _price(m.group("price")), year=year,
                            grapes=grapes.strip(" ()") or None))
    return rows


# ==========================================================================
# 1570 Da Quei Ganzi (Florence): 'Wine 2024  PRODUCER  grapes  pairing € 17' on one line.
# The producer is the run of capitals followed by the (lower-case) grapes; liquors and grappa skipped.
# ==========================================================================
GANZI_ROW = re.compile(r"^(?P<body>.+?)\s*€\s*(?P<price>\d{1,4}(?:[.,]\d{2})?)\s*(?:\((?P<fmt>\d{3})\s*ml\))?\s*$")
CAPS_TOKEN = re.compile(r"^[“\"(]?[A-ZÀ-Ý][A-ZÀ-Ý.'’&\-]+[)”\"]?(?:\(.*\))?[,]?$")
NOT_PRODUCER = re.compile(r"^(?:D\.?O\.?C\.?G?\.?|I\.?G\.?T\.?|IGP|DOP|BIO|AOC|AOP|DO|VSQ|II|III|IV|BDB)$")
PARTICLES = {"di", "del", "della", "dei", "de", "dell'", "d'", "e", "&", "al", "delle", "dal", "da"}
PRODUCER_LEAD = {"Famiglia", "La", "Il", "Le", "Lo", "I", "Cantina", "Cantine", "Tenuta", "Tenute", "Castello",
                 "Fattoria", "Podere", "Poderi", "Marchesi", "Bodegas", "Domaine", "Ch.", "Villa", "Agricola"}


def _caps(tok: str) -> bool:
    core = re.sub(r"\(.*\)$", "", tok)
    return bool(CAPS_TOKEN.match(tok)) and not NOT_PRODUCER.match(core.strip("“”\"(),")) \
        and not re.fullmatch(r"[“\"]?[A-Z]\.?[A-Z]?\.?[”\"]?", core)


def _caps_run_split(body: str) -> tuple[str, str | None, str]:
    """'Pinot grigio 2024 ST. PAULS pinot grigio Aperitivo' -> ('Pinot grigio 2024', 'ST. PAULS', 'pinot grigio …')."""
    toks = body.split()

    def caps_at(k):
        if k >= len(toks):
            return False
        if _caps(toks[k]):
            return True
        short = re.fullmatch(r"[A-ZÀ-Ý]{1,2}\.?|[A-ZÀ-Ý]'", toks[k]) and not NOT_PRODUCER.match(toks[k])
        return bool(short) and k + 1 < len(toks) and _caps(toks[k + 1])

    i = 0
    while i < len(toks):
        if caps_at(i):
            j = i
            while j + 1 < len(toks):
                n1 = toks[j + 1]
                if caps_at(j + 1) or (n1.lower() in PARTICLES and caps_at(j + 2)):
                    j += 1
                elif re.fullmatch(r"\d{2,4}", n1) and j + 2 < len(toks) and re.match(r"[a-z]", toks[j + 2]):
                    j += 1                              # 'CASINA BRIC 460', 'DELTETTO 1953'
                    break
                else:
                    break
            nxt = toks[j + 1] if j + 1 < len(toks) else ""
            if not nxt or re.match(r"^(?:\d{1,3}%)?[a-zàèéìòù(]", nxt):
                start = i
                if start > 0 and toks[start - 1] in PRODUCER_LEAD:
                    start -= 1
                elif start > 1 and toks[start - 1] in PARTICLES and toks[start - 2][:1].isupper() \
                        and toks[start - 2][-1:].isalpha():
                    start -= 2                          # 'Castello di ALBOLA', 'Feudi di SAN GREGORIO'
                return " ".join(toks[:start]), " ".join(toks[start:j + 1]), " ".join(toks[j + 1:])
            i = j + 1
        else:
            i += 1
    return body, None, ""


def b20_ganzi_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section = "?"
    for page in _plumber_pages(raw, x_tol=1.5):
        for line in page:
            t = clean_space(line)
            m = GANZI_ROW.match(t)
            if not m:
                u = t.upper()
                if re.fullmatch(r"-{20,}", t) and section == "Bianchi":
                    section = "Rossi"                   # private collection: whites, a rule, then reds
                elif "COLLEZIONE" in u:
                    section = "Bianchi"
                elif "€" not in t and re.search(r"VINI|FRIZZANTI|METODO|SPUMANT", u):
                    section = ("Bollicine" if re.search(r"SPUMANT|FRIZZANT|METODO", u) else
                               "Bianchi" if "BIANCHI" in u else "Rosati" if "ROSE" in u else
                               "Dolci" if "DESSERT" in u else _sec_of(u) or section)
                    if "FRIZZANTI" in u and "ROSSI" in u:
                        section = "Rossi frizzanti"
                continue
            body = m.group("body")
            if re.search(r"(?i)grapp|amaro|digestiv|liquor|sherry|porto\b", body):
                continue
            bio = bool(re.search(r"\(BIO\)", body))
            body = clean_space(re.sub(r"\s*\(BIO\)\s*", " ", body))
            wine, prod, rest = _caps_run_split(body)
            if bio:
                wine += " (BIO)"
            grapes = None
            if rest:
                g = re.match(r"^((?:\d{1,3}%)?[a-zàèéìòù(][^A-Z]*)", rest)
                grapes = g.group(1).strip(" ,") if g else None
            if prod and re.fullmatch(r"(?:[A-ZÀ-Ý.'’&\-]+\s?)+", prod):
                prod = prod.title()
            fmt = int(m.group("fmt")) if m.group("fmt") else None
            # legend: vintage = YEAR, disgorgement = (YEAR)
            no_disg = re.sub(r"\(\s*'?\d{2,4}(?:\s*/\s*'?\d{2,4})?\s*\)", " ", wine)
            year_m = re.search(rf"(?<![\d'])({YEAR})(?![\d])", no_disg) or re.search(r"'(\d{2})\b", no_disg)
            if year_m and len(year_m.group(1)) == 2:
                year_m = re.match(r"(.*)", f"20{year_m.group(1)}")
            name = re.sub(r"\(\s*'?\d{2,4}(?:\s*/\s*'?\d{2,4})?\s*\)", " ", wine)
            name = re.sub(rf"\s*(?:{YEAR}(?:/{YEAR}|/\d{{2}})?|'\d{{2}}(?:/(?:'\d{{2}})?)?)(?=\s|$)", " ", name)
            rows.append(_mk(venue_id, section, name, prod, t, _price(m.group("price")),
                            year=year_m.group(1) if year_m else "", grapes=grapes, fmt=fmt))
    return rows


# ==========================================================================
# 1580 La Bottega di Parigi (Florence): two PDFs (reds; sparkling + whites), 'Wine 2019 Producer   39,00'
# ==========================================================================
BDP_ROW = re.compile(r"^(?P<body>\S.*?)\s*(?P<price>\d{1,4}[,.]\d{2})\s*$")
BDP_FIX = [(re.compile(r"(?<![\w-])omas\b"), "Thomas"), (re.compile(r"-\s*ibaut\b"), "-Thibaut")]   # lost 'Th' ligature


def b20_bottegaparigi_pdfs(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    for blob in _pdf_raws(raw):
        section, fmt, pending = "?", None, ""
        lines = []
        for page in _plumber_pages(blob):
            for line in page:
                t = clean_space(line)
                for rx, rep in BDP_FIX:
                    t = rx.sub(rep, t)
                # two wines merged on one line: 'Fixin V.V. 2021 Dominique Laurent 72.00 Nuits … 140,00'
                lines += [x.strip() for x in re.split(r"(?<=\d[,.]\d\d)\s+(?=\D)", t) if x.strip()]
        for t in lines:
            if re.fullmatch(r"\d{1,2}", t):
                continue
            m = BDP_ROW.match(t)
            if m is None and re.fullmatch(r"\d{1,4},\d{2}", t) and pending:
                body, price = pending, t
            elif m:
                body, price = clean_space(pending + " " + m.group("body")), m.group("price")
            else:
                if re.search(YEAR, t):
                    pending = t                 # wine wrapped before its price
                    continue
                pending = ""
                if re.fullmatch(r"(?i)magnum", t):
                    fmt = 1500
                elif re.fullmatch(r"(?i)spumanti|champagne", t):
                    section, fmt = "Bollicine", None
                elif re.fullmatch(r"(?i)(?:vin[oi] )?bianch?[oi]", t):
                    section = "Bianchi"
                    fmt = None if t.lower().startswith("vin") else fmt
                elif re.fullmatch(r"(?i)(?:vini )?rossi", t):
                    section = "Rossi"
                    fmt = None if t.lower().startswith("vin") else fmt
                continue
            pending = ""
            y = re.search(rf"\s({YEAR}|00\d{{2}})(?:\s|$)", " " + body + " ")
            if y:
                i = body.find(y.group(1))
                wine, prod = body[:i], body[i + len(y.group(1)):]
                year = y.group(1) if not y.group(1).startswith("00") else ""
                if not prod.strip():
                    wine, prod = _tail_producer(wine)
                elif len(prod.split()) == 1 and _is_wine_word(prod.strip()):
                    wine, prod = _tail_producer(wine + " " + prod)
            else:
                wine, prod = _tail_producer(body)
                year = ""
            q = re.match(r'^\s*([“"][^”"]+[”"])\s*-?\s*(.*)$', prod or "")
            if q:
                wine, prod = f"{wine} {q.group(1)}", q.group(2) or None
            p = _price(price.replace(".", ","))
            sec = "Bollicine" if fmt and re.match(r"(?i)champagne|brut", wine) else section
            rows.append(_mk(venue_id, sec, wine, prod, t, p if p and p >= 10 else None, year=year, fmt=fmt))
    return rows


# ==========================================================================
# 1583 Angel Roofbar (Florence): 'Name   13 | 45 [| 110 Magnum]' (glass | bottle), grapes, 'Producer | Region'
# ==========================================================================
ANGEL_ROW = re.compile(r"^(?P<name>\S.*?)\s+(?P<prices>\d{2,4}(?:\s*\|\s*\d{2,4})*)(?P<mag>\s*Magnum)?\s*$", re.I)
ANGEL_CONT = re.compile(rf"DOC|AOC|AOP|IGT|\bCru\b|Vintage|Riserva|Ros[ée]|{YEAR}|[\"“]", re.I)


def b20_angel_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section = "?"
    cur = None                                          # [name, bottle, magnum, grapes]
    state = "out"

    def flush(prod_line: str | None):
        if cur and cur[1] is not None and not re.match(r"[IVX]+\.?\s", cur[0]):   # not the index page
            prod, region = (None, None)
            if prod_line:
                prod, _, region = prod_line.partition("|")
            name = clean_space(cur[0])
            rows.append(_mk(venue_id, section, name, _tidy(prod) or None, name, cur[1], year="",
                            grapes=cur[3], region=_tidy(region) or None))
            if cur[2]:
                rows.append(_mk(venue_id, section, name, _tidy(prod) or None, name, cur[2], year="",
                                grapes=cur[3], region=_tidy(region) or None, fmt=1500))

    for page in _plumber_pages(raw):
        for line in page:
            t = clean_space(line)
            sq = _squash(t).upper()
            if re.fullmatch(r"\d{1,2}", t):
                continue
            if _upper(t) and len(sq) < 30 and not re.search(r"\d", t):
                for key, sec in (("SPARKLING", "Bollicine"), ("CHAMPAGNE", "Bollicine"), ("WHITE", "Bianchi"),
                                 ("RED", "Rossi"), ("ROSE", "Rosati"), ("SWEET", "Dolci")):
                    if key in sq:
                        section = sec
                        break
                continue
            m = ANGEL_ROW.match(t)
            if m and not (re.fullmatch(YEAR, m.group("prices")) and "|" not in m.group("prices")):
                if state == "in":
                    flush(None)
                nums = [float(x) for x in re.findall(r"\d+", m.group("prices"))]
                magnum = nums.pop() if m.group("mag") else None
                bottle = nums[-1] if nums and (len(nums) == 1 or nums[-1] > nums[0]) else None
                cur, state = [m.group("name"), bottle, magnum, None], "in"
                continue
            if state != "in":
                continue
            if "|" in t:
                flush(t)
                cur, state = None, "out"
            elif re.match(r"\d{1,3}\s?%", t):
                cur[3] = (cur[3] + " " + t) if cur[3] else t
            elif cur[3] is None and ANGEL_CONT.search(t):
                cur[0] += " " + t
    if state == "in":
        flush(None)
    return rows


# ==========================================================================
# 1584 Crudi e Bollicine San Lorenzo (Florence): '. Wine Docg – grapes, Producer (FI)   price', wrapped;
# wine pages only (from the first BOLLICINE header to the cocktail list)
# ==========================================================================
GRAPE_RX = re.compile(r"(?i)\b(?:sangiovese|canaiolo|merlot|cabernet|syrah|trebbiano|malvasia|colorino|mammolo|"
                      r"chardonnay|pinot|nebbiolo|corvin|rondinella|molinara|sagrantino|aglianico|primitivo|"
                      r"vermentino|alicante|petit verdot|nerello|sauvignon|riesling|glera|ciliegiolo|vernaccia)")


def _crudi_parse(text: str) -> tuple[str, str | None, str | None]:
    text = clean_space(text)
    text = re.sub(r"\s*\((?:[A-Z]{2}|F)\)\s*$", "", text)
    house = re.search(r"(?:^|[–\-,]|\bda)\s*([A-Z][^,–\-]*?)\s+PER\s+“?La Prosciutteria”?", text)
    if house or re.search(r"(?i)prodotto per", text):
        cut = re.split(r"\s[-–]\s|,\s", text, maxsplit=1)
        prod = house.group(1).strip() if house and house.start(1) > 0 else None
        if house and house.start(1) == 0:
            cut = [text[:house.end(1)], ""]
        if prod and prod.lower().startswith("prodotto"):
            prod = None
        da = re.search(r"\bda\s+([A-Z][^,]*?)(?:\s+[A-Z]\.\s.*)?$", text)
        if prod is None and da:
            prod = da.group(1)
        rest = cut[1] if len(cut) > 1 else ""
        grapes = re.sub(r"(?i)prodotto per.*|.*PER\s+“?La Prosciutteria”?[,\s–-]*", "", rest).strip(" ,–-")
        return cut[0], prod, grapes if grapes and GRAPE_RX.search(grapes) else None
    seps = list(re.finditer(r",\s|\s[-–]\s", text))
    if not seps:
        return text, None, None
    first, last = seps[0], seps[-1]
    wine = text[:first.start()]
    prod = text[last.end():].strip()
    grapes = text[first.end():last.start()].strip() if last is not first else None
    if re.search(r"%|mesi|\bm\.|barrique|affinat|in purezza|in rosa|altre uve|vitigni|^[a-z]", prod) \
            or _is_wine_word(prod.split()[0]) or GRAPE_RX.match(prod):
        grapes, prod = (grapes + ", " + prod) if grapes else prod, None
    return wine, prod, grapes


def b20_crudi_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    entries: list[list] = []                           # [section, text, price]
    section, on, stash = "?", False, None
    for page in _plumber_pages(raw):
        for line in page:
            t = clean_space(line)
            u = t.upper()
            if "COCKTAIL" in u or "AL CALICE" in u or "BIRRE" in u:
                on = False
                continue
            if "BOLLICINE" in u and "|" in t:
                on = True
            if not on or "SAN LORENZO" in u:
                continue
            if re.fullmatch(r"\d{1,3}", t):
                stash = float(t)
                continue
            if "|" in t or re.fullmatch(r"[A-Z ]{6,}", t):
                if "BOLLICINE" in u or "METODO" in u:
                    section = "Bollicine"
                elif "BIANCHI" in u:
                    section = "Bianchi"
                elif "ROSSI" in u:
                    section = "Rossi"
                continue
            m = re.match(r"^(?P<body>.*?)\s+(?P<price>\d{1,3})$", t)
            body, price = (m.group("body"), float(m.group("price"))) if m else (t, None)
            if t.startswith(". "):
                entries.append([section, body[2:], price])
                if price is None and stash is not None:
                    entries[-1][2], stash = stash, None
            elif entries:
                prev = entries[-1][1]
                glue = ", " if body[:1].isupper() and not re.search(r"(?:,|\be|\bper|\bdi|–|-)\s*$", prev) else " "
                entries[-1][1] = prev + glue + body
                if entries[-1][2] is None and price is not None:
                    entries[-1][2] = price
    rows = []
    for sec, text, price in entries:
        fmt = 1500 if re.search(r"MAGNUM|1,5\s?L", text, re.I) else None
        text = re.sub(r"\s*MAGNUM\s*1,5\s?L", "", text, flags=re.I)
        wine, prod, grapes = _crudi_parse(text)
        if re.match(r"(?i)ros[ée]\b", wine) and sec == "Bianchi":
            sec = "Rosati"
        rows.append(_mk(venue_id, sec, wine, prod, text, price, year="", grapes=grapes, fmt=fmt))
    return rows


# ==========================================================================
# 1613 Monastero di Cortona: word columns 'vintage | wine | producer | € price' (pdfplumber positions);
# the producer column starts at a fixed x on each page. Glass pages skipped.
# ==========================================================================
def _page_words(raw: bytes, x_tol: float = 2):
    import pdfplumber
    try:
        with pdfplumber.open(io.BytesIO(raw)) as pdf:
            for pg in pdf.pages:
                yield pg.width, pg.extract_words(x_tolerance=x_tol, extra_attrs=["fontname", "size"])
    except Exception:                                   # noqa: BLE001
        return


def _word_lines(words: list[dict], y_tol: float = 3) -> list[list[dict]]:
    lines: list[list[dict]] = []
    for w in sorted(words, key=lambda w: (round(w["top"]), w["x0"])):
        if lines and abs(lines[-1][0]["top"] - w["top"]) <= y_tol:
            lines[-1].append(w)
        else:
            lines.append([w])
    return [sorted(l, key=lambda w: w["x0"]) for l in lines]


MAGNUM_RX = re.compile(r"\s*\b(?:Magnum|Magn\.)\s*1[.,]5\s*l\b", re.I)


def b20_monastero_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    from collections import Counter
    rows: list[WineRow] = []
    section = "?"
    for width, words in _page_words(raw):
        lines = _word_lines(words)
        text = " ".join(w["text"] for w in words)
        if re.search(r"(?i)selezione al calice|by the glass|\b150 ml\b", text):
            continue
        entries = []
        for l in lines:
            if re.fullmatch(rf"{YEAR}|NV", l[0]["text"]) and l[0]["x0"] < width * 0.2 and any("€" in w["text"] for w in l):
                entries.append(l)
        if not entries:
            for l in lines:
                if any("Bold" in w["fontname"] for w in l):
                    section = _sec_of(" ".join(w["text"] for w in l)) or section
            continue
        name_x = Counter(round(l[1]["x0"]) for l in entries if len(l) > 1).most_common(1)[0][0]
        gaps = Counter()
        for l in entries:
            for a, b in zip(l[1:], l[2:]):
                if b["x0"] - a["x1"] > 6 and "€" not in b["text"] and b["x0"] > name_x + 60:
                    gaps[round(b["x0"] / 3)] += 1
        prod_x = gaps.most_common(1)[0][0] * 3 if gaps else None
        last = None
        for l in lines:
            lt = " ".join(w["text"] for w in l)
            if any("Bold" in w["fontname"] for w in l):
                if "|" in lt or len(lt) < 60:
                    hs = lt.split("|")[0]
                    sec = "Bianchi" if re.match(r"(?i)bianch", hs) else _sec_of(hs)
                    if re.search(r"(?i)champagne|spumant|sparkling", hs):
                        sec = "Bollicine"
                    if sec:
                        section = sec
                last = None
                continue
            if l in entries:
                euro = next(i for i, w in enumerate(l) if "€" in w["text"])
                price_txt = "".join(w["text"] for w in l[euro:euro + 2]).replace("€", "")
                body = l[1:euro]
                if prod_x is not None:
                    pi = next((i for i, w in enumerate(body) if abs(w["x0"] - prod_x) <= 4), None)
                else:
                    pi = None
                name = " ".join(w["text"] for w in (body[:pi] if pi is not None else body))
                prod = " ".join(w["text"] for w in body[pi:]) if pi is not None else None
                fmt = None
                if MAGNUM_RX.search(name + " " + (prod or "")):
                    fmt = 1500
                    name, prod = MAGNUM_RX.sub("", name), MAGNUM_RX.sub("", prod or "") or None
                if prod is None:
                    name, prod = _tail_producer(name)
                if section in ("Bollicine", "Rosati") and prod and re.fullmatch(r"(?i)(?:extra |ultra )?brut(?: nature)?|"
                                                                     r"pas dos[ée]|dosage z[ée]ro|demi[- ]sec", prod):
                    house, _, cuvee = name.partition(",")
                    name, prod = clean_space(f"{cuvee} {prod}") if cuvee else prod, house
                    if section == "Rosati":
                        name = f"Rosé {name}"
                y = l[0]["text"]
                sec_row = "Bollicine" if section == "Rosati" and re.search(r"(?i)\bbrut\b|extra brut", name) else section
                last = _mk(venue_id, sec_row, name, prod, lt, _price(re.sub(r"[^\d.,]", "", price_txt)),
                           year=y, fmt=fmt)
                rows.append(last)
                continue
            if last is not None and abs(l[0]["x0"] - name_x) <= 6 and len(lt) < 60 and \
                    re.search(r"\b(?:DOCG?|IGT|AOC|DOP|IGP|Riserva|Superiore|Metodo|GC|1er)\b", lt):
                last.wine = _tidy(f"{last.wine}, {lt}") if not last.wine.endswith(",") else _tidy(f"{last.wine} {lt}")
            else:
                last = None
    return rows


# ==========================================================================
# 1616 Fuorirotta (Riomaggiore): 'Producer' / 'Wine   2022 13,0%  46,00 €' / 'grapes'; '2019 13,5% 90,00 €' alone
# is one more vintage of the wine above
# ==========================================================================
FUORI_ROW = re.compile(rf"^(?P<name>.*?)\s*(?P<year>{YEAR})?\s+(?P<abv>\d{{1,2}},\d)%\s+(?P<price>\d{{1,4}},\d{{2}})\s*€$")


def b20_fuorirotta_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, prev, last = "?", None, None
    for page in _plumber_pages(raw):
        for line in page:
            t = clean_space(line)
            m = FUORI_ROW.match(t)
            if not m:
                if " / " in t or "/" in t and len(t) < 40 and re.search(r"(?i)meditazione", t):
                    head = t.split("/")[0]
                    section = ("Dolci" if re.search(r"(?i)meditazione", head) else
                               "Bianchi" if re.match(r"(?i)bianchi", head) else _sec_of(head) or section)
                    prev = None
                    continue
                prev = t
                continue
            if not m.group("name"):
                if last is not None and m.group("year"):
                    rows.append(_mk(venue_id, last.section, last.wine, last.producer, t,
                                    _price(m.group("price")), year=m.group("year"), grapes=last.grapes))
                prev = None
                continue
            prod = prev if prev and len(prev) < 45 and not re.search(r"[.;:]$|^\d|^[a-z]", prev) else None
            last = _mk(venue_id, section, m.group("name"), prod, t, _price(m.group("price")),
                       year=m.group("year") or "")
            rows.append(last)
            prev = None                                 # the next line is the grapes
    return rows


# ==========================================================================
# 1636 Villa Giulia (Gargnano): word columns 'vintage | wine | producer | price', grapes below;
# region / type headers in capitals; glass page and alcohol-free wines skipped, magnums kept as 1500 ml
# ==========================================================================
def b20_villagiulia_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    from collections import Counter
    rows: list[WineRow] = []
    section, fmt, skip = "?", None, False
    for width, words in _page_words(raw):
        lines = _word_lines(words)
        page_text = _squash(" ".join(w["text"] for w in words)).upper()
        if "ABICCHIERE" in page_text:
            continue
        def is_entry(l):
            return len(l) > 2 and re.fullmatch(r"\d{2,5}", l[-1]["text"]) and l[-1]["x0"] > width * 0.6
        entries = [l for l in lines if is_entry(l)]
        name_x = None
        if entries:
            xs = [round(l[1]["x0"]) if re.fullmatch(rf"{YEAR}|S\.A\.", l[0]["text"]) else round(l[0]["x0"])
                  for l in entries]
            name_x = Counter(xs).most_common(1)[0][0]
        gaps = Counter()
        for l in entries:
            for a, b in zip(l, l[1:-1]):
                if b["x0"] - a["x1"] > 8 and name_x and b["x0"] > name_x + 80:
                    gaps[round(b["x0"] / 3)] += 1
        prod_x = gaps.most_common(1)[0][0] * 3 if gaps else None
        for l in lines:
            lt = " ".join(w["text"] for w in l)
            if not is_entry(l):
                if _upper(lt) and not re.search(r"\d", lt):
                    sq = _squash(lt).upper()
                    skip = "ALCOHOLFREE" in sq or "ANALCOL" in sq
                    if sq == "MAGNUM":
                        fmt = 1500
                    elif sq in ("BOLLICINE", "CHAMPAGNE", "VINIBIANCHI", "BIANCHI", "VINIROSSI", "ROSSI",
                                "VINIROSATI", "ROSATI", "VINIDOLCI", "DOLCI", "VINIDADESSERT", "PASSITI"):
                        fmt = None
                        section = "Bianchi" if "BIANCHI" in sq else _sec_of(sq) or section
                    elif "CHAMPAGNE" in sq or "FRANCIACORTA" in sq or "ALTALANGA" in sq or "TRENTODOC" in sq:
                        section = "Bollicine"
                continue
            if skip:
                continue
            ws = l[:-1]
            year = ""
            if re.fullmatch(rf"{YEAR}|S\.A\.", ws[0]["text"]):
                year, ws = ws[0]["text"], ws[1:]
            pi = next((i for i, w in enumerate(ws) if prod_x and abs(w["x0"] - prod_x) <= 4), None)
            name = " ".join(w["text"] for w in (ws[:pi] if pi else ws))
            prod = " ".join(w["text"] for w in ws[pi:]) if pi else None
            if prod is None:
                name, prod = _tail_producer(name)
            name = re.sub(r"\s*\b(?:Bio and Biodynamic|Bio|Biodynamic|Orange)?\s*(?:Bio\s+)?(?:Orange\s+)?Wine\b", "",
                          name).strip()
            rows.append(_mk(venue_id, section, name, prod, lt, _price(l[-1]["text"]), year=year, fmt=fmt))
    return rows


# ==========================================================================
# 1615 Mater (Poppi): 'NAME (capitals)   Producer   2021  58', grapes below, 'BASE: … DEG: …' lines;
# from BOLLICINE to VINI AL CALICE (beers before, glasses after)
# ==========================================================================
MATER_ROW = re.compile(rf"^(?P<ind>\s*)(?P<name>[^a-z]*?[A-ZÀ-Ý0-9][^a-z]*?)?\s{{2,}}(?P<prod>\S.*?)"
                       rf"(?:\s+(?P<year>{YEAR}|NV|SA))?\s+(?P<price>\d{{2,4}})\s*$")


def b20_mater_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, on = "?", False
    pend: dict | None = None                       # the wine being read: its name may continue below

    def flush():
        nonlocal pend
        if pend and pend["name"]:
            rows.append(_mk(venue_id, pend["section"], pend["name"], pend["prod"], pend["raw"], pend["price"],
                            year=pend["year"] or ""))
        pend = None

    for page in _plumber_pages(raw):
        for line in page:
            t = clean_space(line)
            sq = _squash(t).upper()
            if sq in ("BOLLICINE", "CHAMPAGNE", "VINIBIANCHI", "VINIROSATI") or sq.startswith("VINIROSSI") \
                    or sq in ("TOSCANAVINTAGE", "UNIVERSOPINOTNERO"):
                flush()
                on = True
                section = ("Bollicine" if sq in ("BOLLICINE", "CHAMPAGNE") else "Bianchi" if "BIANCHI" in sq else
                           "Rosati" if "ROSATI" in sq else "Rossi")
                continue
            if "VINIALCALICE" in sq:
                flush()
                on = False
            if not on:
                continue
            m = MATER_ROW.match(line)
            if m and len(m.group("prod")) < 45 and not re.search(r"%|BASE:|DEG:", t):
                flush()
                name = clean_space(m.group("name") or "")
                ptoks = m.group("prod").split()
                while len(ptoks) > 1 and _upper(ptoks[0]) and len(ptoks[0]) > 2 and not _upper(" ".join(ptoks[1:])):
                    name = f"{name} {ptoks.pop(0)}".strip()          # 'WEHLENER  SONNENHUR SPATLESE  Kerpen'
                pend = {"section": section, "name": name, "prod": " ".join(ptoks), "year": m.group("year"),
                        "price": _price(m.group("price")), "raw": t}
                continue
            if pend is None:
                continue
            if _upper(t) and not re.search(r"%|BASE:|DEG:", t) and len(t) < 50:
                indent = len(line) - len(line.lstrip())
                if indent > 30 and pend["prod"]:
                    pend["prod"] += " " + t                     # producer wrapped in its column
                else:
                    pend["name"] = clean_space(f"{pend['name']} {t}")
                continue
            if re.search(r"%", t):
                flush()
    flush()
    return rows


# ==========================================================================
# 1585 Lungarno 23 and 1639 Il Pelagone: 'Wine [-] Producer 2022 € 48,00' (the price may sit alone on
# the next line), grapes or tasting notes below. Producer after ' - ', after the vintage, or a known
# producer ending the name.
# ==========================================================================
EURO_END = re.compile(r"€\s*(\d{1,3}(?:\.\d{3})*(?:[.,]\d{2})?)\s*$")
EURO_ONLY = re.compile(r"^\s*€\s*\d{1,3}(?:\.\d{3})*(?:[.,]\d{2})?\s*$")
EURO_FMT = [(re.compile(r"(?i)\[?\bmathusalem\b[^\]]*\]?|\b6\s*lt\b"), 6000),
            (re.compile(r"(?i)\[?\bjeroboam\b[^\]]*\]?|\b3\s*lt\b"), 3000),
            (re.compile(r"(?i)\[?\bmagnum\b[^\]]*\]?|\b1[.,]5\s*lt?\b"), 1500),
            (re.compile(r"(?i)\b0[.,]375(?:\s*lt?)?\b|\bmezza bottiglia\b"), 375)]


def _euro_entry(text: str) -> tuple[str, str | None, str]:
    """'Fonterutoli - Marchesi Mazzei 2023' -> (wine, producer, year)."""
    text = re.sub(r"\s*\(?\b(?:Distr\.|Marchesi\s+Antinori\)|Marchesi\s+Frescobaldi\))[^()]*\)?\s*$", "", text)
    text = re.sub(r"\s*\([^()]*\)?\s*$", "", text) if text.count("(") > text.count(")") else text
    text = re.sub(r"\s*\[[^\]]*\]", "", text)
    ys = list(re.finditer(rf"(?<![\d,.]){YEAR}(?![\d,.%])", text))
    year = ys[-1].group(0) if ys else ""
    body = text
    after = None
    if ys:
        m = ys[-1]
        tail = text[m.end():].strip(" -–")
        if tail and not re.match(r"(?i)^(?:-?\s*)?(?:umbria|toscana)\b.*\b(?:igt|doc)\b", tail) and len(tail.split()) <= 6:
            after = tail
        body = (text[:m.start()] + (" " + tail if after is None and tail else "")).strip(" -–")
    body = re.sub(r"(?i)\bselezionat[oa] da\b", "", body)
    if after:
        return _tidy(body.strip(" -–")), _tidy(after), year
    q = re.match(r'^(.*["”])\s+([A-Z][^"”]*)$', body)
    if q and len(q.group(2).split()) <= 5 and not re.search(r"\b(?:DOCG?|IGT|DOP|Brut)\b", q.group(2)):
        return _tidy(q.group(1)), _tidy(q.group(2)), year
    if re.search(r"\s[-–]\s?|\s?[-–]\s(?=[A-Z])", body):
        left, _, right = re.split(r"(\s[-–]\s?|\s?[-–]\s(?=[A-Z]))", body, maxsplit=1)
        right = right.strip()
        if right and len(right.split()) <= 6:
            den = re.search(r"\s+(?:Umbria|Toscana|Bolgheri)\s+(?:IGT|DOC)\s*$", right)
            if den:
                left, right = f"{left}{den.group(0)}", right[:den.start()]
            if re.search(r"\b(?:DOCG?|IGT)\b", right) and not re.search(r"\b(?:DOCG?|IGT)\b", left):
                left, right = right, left                     # 'Lungarno 23 - Chianti Colli Senesi DOCG'
            return _tidy(left), _tidy(right), year
    wine, prod = _tail_producer(body)
    return wine, prod, year


def b20_euro_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, fmt_sec, on = "?", None, True
    for page in _plumber_pages(raw):
        if any(re.search(r"(?i)\bcalici\b|by the glass", l) for l in page[:2]):
            continue
        base = min((len(l) - len(l.lstrip()) for l in page if EURO_END.search(l) and not EURO_ONLY.match(l)),
                   default=0)
        prev = None
        for i, line in enumerate(page):
            t = clean_space(line)
            indent = len(line) - len(line.lstrip())
            if EURO_ONLY.match(line):
                if prev:
                    m = EURO_END.search(t)
                    _euro_add(rows, venue_id, section, fmt_sec, prev, _price(m.group(1)))
                prev = None
                continue
            m = EURO_END.search(t)
            if m and indent <= base + 3:
                head = t[:m.start()].strip()
                if re.search(r"1/8\s*lt|\bcalice\b", head, re.I):
                    continue
                nxt = page[i + 1] if i + 1 < len(page) else ""
                nxt2 = page[i + 2] if i + 2 < len(page) else ""
                if nxt and "·" not in nxt and "€" not in nxt and "·" in nxt2 and \
                        len(nxt) - len(nxt.lstrip()) <= base + 1:
                    head = f"{head} {clean_space(nxt)}"         # wrapped entry: 'Rocca di' / 'Frassinello 2021'
                if on:
                    _euro_add(rows, venue_id, section, fmt_sec, head, _price(m.group(1)))
                prev = None
                continue
            if "·" in t or indent > base + 3 and prev is None:
                if rows and indent <= base + 3 + 2 and re.fullmatch(r"[A-Z][\w'’ ]*\)", t):
                    pass
                prev = None
                hs = _squash(t).upper()
                if "·" in t and re.match(r"(?:VINI|BOLLICINE)", hs):
                    on = "CASA" not in hs
                    section = ("Bollicine" if "BOLLICINE" in hs else "Bianchi" if "BIANCHI" in hs else
                               "Rosati" if "ROSATI" in hs else "Rossi" if "ROSSI" in hs else
                               "Dolci" if "DOLCI" in hs or "DESSERT" in hs else section)
                    fmt_sec = None
                    continue
            hs = _squash(t).upper()
            if len(t) < 30 and not re.search(r"\d", t):
                key = {"VINIROSSI": "Rossi", "VINIBIANCHI": "Bianchi", "ROSE'": "Rosati", "ROSÈ": "Rosati",
                       "ROSE": "Rosati", "BOLLICINE": "Bollicine", "CHAMPAGNE": "Bollicine",
                       "VINIDOLCI": "Dolci", "PASSITI": "Dolci", "IMAGNUM": "Rossi"}.get(hs)
                if key:
                    if hs == "IMAGNUM":
                        section, fmt_sec = "Rossi", 1500
                    else:
                        section, fmt_sec = key, None
                    on = True
                    prev = None
                    continue
                if "MEZZEBOTTIGLIE" in hs:
                    section, fmt_sec, prev = "Rossi", 375, None
                    continue
                if re.search(r"COCKTAIL|DISTILLAT|GRAPPA|BIRR|LIQUOR|AMARI", hs):
                    on, prev = False, None
                    continue
            prev = t if on and indent <= base + 3 and not "·" in t else None
    return rows


def _euro_add(rows, venue_id, section, fmt_sec, head, price):
    fmt = fmt_sec
    for rx, size in EURO_FMT:
        if rx.search(head):
            fmt, head = size, rx.sub(" ", head)
    head = clean_space(head)
    wine, prod, year = _euro_entry(head)
    if not wine or _skip(wine):
        return
    sec = "Bollicine" if section != "Bollicine" and re.search(r"(?i)\b(?:brut|franciacorta|champagne|prosecco)\b",
                                                              wine) else section
    if fmt == 375 and sec == "Rossi" and re.search(r"(?i)\bbianco\b", wine):
        sec = "Bianchi"
    rows.append(_mk(venue_id, sec, wine, prod, head, price, year=year, fmt=fmt))


def _head_producer(text: str) -> tuple[str, str | None]:
    """'Frescobaldi Tenuta Calimaia' -> ('Tenuta Calimaia', 'Frescobaldi'): the longest known producer
    (dovino/producers.json) that starts the name."""
    toks = text.split()
    table = _producers._table()
    for k in range(min(5, len(toks) - 1), 0, -1):
        part = toks[:k]
        key = _producers._n(" ".join(part))
        if key in table and (k > 1 or (len(key) >= 4 and not _is_wine_word(part[0])
                                       and key not in _producers.GENERIC and part[0][:1].isupper())):
            return _tidy(" ".join(toks[k:])), table[key]
    return text, None


# ==========================================================================
# 1574 Il Volo (Firenze): 'Producer ‘Wine’ 2022' per line, grapes in brackets below, few prices;
# headers in capitals (denominations); the glass page ends the list
# ==========================================================================
def b20_ilvolo_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, hdr, was_hdr = "Rossi", "", False
    for page in _plumber_pages(raw):
        for line in page:
            t = clean_space(line)
            if t.startswith("(") or not t:
                continue
            sq = _squash(t).upper()
            if _upper(t) and not re.search(r"\d", t):
                if "CALICE" in sq:
                    return rows
                hdr = hdr + sq if was_hdr else sq
                was_hdr = True
                section = ("Bollicine" if "CHAMPAGNE" in hdr or "PROSECCO" in hdr else
                           "Bianchi" if "BIANCHI" in sq else "Rosati" if "ROS" in sq and "ROSSO" not in sq else section)
                continue
            was_hdr = False
            if len(t) > 90 or len(t.split()) < 2:
                continue
            m = re.search(r"€\s*(\d+(?:[.,]\d{2})?)\s*$", t)
            price = _price(m.group(1)) if m else None
            body = t[:m.start()].strip() if m else t
            if rows and rows[-1].raw.rstrip().endswith(("’", "'")) and not m and re.match(r"^[A-Z][a-z]+ \w+ DOCG?", body):
                rows[-1] = _mk(venue_id, rows[-1].section, f"{rows[-1].wine} {re.sub(YEAR, '', body)}",
                               rows[-1].producer, rows[-1].raw + " " + body, rows[-1].price_bottle,
                               year=(re.search(YEAR, body).group(0) if re.search(YEAR, body) else ""))
                continue
            yr = re.search(rf"\s({YEAR})\s*$", body)
            year = yr.group(1) if yr else ""
            if yr:
                body = body[:yr.start()]
            q = re.match(r"^(.*?)\s*[‘'](.+?)\s*[’']\s*(.*)$", body)
            if q and q.group(1):
                prod, wine = q.group(1), clean_space(f"{q.group(2)} {q.group(3)}")
            else:
                wine, prod = _head_producer(body)
                if prod is None and re.match(r"(?:BRUNELLO|ROSSODI)", hdr):
                    wine = "Brunello di Montalcino" if hdr.startswith("BRUNELLO") else "Rosso di Montalcino"
                    prod = _tidy(re.sub(r"(?i)\s*rosso di montalcino\s*$", "", body))
            rows.append(_mk(venue_id, section, wine, prod, t, price, year=year))
    return rows


# ==========================================================================
# 1573 Zà Zà (Firenze): wines inside the food menu PDF, two columns, no prices or vintages:
# '-VINI ROSSI-' blocks of 'Wine Producer' lines; drinks, spirits and house carafes skipped
# ==========================================================================
def b20_zaza_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    for width, words in _page_words(raw):
        text = " ".join(w["text"] for w in words)
        if not re.search(r"-VINI\s+(?:ROSSI|BIANCHI)-", text):
            continue
        mid = width / 2
        first = None
        for col in (lambda w: w["x0"] < mid - 10, lambda w: w["x0"] >= mid - 10):
            lines = [" ".join(w["text"] for w in l) for l in _word_lines([w for w in words if col(w)])]
            section, items = first, []                  # the right column goes on with the left one's wines
            for t in lines:
                t = clean_space(t)
                h = re.fullmatch(r"-\s*([A-ZÀ-Ý’' ]+?)\s*-", t)
                if h:
                    sq = _squash(h.group(1)).upper()
                    section = ("Rossi" if sq == "VINIROSSI" else "Bianchi" if sq == "VINIBIANCHI" else
                               "Rosati" if sq.startswith("VINIROS") else "Bollicine" if sq in ("CHAMPAGNE",
                               "SPUMANTIEVINIDOLCI") else None)
                    first = first or section
                    continue
                if section is None or re.search(r"(?i)bicchiere|^cl \d|dove segnalato|trattoria zà|mercato centrale", t):
                    continue
                if items and (t.startswith("-") or items[-1][1].endswith("-")):
                    items[-1] = (items[-1][0], clean_space(f"{items[-1][1].rstrip(' -')} {t.lstrip('- ')}"))
                    continue
                items.append((section, t))
            for sec, t in items:
                if re.search(r"(?i)\bdella casa\b|di fattoria$|spritz", t):
                    continue
                if sec == "Bollicine" and re.search(r"(?i)moscato|passito|sauternes|liquoroso", t):
                    sec = "Dolci"
                t = re.sub(r"(?i)\s+(?:cantina|cantine)\s+", " ", t)
                t = re.sub(r"\s+(?:Gaiole in Chianti|Gaiaoli in Chianti|Castellina in Chianti|San Casciano Val di Pesa|"
                           r"Castagneto Carducci|Serralunga d’Alba|Bibbona|Montalcino|Rufina|Fiesole)$", "", t)
                wine, prod = _tail_producer(t)
                rows.append(_mk(venue_id, sec, wine, prod, t, None, year=""))
    return rows


# ==========================================================================
# HTML text runs 'Wine' / '28€' / 'Producer' (1559 Monzù Bistrot); headers in between; beers end it
# ==========================================================================
PRICE_LINE = re.compile(r"^(?:€\s*)?(\d{1,4}(?:[.,]\d{1,2})?)\s*(?:€|euro)?$", re.I)


def b20_triplet_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    idx = [i for i, l in enumerate(lines) if PRICE_LINE.match(l) and "€" in l]
    rows: list[WineRow] = []
    section = "?"
    for n, i in enumerate(idx):
        nxt = idx[n + 1] if n + 1 < len(idx) else min(i + 4, len(lines))
        start = idx[n - 1] + 1 if n else max(0, i - 3)
        between = lines[start:i - 1]
        for h in between:
            sec = _sec_of(h) or ("Bollicine" if re.fullmatch(r"(?i)spumanti|champagne|bollicine", h) else None)
            if sec:
                section = sec
            if re.fullmatch(r"(?i)birre|distillati|cocktails?|amari|calici|al calice", h):
                return rows
        wine = lines[i - 1]
        prod = " ".join(lines[i + 1:nxt - 1]) if n + 1 < len(idx) else lines[i + 1] if i + 1 < len(lines) else ""
        prod = re.sub(r"\s*\b(?:Spumanti|Champagne|Bianchi|Rosati|Rossi|Dolci|Birre)$", "", prod)
        if not wine or _is_glass(wine) or _skip(wine):
            continue
        rows.append(_mk(venue_id, section, wine, prod or None, f"{wine} | {lines[i]} | {prod}",
                        _price(PRICE_LINE.match(lines[i]).group(1))))
    return rows


# ==========================================================================
# HTML text runs 'WINE '22' / 'PRODUCER' / '€ 35,00' (1560 Al Mercante); a 'CALICE' producer is the
# glass price of the wine above; headers ('Vini Rossi', 'CHAMPAGNE', 'VINO DA DESSERT') in between
# ==========================================================================
def b20_wpp_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    idx = [i for i, l in enumerate(lines) if re.match(r"^€\s*\d{1,4}(?:[.,]\d{2})?$", l)]
    rows: list[WineRow] = []
    section = "?"
    for n, i in enumerate(idx):
        start = idx[n - 1] + 1 if n else max(0, i - 4)
        for h in lines[start:i - 2]:
            sq = _squash(h).upper()
            sec = ("Rossi" if sq == "VINIROSSI" else "Bianchi" if sq == "VINIBIANCHI" else
                   "Rosati" if sq.startswith("VINIROS") else "Bollicine" if sq in ("CHAMPAGNE", "SPUMANTI", "BOLLICINE")
                   else "Dolci" if "DESSERT" in sq or sq == "VINIDOLCI" else None)
            if sec:
                section = sec
        wine, prod = lines[i - 2], lines[i - 1]
        if re.fullmatch(r"(?i)calice|glass|bicchiere", prod):
            continue
        wine = re.sub(r"'\s*(\d{2})\b", r" '\1", wine)
        year = re.search(r"'(\d{2})\b", wine)
        if _upper(wine):
            wine = re.sub(r"(?i)\b(docg|doc|igt|dop|igp|aoc|ii|iii)\b", lambda m: m.group(1).upper(),
                          re.sub(r"(?<=[a-zà-ÿ])'([A-Z])", lambda m: "'" + m.group(1).lower(), wine.title()))
        rows.append(_mk(venue_id, section, wine, prod, f"{wine} | {prod} | {lines[i]}",
                        _price(re.sub(r"[^\d,.]", "", lines[i])),
                        year=("20" + year.group(1) if year and int(year.group(1)) < 50 else
                              "19" + year.group(1) if year else "")))
    return rows


def _html_lines(raw: bytes) -> list[str]:
    """Text lines of one HTML page or of a 'paged' blob {"pages": [{"url", "html"}]}."""
    out: list[str] = []
    for p in _pages(raw):
        out += _soup(p["html"].encode() if isinstance(p["html"], str) else p["html"]).get_text("\n", strip=True).split("\n")
    return out


# ==========================================================================
# 1564 Dry Aged (Milano), three pages: 'PRODUCER' / 'WINE' / 'grapes %' / '2024' / '47'
# ==========================================================================
def b20_dryaged_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    rows: list[WineRow] = []
    section = "?"
    for i, l in enumerate(lines):
        m = re.match(r"^(Vini Bianchi|Vini Rossi|Vini Rosati|Bollicine|Vini Dolci)\s*/", l)
        if m:
            section = {"Vini Bianchi": "Bianchi", "Vini Rossi": "Rossi", "Vini Rosati": "Rosati",
                       "Bollicine": "Bollicine", "Vini Dolci": "Dolci"}[m.group(1)]
            continue
        if not re.fullmatch(r"\d{2,4}", l) or i < 3 or not re.fullmatch(rf"{YEAR}|S\.A\.|N\.V\.|SA|NV", lines[i - 1]):
            continue
        grapes = lines[i - 2] if "%" in lines[i - 2] else None
        k = i - 3 if grapes else i - 2
        wine, prod = lines[k], lines[k - 1]
        if re.fullmatch(r"\d{2,4}|" + YEAR, prod) or "/" in prod:
            continue
        def nice(t):
            if not _upper(t):
                return t
            return re.sub(r"(?i)\b(docg|doc|igt|dop|igp|aoc|aop|ii|iii)\b", lambda m: m.group(1).upper(),
                          re.sub(r"(?<=[a-zà-ÿ])['’]([A-Z])", lambda m: "’" + m.group(1).lower(), t.title()))
        rows.append(_mk(venue_id, section, nice(wine), nice(prod), " | ".join(lines[k - 1:i + 1]), _price(l),
                        year=lines[i - 1] if re.fullmatch(YEAR, lines[i - 1]) else "", grapes=grapes))
    return rows


# ==========================================================================
# 1567 Frigoriferi Milanesi: 'Wine 2024' / 'Producer · grapes, region' / '43'
# ==========================================================================
def b20_dot_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    rows: list[WineRow] = []
    section = "?"
    for i, l in enumerate(lines):
        if re.fullmatch(r"(?i)(?:champagne and sparkling wines|sparkling wines|bollicine|white wines|vini bianchi|"
                        r"ros[ée] wines|vini rosati|red wines|vini rossi|sweet wines|dessert wines|vini dolci)", l):
            ll = l.lower()
            section = ("Bollicine" if "sparkling" in ll or "bollicine" in ll else "Bianchi" if "white" in ll or "bianchi" in ll
                       else "Rosati" if "ros" in ll and "ross" not in ll else "Rossi" if "red" in ll or "rossi" in ll
                       else "Dolci")
            continue
        if not re.fullmatch(r"\d{1,4}", l) or i < 2 or "·" not in lines[i - 1]:
            continue
        prod, _, rest = lines[i - 1].partition("·")
        rows.append(_mk(venue_id, section, lines[i - 2], prod.strip(), f"{lines[i - 2]} | {lines[i - 1]} | {l}",
                        _price(l), region=rest.split(",")[-1].strip() or None))
    return rows


# ==========================================================================
# 1569 Jazz Café (Milano): 'Wine - Producer' / one-sentence description, no prices; tabs CHAMPAGNE,
# BOLLICINE ITALIANE, VINI BIANCHI, VINI ROSSI, ROSE in this order (the colour is read from the description)
# ==========================================================================
PAIR_COLOUR = [(re.compile(r"(?i)champagne|bollicin|perlage|metodo classico|prosecco|satèn|cuvée|blanc de blancs in"),
                "Bollicine"),
               (re.compile(r"(?i)^(?:magnum )?ros[ée]\b|rosé|rosato"), "Rosati"),
               (re.compile(r"(?i)\bbianc[oa]\b|^(?:passerina|pecorino|falanghina|fiano|greco|ribolla|lugana|verdicchio|"
                           r"arneis|gavi|vermentino|grillo|chardonnay|pinot grigio|bianco|aromaticità|sauvignon|riesling|"
                           r"chablis)"), "Bianchi"),
               (re.compile(r"(?i)\bross[oa]\b|tannin|^(?:aglianico|lambrusco|syrah|valtellina|sforzato|barbaresco|"
                           r"barbera|nebbiolo|barolo|dolcetto|negramaro|primitivo|cannonau|nero|pinot nero|lagrein|"
                           r"cabernet|merlot|brunello|morellino|chianti|bolgheri|sagrantino|valpolicella|ripasso|"
                           r"amarone|malbec|borgogna|pomerol|versione magnum|magnum di)"), "Rossi")]


def b20_pairs_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    rows: list[WineRow] = []
    section = "Bollicine"
    for i in range(len(lines) - 1):
        name, desc = lines[i], lines[i + 1]
        if not (desc.endswith(".") and len(desc) > 25 and not name.endswith(".") and len(name) < 90):
            continue
        if re.search(r"(?i)ristorante|cocktail|cookie|archiviazione", name + desc):
            continue
        for rx, sec in PAIR_COLOUR:
            if rx.search(desc):
                section = sec
                break
        if re.search(r"(?i)franciacorta|champagne|prosecco|alta langa|trento\b|ruinart|krug|perignon", name):
            section = "Bollicine"
        fmt = 1500 if re.search(r"(?i)\bmagnum\b|1,5\s*l\b", name) else None
        name = clean_space(re.sub(r"(?i)^magnum\s+|\s+(?:magnum|jeroboam|mathusalem)\b|\s*1,5\s*l\b", " ", name))
        if re.search(r"(?i)\bjeroboam\b", lines[i]):
            fmt = 3000
        elif re.search(r"(?i)\bmathusalem\b", lines[i]):
            fmt = 6000
        parts = re.split(r"\s*-\s+|\s+-\s*(?=[A-Z])|(?<=[\"”])\s*-\s*", name)
        if len(parts) >= 2 and len(parts[-1].split()) <= 5:
            wine, prod = " - ".join(parts[:-1]), parts[-1]
        else:
            wine, prod = _head_producer(name) if section == "Bollicine" else _tail_producer(name)
            if section == "Bollicine" and prod is None:
                prod = re.split(r"\s+(?=R\b|Blanc|Ros|Brut|Imperial|Saint|Luminous|White|P2|Nectar|1,5)", name)[0]
                wine = name[len(prod):].strip() or name
        rows.append(_mk(venue_id, section, re.sub(r"\s*,\s*Francia$", "", wine), prod, f"{lines[i]} | {desc}", None, fmt=fmt))
    return rows


# ==========================================================================
# 1572 Finisterrae (Firenze): 'Wine' / 'D.O.C.G. grapes - Producer' / '€' / '18.00' (each price is also
# printed before the wine); lowercase group headers; cocktails and drinks end the list
# ==========================================================================
def b20_finis_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [clean_space(l) for l in _html_lines(raw)]
    rows: list[WineRow] = []
    section, fmt = "Rossi", None
    for i, l in enumerate(lines):
        if re.match(r"(?i)cocktails", l):
            break
        if l.islower() and len(l) < 40 or l == "½ bottiglie":
            fmt = 375 if "½" in l else None
            section = ("Bianchi" if "bianch" in l else "Rosati" if "rosat" in l else "Bollicine" if "bollicin" in l
                       else section if fmt else "Rossi")
            continue
        if l != "€" or i < 2 or i + 1 >= len(lines) or " - " not in lines[i - 1] and "- " not in lines[i - 1]:
            continue
        m = re.match(r"^(\d{1,4}(?:\.\d{2})?)", lines[i + 1])
        if not m:
            continue
        wine, meta = lines[i - 2], lines[i - 1]
        den, _, prod = meta.rpartition("-")
        den, prod = den.strip(" .\t"), prod.strip(" .\t")
        dm = re.match(r"^((?:[A-Z]\.){2,4}[A-Z]?\.?)\s*(.*)$", den)
        denom, grapes = (dm.group(1), dm.group(2)) if dm else ("", den)
        sec = section
        if fmt and re.search(r"(?i)grigio|vermentino", wine):
            sec = "Bianchi"
        rows.append(_mk(venue_id, sec, clean_space(f"{wine} {denom}"), prod, f"{wine} | {meta} | {lines[i + 1]}",
                        _price(m.group(1)), grapes=grapes.replace("_", ", ") or None,
                        fmt=375 if "375" in lines[i + 1] else fmt))
    return rows


# ==========================================================================
# 1579 Trattoria Bibe (Firenze): wines in the menu page, 'Part – Part – 2022 – Place' / '€ 28,00', the
# producer anywhere among the parts; food, dessert wines and grappas by the glass come first
# ==========================================================================
WHITE_GRAPES = re.compile(r"(?i)chardonnay|sauvignon|albariño|godello|listán blanco|vermentino|vernaccia|viognier|"
                          r"greco|pinot grigio|ribolla|sylvaner|gew[uü]r|moscato|bianco")


def b20_bibe_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [clean_space(l) for l in _html_lines(raw)]
    try:
        start = next(i for i, l in enumerate(lines) if l.upper() == "ENOMATIC SYSTEM")
    except StopIteration:
        return []
    rows: list[WineRow] = []
    section, hdr, world = "Rossi", "", False
    for i in range(start + 1, len(lines) - 1):
        l = lines[i]
        if l.startswith("Coperto"):
            break
        if _upper(l) and not lines[i + 1].startswith("€"):
            hdr = l.upper()
            world = world or "DAL MONDO" in hdr
            section = ("Bollicine" if re.search(r"CHAMPAGNE|SPUMANTI|FRIZZANTI", hdr) else "Bianchi" if "BIANCHI" in hdr
                       else "Rosati" if "ROSATI" in hdr else "?" if world else "Rossi")
            continue
        m = re.match(r"^€\s*(\d{1,4}(?:,\d{2})?)$", lines[i + 1])
        if not m:
            continue
        fmt = 375 if re.search(r"37,5\s*cl", l) else None
        body = re.sub(r"\s*\(([^()]*)\)", "", re.sub(r"\s*–\s*37,5 cl", "", l))
        parts = [p.strip() for p in re.split(r"\s+[–-]\s+|\s+-(?=\S)", body) if p.strip()]
        year = next((p for p in parts if re.fullmatch(YEAR, p)), "")
        parts = [p for p in parts if p != year and not re.fullmatch(r"[A-Z]{2}|Bio|Giappone", p)]
        prod = None
        for k, p in enumerate(parts):
            if k and _producers._n(p) in _producers._table():
                prod = parts.pop(k)
                break
        if prod is None and len(parts) >= 2:
            if section in ("Rossi",) and re.fullmatch(r"(?:MONTALCINO|CHIANTI CLASSICO)", hdr) or world:
                prod = parts.pop(0)
            elif re.search(r"\bin Chianti$|Berardenga$|Val d’ Elsa$|Carducci$|Irpinia$|Randazzo$|Borgonato$|"
                           r"Fonteblanda$|Pratantico$|Focognano$|Monforte d’Alba$", parts[-1]) and len(parts) > 2:
                prod = parts[-2]
                parts = parts[:-2]
            else:
                prod = parts.pop(-1)
        if prod is None and hdr == "CHIANTI CLASSICO" and parts:
            prod = parts.pop(0)
        parts = [p for p in parts if not re.search(r"\bin Chianti$|Berardenga$|Val d’ Elsa$", p)]
        if prod and re.fullmatch(r"Brunello di Montalcino|Bolgheri Superiore|Chablis|Brut|Satèn|Perlè|Dea Rosa", prod) \
                and parts:
            prod, parts[0] = parts[0], prod                  # 'Argentiera – Bolgheri Superiore'
        elif prod and re.fullmatch(r"Sud Tirol|Santa Barbara|Valle Isarco", prod):
            prod = None
        wine = " ".join(parts) or (hdr.title() if hdr else "")
        if hdr == "CHIANTI CLASSICO" and "Chianti" not in wine:
            wine = clean_space(f"Chianti Classico {wine}")
        sec = section
        if sec == "?":
            sec = "Bianchi" if WHITE_GRAPES.search(body) else "Rossi"
        if sec == "Bollicine" and re.search(r"(?i)moscadello", body):
            sec = "Dolci"
        rows.append(_mk(venue_id, sec, wine, prod, l, _price(m.group(1)), year=year, fmt=fmt))
    return rows


# ==========================================================================
# 1575 Osteria Toscanella (Firenze): 'Wine – Riserva / Producer' / '28€'; capital headers
# ==========================================================================
def b20_slash_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [clean_space(l) for l in _html_lines(raw)]
    rows: list[WineRow] = []
    section, fmt, hdr = "Rossi", None, ""
    for i in range(len(lines) - 1):
        l = lines[i]
        m = re.match(r"^(\d{1,4}(?:[.,]\d{2})?)\s*€$", lines[i + 1])
        if not m:
            if (_upper(l) or re.search(r"0[.,]375", l)) and len(l) < 40:
                hdr = l.upper()
                fmt = 375 if "0.375" in hdr or "0,375" in hdr else None
                section = ("Bollicine" if re.search(r"BOLLICINE|CHAMPAGNE|SPUMANT", hdr) else
                           "Bianchi" if "BIANCHI" in hdr else "Rosati" if re.search(r"ROS[EÉÈ]", hdr) else
                           "Dolci" if re.search(r"DOLCI|DESSERT|PASSIT", hdr) else "Rossi")
            continue
        if re.search(r"(?i)calice|bicchiere", l):
            continue
        wine, _, prod = l.rpartition(" / ")
        if not wine:
            wine, prod = _head_producer(l)
            if prod is None:
                wine, prod = _tail_producer(l)
        wine = wine.replace(" – ", ", ")
        if re.match(r"(?i)^(?:riserva|gran selezione)\b", wine) and prod:
            wine = f"{prod}, {wine}"
        if hdr in ("CHIANTI CLASSICO", "BOLGHERI") and not re.search(
                r"(?i)chianti|brunello|rosso di|nobile|bolgheri", wine):
            wine = f"{hdr.title()} {wine}"
        if hdr == "CANTINA COTTARELLA" and prod and not prod.startswith("Cottarella"):
            prod = "Cottarella"
        rows.append(_mk(venue_id, section, wine, prod, f"{l} | {lines[i + 1]}", _price(m.group(1)), fmt=fmt))
    return rows


# ==========================================================================
# One line per wine ending with the price: 'Chianti Classico Perano Frescobaldi € 30,00' (1576 Lo Stracotto);
# a known producer ends the name; header lines set the colour; spirits, beers and cocktails end the list
# ==========================================================================
INLINE_PRICE = re.compile(r"^(?P<body>.*?\S)\s*(?:€\s*(?P<p1>\d{1,4}(?:[.,]\d{2})?)|(?P<p2>\d{1,4}(?:[.,]\d{2})?)\s*€)$")


def b20_inline_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [clean_space(l) for l in _html_lines(raw)]
    rows: list[WineRow] = []
    section, fmt, started, grp = "Rossi", None, False, None
    for l in lines:
        m = INLINE_PRICE.match(l)
        if not m:
            if len(l) < 50:
                ll = l.lower()
                if started and re.search(r"grapp|distillat|liquor|amari|birr|cocktail|whisk|caffè|bevande|calic", ll):
                    break
                fmt = 375 if re.search(r"0[.,]375|mezz[ae] bottigli|½", ll) else 1500 if "magnum" in ll else None
                grp = _producers._table().get(_producers._n(re.sub(r"(?i)^tenuta\s+", "", l))) or \
                    _producers._table().get(_producers._n(l)) or (l if re.match(r"Tenuta\s+[A-Z]", l) else None)
                if section == "Dolci" and (fmt or grp or not re.search(r"dolci|dessert|passit|vin ?santo", ll)):
                    section = "Rossi"
                section = ("Bollicine" if re.search(r"bollicin|spumant|champagne|franciacorta", ll) else
                           "Bianchi" if "bianch" in ll else "Rosati" if re.search(r"ros[éèe]\b|rosat", ll) else
                           "Dolci" if re.search(r"dolci|dessert|passit|vin ?santo", ll) else
                           "Rossi" if re.search(r"ross|chianti|montepulciano|tuscan|montalcino|bolgheri|i\.g\.t", ll)
                           else section)
            continue
        started = True
        body = m.group("body")
        if _is_glass(body) or _skip(body):
            continue
        wine, prod = _tail_producer(body)
        if prod is None:
            wine, prod = _head_producer(body)
        if prod is None and grp:
            prod = grp
        sec = "Bollicine" if re.search(r"(?i)prosecco|franciacorta|spumante|brut\b", body) else section
        rows.append(_mk(venue_id, sec, wine, prod, l, _price(m.group("p1") or m.group("p2")), fmt=fmt))
    return rows


# ==========================================================================
# 1577 Frescobaldi (Firenze): estate headers 'Castello Pomino, Frescobaldi - Pomino (Firenze)' then
# 'Wine 2022, Denomination' / '€8   €30 tasting note' (glass and bottle: the last price is the bottle);
# flights first, grappas last; 'Large formats' magnums, 'Jeroboam' 3 l
# ==========================================================================
def b20_frescobaldi_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [clean_space(l.replace("\u200b", "")) for l in _html_lines(raw)]
    lines = [l for l in lines if l]
    rows: list[WineRow] = []
    section, fmt, prod, on = None, None, "Frescobaldi", False
    for i, l in enumerate(lines):
        ll = l.lower()
        if ll in ("sparkling wines", "champagne", "white wines", "osé wines", "red wines", "dessert wines", "red wine",
                  "large formats", "grappe") or ll.startswith(("jeroboam", "magnum,")):
            on = True
            if ll == "grappe":
                break
            if ll == "large formats":
                fmt, section = 1500, "LF"
            elif ll.startswith("jeroboam"):
                fmt = 3000
            elif ll in ("sparkling wines", "white wines", "red wines", "dessert wines", "osé wines") and fmt is None:
                pass
            section = {"sparkling wines": "Bollicine", "champagne": "Bollicine", "white wines": "Bianchi",
                       "osé wines": "Rosati", "red wines": "Rossi", "red wine": "Rossi",
                       "dessert wines": "Dolci"}.get(ll, section)
            if ll == "dessert wines":
                fmt = None
            prod = "Frescobaldi" if ll != "champagne" else None
            continue
        if not on:
            continue
        if len(l) < 12 and not re.search(r"\d|€", l):
            prod = "Frescobaldi"                         # region line ('Toscana', 'Veneto'): the family's wines
            continue
        hm = re.match(r"^(.+?)\s+[-–]\s+[A-Z][^,]*(?:\([^)]*\))?$", l)
        if hm and not re.search(rf"{YEAR}|D\.O\.C|I\.G\.T|€", l) and i + 1 < len(lines) and not lines[i + 1].startswith("€"):
            h = hm.group(1)
            prod = "Frescobaldi" if re.search(r",\s*Frescobal", h) else h
            continue
        if re.fullmatch(r"Domaine Roy & Fils \(USA\)", l):
            prod = "Domaine Roy & Fils"
            continue
        if i + 1 >= len(lines) or not lines[i + 1].startswith("€") or l.startswith("€"):
            continue
        prices = re.findall(r"€\s*(\d{1,5})", lines[i + 1])
        if not prices:
            continue
        name = l.rstrip(" ,.")
        if section == "Bollicine" and prod is None:
            wine, p_ = _head_producer(name)
            p_ = p_ or ("Dom Pérignon" if "Perignon" in name else "De Vilmont" if "Vilmont" in name else None)
        else:
            wine, p_ = name, prod
        yr = re.search(rf"\b({YEAR})\b", wine)
        sec = section
        if fmt and re.search(r"(?i)vinsanto", wine):
            sec = "Dolci"
        elif section == "LF":
            sec = "Bollicine" if re.search(r"(?i)brut|spumante", wine) else "Bianchi"
        if fmt:
            key = wine.split()[0]
            p_ = next((r.producer for r in rows if r.wine.split()[0] == key), p_)   # same wine above, 750 ml
        rows.append(_mk(venue_id, sec, wine, p_, f"{l} | {lines[i + 1][:40]}", _price(prices[-1]),
                        year=yr.group(1) if yr else "", fmt=fmt))
    return rows


# ==========================================================================
# 1578 i'Tuscani (Firenze): 'Producer' / '45' / '€' / 'Wine', or 'Producer Wine' / '45' / '€' when the next
# line is already the next wine; group headers ('Bianchi', 'Supertuscan', 'Vini dolci', 'Francia'); beers skipped
# ==========================================================================
TUSC_HDR = re.compile(r"(?i)^(?:bollicine|bianchi|rosati|vini dolci|supertuscan|italia|francia|champagne|"
                      r"chianti, chianti classico e carmignano|montepulciano e montalcino|bolgheri, maremma e costa toscana|"
                      r"rossi.*|vini rossi.*|distillati|grappe|amari|birre)$")


def b20_tuscani_html(venue_id: str, raw: bytes) -> list[WineRow]:
    L = [clean_space(l) for l in _html_lines(raw)]
    num = lambda k: 0 <= k < len(L) and re.fullmatch(r"\d{1,4}", L[k]) is not None
    rows: list[WineRow] = []
    section = "?"
    for e, l in enumerate(L):
        if TUSC_HDR.match(l):
            ll = l.lower()
            if re.match(r"distillati|grappe|amari|birre", ll):
                break
            section = ("Bollicine" if ll in ("bollicine", "champagne") else "Bianchi" if ll == "bianchi" else
                       "Rosati" if ll == "rosati" else "Dolci" if ll == "vini dolci" else
                       "W" if ll in ("francia", "italia") else "Rossi")
            continue
        if l != "€" or not num(e - 1) or e < 2:
            continue
        pre = L[e - 2]
        if TUSC_HDR.match(pre) or pre == "€":
            continue
        post = L[e + 1] if e + 1 < len(L) else ""
        if post and not num(e + 2) and post != "€" and not TUSC_HDR.match(post) and not re.match(r"\d", post):
            prod, wine = pre, post
        else:
            wine, prod = _head_producer(pre)
            if prod is None:
                head = pre.split()
                prod, wine = (head[0], " ".join(head[1:])) if len(head) > 2 and head[0][0].isupper() else (None, pre)
        if re.search(r"(?i)\bbirra\b|ale\b|\d,\d+\s*lt", f"{pre} {wine}"):
            continue
        sec = "Bollicine" if section == "?" else section
        if sec == "W":
            sec = ("Bollicine" if re.search(r"(?i)champagne|brut", wine) else
                   "Bianchi" if (WHITE_GRAPES.search(wine) or re.search(r"(?i)chablis|riesling", wine)) and not re.search(r"(?i)cabernet", wine) else "Rossi")
        if section == "Bollicine" and re.search(r"(?i)\bbrut\b|metodo classico|champagne", wine + pre) is None \
                and re.search(r"(?i)\bbirra", wine):
            continue
        rows.append(_mk(venue_id, sec, wine, prod, f"{pre} | {L[e - 1]} € | {post}", _price(L[e - 1])))
    return rows


# ==========================================================================
# 1582 Vineria Sonora (Firenze) catalogue page: '19,00 €' / 'NAME 2021' / 'Toscana IGT Bianco' / 'Producer' /
# 'Region' (a struck-out old price can come first); the colour is read from the denomination line
# ==========================================================================
def b20_sonora_html(venue_id: str, raw: bytes) -> list[WineRow]:
    L = [clean_space(l) for l in _html_lines(raw)]
    pr = re.compile(r"^(\d{1,4},\d{2}) €$")
    rows: list[WineRow] = []
    for i in range(len(L) - 4):
        m = pr.match(L[i])
        if not m or pr.match(L[i + 1]) or any(pr.match(x) for x in L[i + 2:i + 4]):
            continue
        name, den, prod, region = L[i + 1], L[i + 2], L[i + 3], L[i + 4]
        t = f"{name} {den}".lower()
        if re.search(r"gadget|grappa|vermouth|birra|olio|libro", t):
            continue
        sec = ("Bollicine" if re.search(r"spumant|frizzant|metodo|pet.?nat|ancestral|champagne|brut", t) else
               "Dolci" if re.search(r"passito|vin ?santo|dolce|vendemmia tardiva", t) else
               "Rosati" if re.search(r"rosat|rosé|rose\b", t) else
               "Bianchi" if re.search(r"bianc|orange|macerat", t) else "Rossi")
        wine = name if not _upper(name) else re.sub(r"(?<=[a-zà-ÿ])['’]([A-Z])", lambda x: "'" + x.group(1).lower(),
                                                    name.title())
        rows.append(_mk(venue_id, sec, f"{wine}, {den}", prod, f"{name} | {den} | {prod} | {L[i]}",
                        _price(m.group(1)), region=region))
    return rows


# ==========================================================================
# 1605 Osteria La Lanterna (Valsolda): 'Wine' / '55 €' / '(grapes) note - Producer, Town (PR)'; headers split
# over lines ('Vini' / 'Bianchi'); magnums and half bottles at the end are left out (Paolo)
# ==========================================================================
LANT_PRICE = re.compile(r"^(\d{1,4})(?:/\d{1,4})?\s*€$")
LANT_HDR = {"vini", "bianchi", "rosati", "rossi", "francia", "lombardia", "valle d’aosta", "piemonte", "emilia romagna",
            "sicilia", "puglia", "trentino alto adige", "d'annata", "bolliccine e", "chamapgne", "champagne dalla",
            "toscana", "veneto", "friuli", "sardegna", "campania", "liguria", "marche", "abruzzo", "umbria"}


def _lant_producer(meta: str) -> str | None:
    meta = re.sub(r"\s*\([^()]*%[^()]*\)|\s*\((?:[A-Z][a-z]+,\s*)*[A-Z][a-z]+(?:\s[A-Z][a-z]+)?\)\s*(?=-)", " ", meta)
    if " - " in meta:
        cand = meta.rsplit(" - ", 1)[1]
    else:
        m = re.search(r"((?:Az\.|Azienda|Cantina|Cantine|Casa|Castelli|Famiglia|Tenuta|Cooperativa)[^,(]*)", meta)
        cand = m.group(1) if m else ""
    cand = re.split(r",|\s\(|\s+(?:Local wine|Valtellina|Lombardia|Toscana|Veneto)\b", cand, flags=re.I)[0]
    cand = re.sub(r"^(?:Az\.?\s*(?:Agr\.|Agricola|Vitivinicola|Vinicola)?|Azienda Agricola|Cooperativa agricola)\s*", "",
                  cand).strip()
    return cand or None


def b20_lanterna_html(venue_id: str, raw: bytes) -> list[WineRow]:
    L = [clean_space(l.replace("\ufeff", "")) for l in _html_lines(raw)]
    idx = [i for i, l in enumerate(L) if LANT_PRICE.match(l)]
    rows: list[WineRow] = []
    section = "Bollicine"
    for n, i in enumerate(idx):
        start = idx[n - 1] + 2 if n else i - 1
        for h in L[start:i - 1]:
            hl = h.lower()
            if hl in ("magnum",) or hl.startswith("1/2 bottiglie"):
                return rows
            if hl in ("bianchi", "rosati", "rossi", "d'annata"):
                section = {"bianchi": "Bianchi", "rosati": "Rosati", "rossi": "Rossi", "d'annata": "Rossi"}[hl]
        end = idx[n + 1] - 1 if n + 1 < len(idx) else i + 2
        seg = []
        for x in L[i + 1:end]:
            if x.lower() in LANT_HDR or x.lower() == "magnum" or x.lower().startswith("1/2 bottiglie"):
                break
            seg.append(x)
        meta = " ".join(seg)
        wine = re.sub(r"(?i)\s*vino plus!?", "", L[i - 1])
        rows.append(_mk(venue_id, section, wine, _lant_producer(meta), f"{wine} | {L[i]} | {meta}",
                        _price(LANT_PRICE.match(L[i]).group(1)),
                        grapes=(re.search(r"\(([^()]*)\)", meta).group(1) if re.search(r"\(([^()]*)\)", meta) else None)))
    return rows


# ==========================================================================
# 1603 Osteria Barabitt (Cassano d'Adda): wines in the menu page after 'Carta vini':
# 'Barbaresco "cantina Pertinace " DOCG 14 % vol' / '€ 45,00'; a heading can name the producer of the wines below
# ==========================================================================
def b20_barabitt_html(venue_id: str, raw: bytes) -> list[WineRow]:
    L = [clean_space(l) for l in _html_lines(raw)]
    try:
        start = next(i for i, l in enumerate(L) if l.lower() == "carta vini" and i > 0 and
                     any("vol" in x for x in L[i:i + 6]))
    except StopIteration:
        return []
    rows: list[WineRow] = []
    section, fmt, grp = "Rossi", None, None
    for i in range(start + 1, len(L) - 1):
        l = L[i]
        m = re.match(r"^€\s*(\d{1,4},\d{2})$", L[i + 1])
        if not m:
            if re.match(r"^€", l) or len(l) > 90:
                continue
            ll = l.lower()
            if re.match(r"(?:vini?|prosecchi|metodo)", ll):
                fmt = 375 if "37.5" in ll or "37,5" in ll else None
                section = ("Bollicine" if re.search(r"prosecc|metodo classico|mosso", ll) and "ros" not in ll else
                           "Rosati" if "ros" in ll and "rossi" not in ll else "Bianchi" if "bianc" in ll or "anfora" in ll
                           else "Rossi")
                grp = None
            q = re.search(r'"\s*([^"]+?)\s*"', l)
            grp = q.group(1) if q else None
            continue
        if l.startswith("€") or l.lower().startswith("osteria"):
            continue
        body = re.sub(r"\s*\d{1,2}(?:[,.]\d)?\s*%\s*(?:vol\.?)?|\s*%\s*vol\.?", "", l)
        body = re.sub(r"(?i)^slow wine\s*-\s*", "", body)
        q = re.search(r'["“]\s*([^"”\']+?)\s*["”\']', body)
        if q:
            prod = re.sub(r"(?i)^cantina\s+", "", q.group(1)).strip()
            wine = clean_space(body[:q.start()] + " " + body[q.end():])
            if re.fullmatch(r"(?i)castel firmian|il pumo|gualtieri|sodi del paretario|piastraia|dirupo", prod):
                wine, prod = clean_space(body.replace('"', "")), None
        else:
            dm = re.search(r"\s+(DOCG|DOC|IGT|IGP|DOP)$", body)
            core = body[:dm.start()] if dm else body
            wine, prod = _tail_producer(core)
            if prod is None:
                wine, prod = _head_producer(core)
            if dm:
                wine = f"{wine} {dm.group(1)}"
        if prod is None and grp:
            prod = grp
        wine = wine.replace('"', "").strip(" -")
        sec = "Bollicine" if re.search(r"(?i)ancestrale|franciacorta|trento doc|prosecco", wine) else section
        rows.append(_mk(venue_id, sec, wine, prod, f"{l} | {L[i + 1]}", _price(m.group(1)), fmt=fmt))
    return rows


# ==========================================================================
# 1604 Laghetto Azzurro (Peschiera Borromeo): after 'I Nostri Vini in Bottiglia': 'Wine' / '(Producer)' /
# '12,00€' (the parts are often split over several text nodes); glass list before it
# ==========================================================================
def b20_laghetto_html(venue_id: str, raw: bytes) -> list[WineRow]:
    L = [clean_space(l.replace("\u200b", "")) for l in _html_lines(raw)]
    L = [l for l in L if l]
    try:
        start = next(i for i, l in enumerate(L) if re.search(r"(?i)vini in bottiglia", l))
    except StopIteration:
        return []
    seq: list[str] = []
    for l in L[start + 1:]:
        if seq and (seq[-1] == "(" or l == ")" or seq[-1].endswith("(") or re.fullmatch(r",\d{2}€|€", l) and
                    re.search(r"\d$", seq[-1]) or re.match(r"^[a-z]", l) and not seq[-1].endswith(")")):
            seq[-1] = (seq[-1] + ("" if seq[-1].endswith("(") or l in (")",) or l.startswith(",") or l == "€"
                                  or re.match(r"^[a-z]", l) and len(seq[-1]) < 12 else " ") + l)
        else:
            seq.append(l)
    rows: list[WineRow] = []
    section = "Bianchi"
    pr = re.compile(r"^(?:€\s*)?(\d{1,4}(?:,\d{2})?)\s*€?$")
    for i in range(1, len(seq)):
        s_ = seq[i]
        hm = re.match(r"(?i)^vini\s+(bianchi|rossi|rosati|ros[eéè]|frizzanti|spumanti|bollicine|dolci|da dessert)", s_)
        if hm:
            w = hm.group(1).lower()
            section = ("Bianchi" if w == "bianchi" else "Rossi" if w == "rossi" else "Dolci" if w in ("dolci", "da dessert")
                       else "Rosati" if w.startswith("ros") else "Bollicine")
            continue
        if re.search(r"(?i)caffetteria|bevande|amari|distillati|liquori|birre", s_) and len(s_) < 30:
            break
        m = pr.match(s_)
        if not m or i < 2:
            continue
        prod_line, wine = seq[i - 1], seq[i - 2]
        pm = re.fullmatch(r"\(\s*(.+?)\s*\)", prod_line)
        prod = pm.group(1) if pm else prod_line
        if pr.match(wine) or _upper(wine) and len(wine) < 25 or len(wine) > 90 or len(wine) < 6 or wine.startswith("'"):
            continue
        if not pm and not re.match(r"(?i)cantina|az\.|tenuta|azienda", prod):
            continue
        prod = re.sub(r"^(?:[A-Z][a-z]+\s*-\s*)(?=Cantina)", "", prod)
        sec = "Bollicine" if re.search(r"(?i)frizzante|prosecco|spumante|brut|franciacorta", wine) else section
        rows.append(_mk(venue_id, sec, wine.rstrip(". "), prod, f"{wine} | {prod_line} | {s_}", _price(m.group(1))))
    return rows


# ==========================================================================
# 1602 La Piana (Carate Brianza): several PDFs (pdf_list), 'Wine doc ’22   € 29.00   26.00' (table and
# take-away prices) with the producer on the next line, to the right (grapes or notes may sit on its left)
# ==========================================================================
def b20_lapiana_pdfs(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    rx = re.compile(r"^(?P<name>\S.*?)\s+€\s*(?P<p>\d{1,4}[.,]\d{2})(?:\s+(?P<t>\d{1,4}[.,]\d{2}))?\s*$")
    for pdf in _pdf_raws(raw):
        lines = [l for page in _plumber_pages(pdf) for l in page]
        head = " ".join(clean_space(l) for l in lines[:3]).upper()
        section = ("Bollicine" if re.search(r"SPUMANTI|CHAMPAGNE", head) else "Bianchi" if "BIANCHI" in head else
                   "Dolci" if "DESSERT" in head else "Rosati" if "ROSATI" in head else "Rossi")
        fmt = 375 if "MEZZE" in head else 1500 if "FORMATI" in head else None
        for i, line in enumerate(lines):
            m = rx.match(line.strip())
            if not m or line.startswith(" " * 12):
                continue
            name = clean_space(m.group("name"))
            prod = None
            for nxt in lines[i + 1:i + 3]:
                if "€" in nxt:
                    break
                parts = re.split(r"\s{3,}", nxt.strip())
                if len(nxt) - len(nxt.lstrip()) > 20 or len(parts) > 1:
                    prod = parts[-1]
                    break
            yr = re.search(r"[’'‘]\s?(\d{2})\b", name)
            year = ("20" + yr.group(1) if int(yr.group(1)) < 50 else "19" + yr.group(1)) if yr else ""
            name = re.sub(r"\s*[’'‘]\s?\d{2}\b", "", name).strip(" –-")
            sec = "Rosati" if section in ("Rossi", "Bianchi") and re.search(r"(?i)rosato|rosé|chiaretto", name) else section
            rows.append(_mk(venue_id, sec, name, prod, line.strip(), _price(m.group("p")), year=year, fmt=fmt,
                            takeaway=_price(m.group("t")) if m.group("t") else None))
    return rows


# ==========================================================================
# 1562 Sushi King (Milano): 'Wine' / 'Cantina: Producer' / area / 'Uvaggio: …', no prices; tabs by season;
# saké, spirits and alcohol-free wines left out; the colour is read from the name and the grapes
# ==========================================================================
RED_GRAPES = re.compile(r"(?i)sangiovese|nebbiolo|cabernet|merlot|pinot ner|pinot noir|corvina|aglianico|barbera|"
                        r"groppello|marzemino|syrah|grenache|amarone|barolo|brunello|chianti|tignanello|sassicaia")


def b20_sushiking_html(venue_id: str, raw: bytes) -> list[WineRow]:
    L = [clean_space(l) for l in _html_lines(raw)]
    rows: list[WineRow] = []
    seen_tabs = False
    for i in range(len(L) - 3):
        l = L[i]
        if l == "Zero Alcol":
            if seen_tabs:
                break
            seen_tabs = True
            continue
        if l == "Saké" and seen_tabs:
            break
        if not L[i + 1].startswith("Cantina:"):
            continue
        if re.search(r"(?i)grappa|tequila|sak[eé]|0,0%", l):
            continue
        prod = L[i + 1].split(":", 1)[1].strip()
        prod = re.sub(r"(?i)\s+(?:soc\.?\s*agr\.?|srl|s\.r\.l\.|s\.s\.)$", "", prod)
        grapes = next((x.split(":", 1)[1].strip() for x in L[i + 2:i + 5] if x.startswith("Uvaggio:")), None)
        t = f"{l} {grapes or ''}"
        sec = ("Bollicine" if re.search(r"(?i)prosecco|brut|extra dry|franciacorta|champagne|dom p[ée]rignon|saten|"
                                         r"dosaggio zero|spumante", l) else
               "Dolci" if re.search(r"(?i)moscato d'asti|passito|dessert", l) else
               "Rosati" if re.search(r"(?i)ros[ée]|rosato|chiaretto|rosaluce", l) else
               "Rossi" if RED_GRAPES.search(t) and not re.search(r"(?i)vinificato in bianco", t) else "Bianchi")
        fmt = 500 if re.search(r"50\s*cl", l) else None
        wine = re.sub(r"\s*–\s*(?:vino da dessert|50 cl)$", "", l, flags=re.I)
        rows.append(_mk(venue_id, sec, wine, prod or None, f"{l} | {L[i + 1]}", None, grapes=grapes, fmt=fmt))
    return rows


# ==========================================================================
# 1586 Ginone (Firenze): 'Wine – Denomination (Producer – Estate)' one per line, no prices; lowercase headers
# ==========================================================================
def b20_ginone_html(venue_id: str, raw: bytes) -> list[WineRow]:
    L = [clean_space(l) for l in _html_lines(raw)]
    rows: list[WineRow] = []
    section, on = "Rossi", False
    for l in L:
        ll = l.lower()
        if ll.startswith("rossi"):
            on = True
        if not on:
            continue
        if ll.startswith("scarica"):
            break
        if " – " not in l and len(l) < 30:
            section = ("Bianchi" if ll == "bianchi" else "Rosati" if ll.startswith("ros") and not ll.startswith("rossi")
                       else "Bollicine" if ll == "bollicine" else "Dolci" if "dessert" in ll else
                       "Rossi" if ll.startswith("rossi") or ll in ("montalcino", "bolgheri", "altre regioni") else section)
            continue
        if " – " not in l or re.search(r"(?i)fiasco|1 litro", l):
            continue
        pm = re.search(r"\(([^()]+)\)\s*$", l)
        body = l[:pm.start()].strip() if pm else l
        wine, _, den = body.partition(" – ")
        if pm:
            prod = pm.group(1).split(" – ")[0].strip()
        elif section == "Dolci" or re.search(r"\b(?:DOCG?|IGP|IGT)\b", wine):
            prod, den, wine = den, "", wine
        else:
            prod = None
        if prod and _producers._n(prod) == _producers._n(wine):
            name = den
        else:
            name = f"{wine}, {den}" if den else wine
        rows.append(_mk(venue_id, section, name, prod, l, None))
    return rows


REGION_IMPORTERS = {
    "b20_pacifico_pdf": b20_pacifico_pdf,
    "b20_marchese_pdf": b20_marchese_pdf,
    "b20_giannino_pdf": b20_giannino_pdf,
    "b20_panevo_pdf": b20_panevo_pdf,
    "b20_beefbar_pdf": b20_beefbar_pdf,
    "b20_ganzi_pdf": b20_ganzi_pdf,
    "b20_bottegaparigi_pdfs": b20_bottegaparigi_pdfs,
    "b20_angel_pdf": b20_angel_pdf,
    "b20_crudi_pdf": b20_crudi_pdf,
    "b20_monastero_pdf": b20_monastero_pdf,
    "b20_fuorirotta_pdf": b20_fuorirotta_pdf,
    "b20_villagiulia_pdf": b20_villagiulia_pdf,
    "b20_mater_pdf": b20_mater_pdf,
    "b20_euro_pdf": b20_euro_pdf,
    "b20_ilvolo_pdf": b20_ilvolo_pdf,
    "b20_zaza_pdf": b20_zaza_pdf,
    "b20_triplet_html": b20_triplet_html,
    "b20_wpp_html": b20_wpp_html,
    "b20_dryaged_html": b20_dryaged_html,
    "b20_dot_html": b20_dot_html,
    "b20_pairs_html": b20_pairs_html,
    "b20_finis_html": b20_finis_html,
    "b20_bibe_html": b20_bibe_html,
    "b20_slash_html": b20_slash_html,
    "b20_inline_html": b20_inline_html,
    "b20_frescobaldi_html": b20_frescobaldi_html,
    "b20_tuscani_html": b20_tuscani_html,
    "b20_sonora_html": b20_sonora_html,
    "b20_lanterna_html": b20_lanterna_html,
    "b20_barabitt_html": b20_barabitt_html,
    "b20_laghetto_html": b20_laghetto_html,
    "b20_lapiana_pdfs": b20_lapiana_pdfs,
    "b20_sushiking_html": b20_sushiking_html,
    "b20_ginone_html": b20_ginone_html,
}
REGION_FETCHERS: dict = {}
