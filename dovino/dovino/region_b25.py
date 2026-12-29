"""Importers for batch 25 of Paolo's new venues (Campania, Calabria,
Basilicata, Molise, Abruzzo, Puglia). Sources are in sources_b25.json
(ids ``n<census>_<slug>``); every importer / fetcher name starts with
``b25_`` so nothing clashes with the other region modules.

Usual signature ``fn(venue_id, raw) -> list[WineRow]``. Paolo's notes
(skip glasses, beer, spirits, cocktails, sold-out wines) are applied here;
pipeline.keep_row removes the rest. Fetchers that need more than one request
go through shops._get (robots.txt, UA) and roma._sleep_for (>= 1.5 s).
"""
from __future__ import annotations

import json
import re

import requests

from .model import WineRow
from .region_extra import GLASS_RX, SKIP_RX, _pget
from .shops import _pdf_text, _soup, _split_urls
from .textutil import clean_space, find_format, find_vintage, parse_price

YEAR_RX = re.compile(r"(?<!\d)(?:19[4-9]\d|20[0-3]\d)(?!\d)")
FMT_TOKEN = re.compile(r"(?i)\b(?:\d{1,2}[.,]?\d?\s*(?:cl|lt|l|litri)\b\.?|magnum|jeroboam|mathusalem|"
                       r"(?:0[.,])?375\s*ml|1[.,]5)\b")
SA_RX = re.compile(r"(?i)(?<!\w)(?:s\.\s?a\.?|sa\.|n\.\s?v\.?|nv|s/a|sans ann[ée]e)(?!\w)")


def _tidy(s: str | None) -> str:
    return clean_space(re.sub(r"^[\s,;:–—\-|·•*.]+|[\s,;:–—\-|·•*]+$", "", s or ""))


def _clean_wine(s: str) -> str:
    s = re.sub(r"(?i)\b(?:lt|cl)\.?\s*\d+(?:[.,]\d+)?|\bj[ée]roboam\b|\bmagnum\b", " ", s)
    s = YEAR_RX.sub(" ", s)
    s = FMT_TOKEN.sub(" ", s)
    s = SA_RX.sub(" ", s)
    s = re.sub(r"[’'‘`]\s?\d{2}(?!\d)", " ", s)          # short vintages '18
    s = re.sub(r"\(\s*\)", " ", s)
    return _tidy(s)


def _fmt(raw: str) -> int:
    t = re.sub(r"(?<=\d)(?=(?:L|l|lt|cl)\b)", " ", raw or "")
    t = re.sub(r"(?i)\b(lt|cl)\.?\s*(\d+(?:[.,]\d+)?)", r"\2 \1", t)      # 'lt. 3' -> '3 lt'
    t = re.sub(r"(?i)\bj[ée]roboam\b", "jeroboam", t)
    m = re.search(r"(?i)\b(\d{2})(?:[.,](\d))?\s*cl\b", t)
    if m:
        return int(m.group(1)) * 10 + int(m.group(2) or 0)
    return find_format(t)


def _mk(venue_id: str, section: str, wine: str, producer: str | None, price: float | None, raw: str,
        glass: float | None = None, region: str | None = None, grapes: str | None = None,
        vintage: int | None = None, fmt: int | None = None) -> WineRow | None:
    """One row: vintage and format read from the raw text, then removed from the name."""
    name = _clean_wine(wine)
    if not name or len(name) < 2:
        return None
    prod = _tidy(producer) or None
    flags = [] if prod else ["producer_missing"]
    if price is None and glass is None:
        flags.append("price_missing")
    return WineRow(venue_id=venue_id, section=clean_space(section), wine=name, producer=prod,
                   vintage=vintage if vintage is not None else find_vintage(wine),
                   format_ml=fmt or _fmt(raw), price_bottle=price, price_glass=glass,
                   region=region, grapes=grapes, raw=clean_space(raw), flags=flags)


SMALL = {"di", "del", "dei", "della", "delle", "da", "de", "du", "des", "la", "le", "il", "lo", "e", "et", "d", "in"}


def _cap(s: str) -> str:
    """'PIAN DEL MORO' -> 'Pian del Moro' (only words written all in capitals)."""
    out = []
    for i, w in enumerate(s.split(" ")):
        if len(w) > 1 and w.isupper() and not re.fullmatch(r"(?!IL$)[IVXLM]+|(?:[A-Z]\.)+|DOCG?|IG[TP]|DOP|AOC|N\.?V\.?", w):
            w = w.lower() if i and w.lower() in SMALL else w.capitalize()
            w = re.sub(r"(?<=[’'])([a-zà-ü])", lambda m: m.group(1).upper(), w)
        out.append(w)
    return " ".join(out)


def _lines(raw: bytes) -> list[str]:
    return [l.replace("\xa0", " ").replace("\u202f", " ").rstrip() for l in _pdf_text(raw).splitlines()]


def _dedupe(rows: list[WineRow | None]) -> list[WineRow]:
    out, seen = [], set()
    for r in rows:
        if r is None:
            continue
        k = (r.section, r.wine.lower(), (r.producer or "").lower(), r.vintage, r.format_ml, r.price_bottle)
        if k in seen:
            continue
        seen.add(k)
        out.append(r)
    return out


EURO_END = re.compile(r"^(?P<t>.*?)\s*€\s*(?P<p>\d[\d.,]*\d|\d)\s*$")
UPPER_HEAD = re.compile(r"^[A-ZÀ-ÜŒ0-9 ’'|/&.,\-–]+$")


# ==========================================================================
# 1517 Villa Fiorella (Massa Lubrense): 'Wine 2021, Producer      € 60.00'
# ==========================================================================
def b25_fiorella_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, section, region, pend = [], "", None, []
    lines = _lines(raw)
    for i in range(len(lines) - 1):          # '... 1,5lt €' + '60.00' on the next line
        if lines[i].rstrip().endswith("€") and re.fullmatch(r"\s*\d[\d.,]*", lines[i + 1]):
            lines[i], lines[i + 1] = lines[i] + " " + lines[i + 1].strip(), ""
    for line in lines:
        s = clean_space(line)
        if not s or re.fullmatch(r"\d{1,3}", s):
            continue
        lead = len(line) - len(line.lstrip())
        m = EURO_END.match(s)
        if not m:
            if UPPER_HEAD.match(s) and re.search(r"[A-Z]{4}", s):
                head = re.sub(r"\s*\|.*$|\s+\d+$", "", s)
                # English subtitles ('ITALIAN WHITE WINES', 'SPUMANTI ITALIANI ITALIAN/SPARKLING WINES 5') are page furniture
                if not re.search(r"\b(?:WINES?|SIZES)\b", head) or head.startswith(("VINI", "SPUMANTI", "CHAMPAGNE")):
                    if not re.search(r"WINES \d+$|SIZES \d+$", s):
                        section = head.title()
                pend = []
                continue
            if lead >= 30 or (re.search(r"D\.O\.[CP]|I\.G\.[TP]", s) and "," not in s):
                region, pend = s, []
                continue
            pend.append(s)
            continue
        txt = clean_space(" ".join(pend + [m.group("t")]))
        pend = []
        if not txt:
            continue
        price = parse_price(m.group("p"))
        fmt_src = txt
        txt = re.sub(r"(?i)\s*\b\d{1,2}(?:[.,]\d)?\s*(?:cl|lt)\s*$", "", txt)
        if "," in txt:
            wine, prod = txt.rsplit(",", 1)
        elif re.search(r"\. [A-Z]", txt):
            wine, prod = txt.rsplit(". ", 1)
        else:
            m2 = re.match(rf"^(.*?(?:{YEAR_RX.pattern}))\s+(.+)$", txt)
            wine, prod = (m2.group(1), m2.group(2)) if m2 and not txt.startswith("Ch") else (txt, None)
        if GLASS_RX.search(section):
            continue
        rows.append(_mk(venue_id, section or "Vini", wine, prod, price, fmt_src, region=region))
    return _dedupe(rows)


# ==========================================================================
# 1594 La Notizia 94 (Napoli): 'Title      22' then 'Appellation – ... – Producer'
# ==========================================================================
NOTIZIA_HEAD = re.compile(r"^(?:Bollicine|Campania Rossi|Campania Bianchi|Rosati|Calici|Birra|Liquori)$")


def b25_notizia_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    items, section, col = [], "", None
    for line in _lines(raw):
        s = clean_space(line)
        if not s:
            continue
        if NOTIZIA_HEAD.match(s):
            section, col = s, None
            continue
        if section in ("Calici", "Birra", "Liquori"):
            continue
        m = re.match(r"^(\S.*?)\s{3,}(\d{1,3})$", line.strip())
        if m:
            c = len(line.rstrip())
            if col is not None and abs(c - col) > 2:
                section = "Vini"          # untitled pages (other Italian reds / whites): headings are images
            col = c
            items.append([section, m.group(1), parse_price(m.group(2)), []])
        elif items:
            items[-1][3].append(s)
    rows = []
    for section, title, price, desc in items:
        d = clean_space(" ".join(desc))
        parts = [p.strip() for p in re.split(r"\s[–-]\s?|\s?[–-]\s", d) if p.strip()]
        prod = parts[-1] if len(parts) > 1 else None
        first = parts[0] if parts else ""
        wine = first if title.lower() in first.lower() else clean_space(f"{first} {title}")
        rows.append(_mk(venue_id, section or "Vini", wine, prod, price, f"{title} {d}"))
    return _dedupe(rows)


# ==========================================================================
# 1597 Il Testardo (Bacoli): two-line blocks
#   'Label        Appellation      2023  11.5°  € 28'
#   'Producer     Grapes'
# extra vintages of the same wine on the following lines ('2019  14.0°  € 130').
# ==========================================================================
TESTARDO_SEC = re.compile(r"^(?:SPUMANTI|BIANCHI|ROSATI|ROSSI|DOLCI|PASSITI)\b")


def _cells(line: str) -> list[tuple[int, str]]:
    return [(m.start(), m.group(0).strip()) for m in re.finditer(r"\S+(?: \S+)*", line)]


def b25_testardo_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, section, region, block = [], "", None, None

    def flush():
        if not block:
            return
        firsts = [t for t in block["first"] if t]
        if not firsts or not block["prices"]:
            return
        label = " ".join(firsts[:-1]) if len(firsts) > 1 else firsts[0]
        prod = firsts[-1] if len(firsts) > 1 else None
        app = block["second"][0] if block["second"] else ""
        grapes = " ".join(block["second"][1:]) or None
        if not app or app.lower() in label.lower():
            wine = label
        elif label.lower() in app.lower():
            wine = app
        else:
            wine = clean_space(f"{app} {label}")
        for vint, price in block["prices"]:
            rows.append(_mk(venue_id, section, wine, prod, price, wine, region=region, grapes=grapes, vintage=vint))

    for line in _lines(raw):
        s = clean_space(line)
        if not s:
            flush()
            block = None
            continue
        if s.startswith("Legenda"):
            break
        if UPPER_HEAD.match(s) and not re.search(r"€|\d", s):
            flush()
            block = None
            if TESTARDO_SEC.match(s):
                section, region = s.title(), None
            else:
                region = s.title()
            continue
        cells = _cells(line)
        has_price = "€" in s
        col0 = cells[0][1] if cells and cells[0][0] < 3 and not re.match(r"^\d", cells[0][1]) else None
        if col0 and has_price and block and len([t for t in block["first"] if t]) >= 2:
            flush()
            block = None
        if block is None:
            if not (col0 and has_price):
                if col0 and not has_price and len(cells) == 1:
                    region = s           # sub-region ('Champagne - Montagne des Reims', 'Germania')
                continue
            block = {"first": [], "second": [], "prices": []}
        if col0:
            block["first"].append(col0)
        rest = [t for p, t in cells if p >= 3 or not col0]
        txt = [t for t in rest if not re.match(r"^(?:\d{4}|s\.?a\.?|\d{1,2}[.,]\d°|€.*|\d+°)$", t, re.I)]
        if txt:
            t0 = re.sub(r"\s+(?:\d{4}|s\.a\.?)\b.*$", "", txt[0])
            if t0:
                block["second"].append(t0)
        if has_price:
            m = re.search(r"€\s*(\d[\d.,]*)", s)
            y = YEAR_RX.search(" ".join(t for p, t in cells if p >= 3))
            block["prices"].append((int(y.group(0)) if y else None, parse_price(m.group(1))))
    flush()
    return _dedupe(rows)


# ==========================================================================
# 1640 Verdi Food Experience (Lecce): producer line, then
# 'Wine 2022 (grapes)      € 80,00'; centred section headings.
# ==========================================================================
def b25_verdi_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, section, region, prod, pend = [], "", None, None, ""
    for line in _lines(raw):
        s = clean_space(line)
        if not s or re.fullmatch(r"\d{1,3}|Verdi|Carta dei Vini", s):
            continue
        lead = len(line) - len(line.lstrip())
        m = EURO_END.match(s)
        if not m:
            if lead >= 6 and not re.search(r"[()]", s):
                section, region, prod, pend = s.title(), None, None, ""
            elif UPPER_HEAD.match(s) and re.search(r"[A-Z]{3}", s):
                region, prod, pend = s.title(), None, ""
            elif s.startswith("(") or s.endswith(")") or s[0].islower():
                if pend:
                    pend = ""
            elif s.count("(") > s.count(")"):
                pend = s
            else:
                prod, pend = s, ""
            continue
        txt = clean_space(f"{pend} {m.group('t')}")
        pend = ""
        wine = re.sub(r"\(.*?(?:\)|$)", " ", txt)
        grapes = (re.search(r"\((.*?)\)", txt) or [None, None])[1]
        if GLASS_RX.search(section):
            continue
        wine = re.sub(r"(?<=[a-z])(?=20[0-3]\d)", " ", wine)       # 'zero2022'
        rows.append(_mk(venue_id, section, wine, prod, parse_price(m.group("p")), txt, region=region,
                        grapes=grapes, vintage=find_vintage(re.sub(r"(?<=[a-z])(?=20[0-3]\d)", " ", txt))))
    return _dedupe(rows)


# ==========================================================================
# 1653 Truth (Aversa): 4-line blocks 'PRODUCER    90' / label /
# '2014 – AOC Champagne' / grapes. The section titles use a decorative font
# whose text layer is garbled, so the type comes from name and grapes.
# ==========================================================================
def b25_truth_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    blocks, region, glass = [], None, True
    for line in _lines(raw):
        s = clean_space(line)
        if not s:
            continue
        if glass:
            glass = s != "Champagne"          # the list opens with the by-the-glass page
            continue
        m = re.match(r"^([A-ZÀ-ÜŒ][A-ZÀ-ÜŒ0-9 &'’.,\-–]+?)\s{2,}(\d{1,4}(?:[.,]\d{2})?)$", s.replace("  ", "  ")) \
            or re.match(r"^([A-ZÀ-ÜŒ][A-ZÀ-ÜŒ0-9 &'’.,\-–]+?)\s+(\d{1,4}(?:[.,]\d{2})?)$", s)
        if m and re.search(r"[A-Z]{3}", m.group(1)):
            blocks.append({"prod": m.group(1), "price": parse_price(m.group(2)), "lines": [], "region": region})
            continue
        if UPPER_HEAD.match(s) and re.search(r"[A-Z]{4}", s) and not re.search(r"\d", s):
            region = s.title()
            continue
        if blocks and len(blocks[-1]["lines"]) < 3:
            blocks[-1]["lines"].append(s)
    rows = []
    for b in blocks:
        ls = b["lines"]
        if not ls:
            continue
        label = ls[0]
        vint_app = ls[1] if len(ls) > 1 else ""
        grapes = ls[2] if len(ls) > 2 else None
        m = re.match(r"^(\d{4}|s\.?\s?a\.?)\s*[-–]?\s*(.*)$", vint_app, re.I)
        app = m.group(2) if m else ""
        vint = int(m.group(1)) if m and m.group(1).isdigit() else None
        app = re.sub(r"^(?:DOCG|DOC|DOP|IGT|IGP|AOC|AOP|VSQ)\s+", "", app)
        wine = label if not app or app.lower() in label.lower() else f"{app} {label}"
        rows.append(_mk(venue_id, "", wine, b["prod"].title() if b["prod"].isupper() else b["prod"], b["price"],
                        " ".join([b["prod"]] + ls), region=b["region"], grapes=grapes, vintage=vint))
    return _dedupe(rows)


# ==========================================================================
# 1658 Casa del Nonno 13: columns 'Producer | Label | 2020 | € 50' with
# 'Place | grapes' below; centred page titles are sections, flush-left single
# cells regions. The by-the-glass pages come first and are skipped.
# ==========================================================================
def b25_nonno_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, section, region, last = [], "", None, None
    started = False
    lines = _lines(raw)
    titles = {clean_space(m.group(1)).lower() for l in lines for m in [re.match(r"^\s*pag\. \d+ (.+)$", l)] if m}
    for line in lines:
        s = clean_space(line)
        if not s or re.fullmatch(r"\d{1,3}", s):
            continue
        cells = _cells(line)
        if not line.startswith("pag.") and (s.lower() in titles or (
                len(cells) == 1 and cells[0][0] >= 8 and len(s) < 45
                and re.search(r"(?i)\b(?:rossi|bianchi|champagne|spumanti|bolle|rosa|rosati|dolci|passiti)\b", s))):
            s = re.sub(r"^Benvenuti ne\w* (?:Mondo dei )?", "", s)
            if re.search(r"(?i)champagne", s) and re.search(r"(?i)bianchi|rossi|rosa", section):
                region = s                     # still Coteaux Champenois inside the white / red pages
                continue
            section, region, last = s, None, None
            started = started or not GLASS_RX.search(s)
            continue
        if not started:
            started = s == "Spumanti Italia"
            if started:
                section = s
            continue
        m = re.search(r"€\s*(\d[\d.,]*)\s*$", s)
        if not m:
            if len(cells) == 1 and cells[0][0] == 0:
                region, last = s, None
            elif last is not None and len(cells) >= 2 and last.grapes is None:
                last.grapes = cells[-1][1]
            continue
        if GLASS_RX.search(section):
            continue
        body = [t for p, t in cells if not t.startswith("€")]
        vint = None
        if body and re.fullmatch(r"\d{4}|n\.?d\.?|s\.?a\.?", body[-1], re.I):
            vint = int(body[-1]) if body[-1].isdigit() else None
            body = body[:-1]
        if cells[0][0] > 3 or len(body) < 2:
            prod, label = (last.producer if last else None), " ".join(body)
        else:
            prod, label = body[0], " ".join(body[1:])
        label = re.sub(r"\s\b[A-Z]\d\b", " ", label)          # cellar bin codes 'C5', 'S6'
        last = _mk(venue_id, section, label, prod, parse_price(m.group(1)), s, region=region, vintage=vint)
        rows.append(last)
    return _dedupe(rows)


# ==========================================================================
# 1659 Casa Santoro (Benevento): 'Wine  2020  40' then 'Producer (grapes)';
# region labels in a left column. Only the sparkling and red pages carry a
# text title, so after the sparkling pages the type comes from name / grapes.
# ==========================================================================
def b25_santoro_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, section, region, cur = [], "", None, None
    for line in _lines(raw):
        s = clean_space(line)
        if not s:
            continue
        if s in ("Spumanti", "Rossi", "Bianchi", "Rosati", "Dolci"):
            section = "Spumanti" if s == "Spumanti" else ""
            cur = None
            continue
        cells = _cells(line)
        if cells and cells[0][0] == 0 and re.fullmatch(r"[A-Z][A-Z ’'.]+", cells[0][1]) and len(cells) > 1:
            region = cells[0][1].title()
            cells = cells[1:]
        if not cells:
            continue
        m = re.fullmatch(r"\d{1,3}(?:[.,]\d{1,2})?", cells[-1][1])
        if m and len(cells) >= 2:
            body = [t for _, t in cells[:-1]]
            vint = None
            if re.fullmatch(r"(?:19|20)\d{2}(?:/\d{2})?|nv", body[-1], re.I):
                v = body.pop()
                vint = int(v[:4]) if v[:4].isdigit() else None
            if body:
                cur = {"wine": " ".join(body), "price": parse_price(cells[-1][1]), "vint": vint,
                       "prod": None, "grapes": None, "region": region, "sec": section}
                rows.append(cur)
            continue
        if cur is not None and cur["prod"] is None and cur["grapes"] is None:
            t = " ".join(t for _, t in cells)
            g = re.search(r"\((.*?)(?:\)|$)", t)
            cur["grapes"] = g.group(1).strip() if g else None
            cur["prod"] = _tidy(t[:g.start()] if g else t) or None
    out = [_mk(venue_id, r["sec"], r["wine"], r["prod"], r["price"], r["wine"], region=r["region"],
               grapes=r["grapes"], vintage=r["vint"]) for r in rows]
    return _dedupe(out)


# ==========================================================================
# 1661 Antica Hostaria Massa (Caserta): 'Wine 2022     22' then
# 'grapes - alc. 13% - Producer'; spaced capitals 'V I N I   R O S S I' are
# sections (glasses, beer and spirits skipped).
# ==========================================================================
def b25_massa_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, section, region, cur = [], "", None, None
    for line in _lines(raw):
        s = clean_space(line)
        if not s or re.fullmatch(r"\d{1,3}", s):
            continue
        if re.fullmatch(r"(?:[A-Z] ){2,}[A-Z](?: {2,}(?:[A-Z] )*[A-Z])*", s.replace("   ", "  ")) or \
                re.fullmatch(r"(?:[A-Z]\s+){3,}[A-Z]", s):
            section = re.sub(r"\s{2,}", "_", line.strip()).replace(" ", "").replace("_", " ").title()
            region, cur = None, None
            continue
        if s.isupper() and len(s) < 30 and not re.search(r"\d", s):
            section, cur = s.title(), None            # 'BRANDY E COGNAC'
            continue
        if GLASS_RX.search(section) or SKIP_RX.search(section) or re.search(r"(?i)birr|distill|brandy", section):
            continue
        m = re.match(r"^(.*\S)\s{2,}(\d{1,4}(?:[.,]\d{1,2})?)$", s.strip()) or \
            re.match(r"^(.*\S)\s{2,}(\d{1,4}(?:[.,]\d{1,2})?)$", line.strip())
        if m:
            cur = {"wine": m.group(1), "price": parse_price(m.group(2)), "sec": section, "region": region,
                   "desc": None}
            rows.append(cur)
            continue
        if cur is not None and cur["desc"] is None and re.search(r"(?i)alc|%", s):
            cur["desc"] = s
            continue
        if len(s) < 40 and not re.search(r"\d", s):
            region, cur = s, None                       # 'Caserta', 'I bianchi'
    out = []
    for r in rows:
        d = r["desc"] or ""
        parts = [p.strip() for p in re.split(r"\s+-\s+|\s-|-\s", d) if p.strip()]
        prod = parts[-1] if len(parts) >= 2 and not re.search(r"(?i)alc|%", parts[-1]) else None
        grapes = parts[0] if parts else None
        out.append(_mk(venue_id, r["sec"], re.sub(r"[“”]|\bSA$", "", r["wine"]), prod, r["price"], r["wine"],
                       region=r["region"], grapes=grapes, fmt=375 if "Mezze" in r["sec"] else None))
    return _dedupe(out)


# ==========================================================================
# 1663 Hydra (Salerno): HTML wine list, <h2 id="zona-red::Langhe"> then
# <li class="tap-row"> with producer (bold) · wine, vintage, grapes — style, price.
# ==========================================================================
HYDRA_ZONE = {"sparkling": "Bollicine", "champagne": "Champagne", "white": "Bianchi", "red": "Rossi",
              "magnum": "Grandi formati", "rose": "Rosati", "sweet": "Dolci", "orange": "Orange"}


def b25_hydra_html(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for li in soup.find_all("li", class_="tap-row"):
        h2 = li.find_previous("h2")
        hid = (h2.get("id") or "") if h2 else ""
        zone, _, area = hid.partition("::")
        zone = zone.replace("zona-", "")
        if zone in ("glass", "spirit") or not zone:
            continue
        ps = li.find_all("p")
        if len(ps) < 2:
            continue
        head = ps[0]
        b = head.find("span", class_="font-bold")
        spans = [x for x in head.find_all("span", recursive=False)]
        wine = next((x.get_text(" ", strip=True) for x in spans if "text-ink" in (x.get("class") or [])
                     and "font-bold" not in (x.get("class") or [])), "")
        vint = next((x.get_text(strip=True) for x in spans if "tnum" in (x.get("class") or [])), "")
        prod = b.get_text(" ", strip=True) if b else None
        extra = ps[1].get_text(" ", strip=True) if len(ps) > 2 else ""
        price = parse_price(ps[-1].get_text(" ", strip=True))
        sec = HYDRA_ZONE.get(zone, zone.title())
        if area.lower().startswith("ros"):
            sec = "Rosati"
        txt = f"{wine} {vint} {extra}"
        rows.append(_mk(venue_id, sec, wine, prod, price, txt, region=area or None,
                        grapes=extra.split("—")[0].strip() or None, vintage=find_vintage(vint),
                        fmt=1500 if zone == "magnum" and find_format(txt) == 750 else None))
    return _dedupe(rows)


# ==========================================================================
# 1677 Dimora Ulmo (Matera): 'WINE ’18 – Producer      € 85' + grapes line;
# upper-case sections, magnums on the 'FORMATI DIVERSI' pages.
# ==========================================================================
ULMO_SEC = re.compile(r"^(?:BOLLICINE|CHAMPAGNE|ROSÉ|VINI [A-ZÀ-Ü ]+|FORMATI DIVERSI)$")


def b25_ulmo_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, section, region, fmt = [], "", None, None
    for line in _lines(raw):
        s = clean_space(line)
        if not s:
            continue
        if ULMO_SEC.match(s):
            section, region, fmt = s.title(), None, None
            continue
        if re.fullmatch(r"Magnum|Jeroboam|Mezza bottiglia|Mezze bottiglie", s, re.I):
            fmt = 1500 if s.lower() == "magnum" else 3000 if s.lower() == "jeroboam" else 375
            continue
        if UPPER_HEAD.match(s) and not re.search(r"\d|€", s):
            region = s.title()
            continue
        m = EURO_END.match(s)
        if not m or GLASS_RX.search(s):
            continue
        txt = m.group("t")
        if re.search(r"\s[–-]\s?(?=[A-Z])|\*–", txt):
            wine, prod = re.split(r"\s?\*?[–-]\s?(?=[A-Z][^–]*$)", txt, maxsplit=1) if re.search(
                r"\s?\*?[–-]\s?(?=[A-Z][^–]*$)", txt) else (txt, None)
        else:
            wine, prod = txt, None
        wine = _cap(wine)
        price = parse_price(m.group("p").replace("O", "0"))
        rows.append(_mk(venue_id, section, wine.replace("*", ""), prod, price, txt, region=region, fmt=fmt))
    return _dedupe(rows)


# ==========================================================================
# 1696 The Vinum Senses (Ortona): PRODUCER heading, then
# '•  Wine “Label” | BIO | 2018     39 EURO' with grapes on the next line.
# ==========================================================================
VINUM_SEC = re.compile(r"^(?:BOLLICINE|VINI [A-Z ]+|ORANGE WINE|DISTILLATI|BIRRE|LIQUORI|.*CALIC.*)$")


def b25_vinum_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [clean_space(l) for l in _lines(raw)]
    lines = [l for l in lines if l and not re.fullmatch(r"\d{1,3}", l)]
    rows, section, region, prod = [], "", None, None
    started = False
    for i, s in enumerate(lines):
        if not started:
            started = s == "BOLLICINE" and "...." not in s
            section = "Bollicine"
            continue
        if VINUM_SEC.match(s):
            section, region, prod = s.title(), None, None
            continue
        if s.startswith("•"):
            m = re.match(r"^•\s*(.*?)\s+(\d[\d.,]*)\s*EURO$", s)
            if not m or GLASS_RX.search(section) or SKIP_RX.search(section):
                continue
            parts = [p.strip() for p in m.group(1).split("|")]
            wine = parts[0]
            vint = next((int(p) for p in parts[1:] if re.fullmatch(r"(?:19|20)\d{2}", p)), None)
            fmt_src = " ".join(parts)
            nxt = lines[i + 1] if i + 1 < len(lines) else ""
            grapes = nxt.split("|")[0].strip() if "alc" in nxt else None
            rows.append(_mk(venue_id, section, wine.replace("“", "").replace("”", ""), prod,
                            parse_price(m.group(2)), fmt_src, region=region, grapes=grapes, vintage=vint))
            continue
        if UPPER_HEAD.match(s.replace("’", "'")) or s.isupper():
            nxt = lines[i + 1] if i + 1 < len(lines) else ""
            if nxt.startswith("•"):
                prod = _cap(s)
            else:
                region, prod = s.title(), None
    return _dedupe(rows)


# ==========================================================================
# 1697 Gaonas (Martina Franca): 'Wine igt   2022 Producer    45' or, under a
# centred 'Producer (Place)' heading, 'Wine    2008    550'; grapes in
# brackets on the next line, extra vintages below.
# ==========================================================================
GAONAS_SEC = re.compile(r"(?i)bolle|bollicin|champagne|altre maison|bianchi|rosati|rossi|dolci|passiti")
G_VINT = r"(?:19|20)\d{2}|S\.A\.?|s\.a\.?|\d{3}"


def b25_gaonas_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, section, region, hprod, last = [], "", None, None, None
    fmt_block = None
    for line in _lines(raw):
        s = clean_space(line)
        if not s or re.fullmatch(r"\d{1,3}", s):
            continue
        lead = len(line) - len(line.lstrip())
        if lead >= 12 and not re.search(r"\s{2,}\d+$", line):
            if s == "I grandi formati":
                fmt_block = 1500
            elif GAONAS_SEC.search(s) and "(" not in s:
                section, region, hprod, last = s, None, None, None
                if not re.search(r"grandi formati", s, re.I) and fmt_block and not s.startswith(("Le bolle", "I ")):
                    fmt_block = None
            elif "(" in s:
                hprod, last = _tidy(s.split("(")[0]), None
            else:
                region, hprod, last = s, None, None
            continue
        if s.startswith("(") or lead > 0:
            m = re.search(rf"(?:^|\s)({G_VINT})\s+(?:\([^)]*\)\s+)?(\d{{2,4}})$", s)
            if last and m:
                v = m.group(1)
                rows.append(_mk(venue_id, last.section, last.wine, last.producer, parse_price(m.group(2)),
                                last.raw, region=last.region, grapes=last.grapes, fmt=last.format_ml,
                                vintage=int(v) if re.fullmatch(r"(?:19|20)\d{2}", v) else None))
            if last and s.startswith("(") and last.grapes is None:
                last.grapes = s[1:].split(")")[0]
                if re.search(r"(?i)\bsake\b", last.grapes):
                    rows = [r for r in rows if r is not last]
            continue
        l = line.strip()
        mb = re.match(rf"^(?P<w>.+?)\s{{2,}}(?P<v>{G_VINT})\s{{2,}}(?P<pr>\d{{2,4}})$", l)
        ma = re.match(rf"^(?P<w>.+?)\s{{2,}}(?P<v>{G_VINT})\s+(?P<p>\S.*?)\s{{2,}}(?P<pr>\d{{2,4}})$", l)
        mc = re.match(r"^(?P<w>.+?)\s{2,}(?P<p>[A-ZÀ-Ü]\S.*?)\s{2,}(?P<pr>\d{2,4})$", l)
        m = mb or ma or mc
        if not m:
            continue
        d = m.groupdict()
        prod = d.get("p") or hprod
        v = d.get("v") or ""
        vint = int(v) if re.fullmatch(r"(?:19|20)\d{2}", v) else None
        fmt = None if find_format(d["w"]) != 750 else fmt_block
        last = _mk(venue_id, section, d["w"], prod, parse_price(d["pr"]), d["w"], region=region, vintage=vint,
                   fmt=fmt)
        if last:
            rows.append(last)
    return _dedupe(rows)


# ==========================================================================
# 1686 Lu Carratino (Trivento): producer line, then 'Wine DOC   € 15,00'.
# The 'ti'/'tt' ligatures have no text in the -layout output, so the PDF is
# read with -raw, where they come as separate lines and are glued back.
# Whites and reds are mixed under each producer (type from the name).
# ==========================================================================
LIG = re.compile(r"(?:ti|tt|tti|ff|fi|fl|ffi|ft|fft)")
JOIN_SPACE = re.compile(r"^(?:[A-ZÀ-Ü0-9“\"(]|(?:di|del|della|dei|da|in|al|alle|sui|su|lt)\b)")


def _raw_lines(raw: bytes) -> list[str]:
    src = _pdf_text(raw, layout="raw").splitlines()
    out, i = [], 0
    while i < len(src):
        t = src[i].strip()
        if LIG.fullmatch(t) and out and i + 1 < len(src):
            nxt = src[i + 1].strip()
            out[-1] = out[-1] + t + (" " if JOIN_SPACE.match(nxt) else "") + nxt
            i += 2
            continue
        out.append(src[i].strip())
        i += 1
    return out


def b25_carratino_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [l for l in _raw_lines(raw) if l]
    rows, section, prod = [], "", None
    started = False
    for i, s in enumerate(lines):
        if not started:
            started = s.startswith("Spumanti Metodo classico")
            section = "Spumanti"
            continue
        if re.match(r"(?i)^vini .*passiti", s):
            section = "Passiti"
            continue
        if s == "Champagne":
            section, prod = "Champagne", None
            continue
        m = EURO_END.match(s)
        if not m:
            if re.match(r"^(?:Abruzzo|Sicilia|Campania|Umbria|Toscana|Trentino|Puglia|Piemonte|Vini )", s) \
                    and section in ("Spumanti", "Champagne"):
                section = ""                 # still wines start after the sparkling pages
            nxt = lines[i + 1] if i + 1 < len(lines) else ""
            if EURO_END.match(nxt) and len(s) > 2 and not re.fullmatch(r"\d+ \d+", s):
                if re.search(r" [-–] |\(", s) and section in ("Spumanti", "Champagne"):
                    section = ""             # still-wine producers carry '- Village -'
                prod = _tidy(re.sub(r"\s*[-–(].*$", "", s)) or s
            continue
        txt = m.group("t")
        if GLASS_RX.search(txt):
            continue
        rows.append(_mk(venue_id, section, re.sub(r"(?i)\blt\s*[\d,.]+|\bmagnum\b", " ", txt), _cap(prod or "") or None,
                        parse_price(m.group("p")), txt))
    return _dedupe(rows)


# ==========================================================================
# 1596 Buatta (Napoli): cartaweb.php, .tipologia h2 > .azienda h3 > .vino
# ('.nome-vino' name + price, '.meta' grapes). The vintage is commented out.
# ==========================================================================
def b25_buatta_html(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for tip in soup.select("div.tipologia"):
        h2 = tip.find("h2")
        section = h2.get_text(" ", strip=True) if h2 else ""
        prod = None
        for el in tip.find_all("div", class_=["azienda", "vino"]):
            if "azienda" in el.get("class", []):
                h3 = el.find("h3")
                prod = h3.get_text(" ", strip=True) if h3 else None
                continue
            nv = el.find("div", class_="nome-vino")
            if not nv:
                continue
            divs = nv.find_all("div", recursive=False)
            if len(divs) < 2:
                continue
            wine = divs[0].get_text(" ", strip=True)
            price = parse_price(divs[1].get_text(" ", strip=True))
            meta = el.find("div", class_="meta")
            grapes = meta.get_text(" ", strip=True).split("•")[0].strip() if meta else None
            rows.append(_mk(venue_id, section, wine, prod, price, wine, grapes=grapes))
    return _dedupe(rows)


# ==========================================================================
# 1598 Coevo (Bacoli): coevomenu.it, section.cv-category > div.cv-zone >
# div.cv-wine with name / producer / denomination / grapes / details (vintage).
# ==========================================================================
def _strip_prod(wine: str, prod: str | None) -> str:
    if prod and wine.lower().startswith(prod.lower() + " ") and len(wine) > len(prod) + 3:
        return wine[len(prod):].strip()
    return wine


def b25_coevo_html(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for cat in soup.select("section.cv-category"):
        h2 = cat.find("h2")
        ctitle = h2.get_text(" ", strip=True) if h2 else ""
        if GLASS_RX.search(ctitle):
            continue
        fmt = 1500 if re.search(r"(?i)magnum|formati", ctitle) else 375 if re.search(r"(?i)mezze", ctitle) else None
        for w in cat.select("div.cv-wine"):
            g = lambda c: (w.find("span", class_=c).get_text(" ", strip=True) if w.find("span", class_=c) else "")
            zone = w.find_parent("div", class_="cv-zone")
            ztitle = zone.find("h3").get_text(" ", strip=True) if zone and zone.find("h3") else ""
            section = ztitle if fmt else ctitle
            region = None if fmt else (ztitle or None)
            prod = g("cv-wine__producer") or None
            name = _strip_prod(g("cv-wine__name"), prod)
            den = g("cv-wine__denomination")
            wine = name if not den or den.lower() in name.lower() else f"{name} {den}"
            det = g("cv-wine__details")
            f = fmt if fmt and find_format(name) == 750 else None
            rows.append(_mk(venue_id, section, wine, prod, parse_price(g("cv-wine__price")), f"{name} {det}",
                            region=region, grapes=g("cv-wine__grapes") or None, vintage=find_vintage(det), fmt=f))
    return _dedupe(rows)


# ==========================================================================
# 1654 Pepe in Grani (Caiazzo): one long menu page; the bottle list follows
# 'Vini in bottiglia': name / 'Producer, 2021, region, grapes' / '€' / price,
# sections 'Spumanti', 'Vini Bianchi'..., each closed by 'indietro'.
# ==========================================================================
def _text_lines(raw: bytes) -> list[str]:
    soup = _soup(raw)
    for t in soup(["script", "style", "noscript"]):
        t.decompose()
    return [clean_space(l) for l in soup.get_text("\n").splitlines() if clean_space(l)]


def b25_pepe_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _text_lines(raw)
    try:
        start = lines.index("Vini in bottiglia", lines.index("Vini in bottiglia") + 1)
    except ValueError:
        return []
    rows, section = [], ""
    i = start
    while i < len(lines):
        s = lines[i]
        if s in ("Caffè e digestivi",) or (s == "indietro" and i + 1 < len(lines) and not re.match(
                r"^(?:Spumanti|Per gli amanti|Vini )", lines[i + 1])):
            break
        if re.match(r"^(?:Spumanti|Per gli amanti dello Champagne|Vini [A-Z][a-z]+)$", s):
            section = "Champagne" if "Champagne" in s else s
        elif s == "€" and i + 1 < len(lines) and i >= 2:
            price = parse_price(lines[i + 1])
            name, desc = lines[i - 2], lines[i - 1]
            prod = desc.split(",")[0].strip() if "," in desc else None
            grapes = desc.split(",")[-1].strip() if "," in desc else None
            vint = find_vintage(desc)
            rows.append(_mk(venue_id, section, name, prod, price, f"{name} {desc}", grapes=grapes, vintage=vint))
            i += 2
            continue
        i += 1
    return _dedupe(rows)


# ==========================================================================
# PrestaShop miniatures whose theme puts the producer in '.brand-prod' /
# '.manufacturer' and the price in [itemprop=price] (Piaceri DiVini, Centro
# Bibite). Pages come from shops.prestashop_fetch (section[data-cat]).
# ==========================================================================
def b25_presta_brand(venue_id: str, raw: bytes) -> list[WineRow]:
    from .shops import _is_not_wine
    soup = _soup(raw)
    rows = []
    for blk in soup.select("section[data-cat]") or [soup]:
        cat = blk.get("data-cat", "") if blk is not soup else ""
        for a in blk.select("article.js-product-miniature, article.product-miniature"):
            t = a.select_one(".product-title")
            if not t:
                continue
            title = clean_space(t.get_text(" "))
            href = (t.find("a") or a.find("a") or {}).get("href", "") if t else ""
            path_cat = re.sub(r"[-_]", " ", (re.search(r"https?://[^/]+/([^/]+)/\d+-", href or "") or [None, ""])[1])
            if _is_not_wine(title, cat) or re.search(r"(?i)confezion|cassett|box|regalo|degustazion|kit\b", title):
                continue
            b = a.select_one(".brand-prod, .product-brand, .manufacturer-name, .product-manufacturer")
            prod = clean_space(b.get_text(" ")) if b else None
            if prod and re.search(r"(?i)fine wines|distribu", prod):
                prod = None
            pe = a.select_one("[itemprop=price], .price, .product-price")
            price = parse_price(pe.get("content") or pe.get_text()) if pe is not None else None
            wine = title
            if not prod and re.search(r"\s[-–]\s[A-Z][^-–]+$", title):
                wine, prod = re.split(r"\s[-–]\s(?=[A-Z][^-–]+$)", title, maxsplit=1)
            elif prod:
                wine = clean_space(re.sub(r"(?i)\s*\b" + re.escape(prod) + r"\b\s*", " ", title)) or title
            section = cat if re.search(r"(?i)ross|bianc|rosat|spumant|champ|bollic|dolc|passit", cat) else path_cat or cat
            rows.append(_mk(venue_id, section, _cap(wine), prod, price, title))
    return _dedupe(rows)


# ==========================================================================
# 1667 Ristorante del Natale – Abete Bianco (Camigliatello): <details
# class="vini-cat"> with <li><span class="nome">Producer — Wine<small>
# appellation · grapes</small></span><span class="anno">2019</span><b>180</b>.
# The first block is the glass selection.
# ==========================================================================
def b25_abete_html(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for det in soup.select("details.vini-cat"):
        tit = det.select_one(".vini-tit")
        sotto = det.select_one(".vini-sotto")
        section = tit.get_text(" ", strip=True) if tit else ""
        if GLASS_RX.search(section + " " + (sotto.get_text(" ", strip=True) if sotto else "")) or \
                re.search(r"(?i)selezione al calice|in rotazione", det.get_text(" ")[:300]):
            continue
        region = None
        for el in det.find_all(["li", "h3", "h4", "p"]):
            if el.name != "li":
                if el.name in ("h3", "h4"):
                    region = el.get_text(" ", strip=True)
                continue
            nome = el.select_one(".nome")
            if not nome:
                continue
            small = nome.find("small")
            sub = small.get_text(" ", strip=True) if small else ""
            if small:
                small.extract()
            head = nome.get_text(" ", strip=True)
            prod, _, wine = head.partition(" — ")
            if not wine:
                prod, wine = None, head
            anno = el.select_one(".anno")
            b = el.find("b")
            price = parse_price(b.get_text()) if b else None
            app = sub.split("·")[0].strip()
            grapes = sub.split("·")[1].strip() if "·" in sub else None
            if re.search(r"(?i)esaurit", head + sub):
                continue
            if not app or app.lower() in wine.lower() or re.match(r"(?i)^(?:rosso|bianco|rosato)$", app):
                full = wine
            elif wine.lower() in app.lower():
                full = app
            else:
                full = f"{wine} {app}"
            rows.append(_mk(venue_id, section, full, prod, price, f"{head} {sub}", region=region, grapes=grapes,
                            vintage=find_vintage(anno.get_text() if anno else "")))
    return _dedupe(rows)


# ==========================================================================
# 1664 Mood Steakhouse (Salerno): div.mve-main-block (h2 = category) >
# section (h3 = region) > div.mve-menu-row (name / '2024 PRODUCER' / price).
# 'Alla Mescita', beer, alcohol-free and after-dinner blocks are skipped.
# ==========================================================================
def b25_mood_html(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows, prev = [], ""
    for blk in soup.select("div.mve-main-block"):
        h2 = blk.find("h2")
        cat = h2.get_text(" ", strip=True) if h2 else ""
        if GLASS_RX.search(cat) or re.search(r"(?i)mescita|birr|zero alco|fine pasto|distill|cocktail", cat):
            continue
        if re.search(r"(?i)ross|bianc|rosat|spumant|champagne", cat):
            prev = cat
        else:
            cat = f"{prev} {cat}".strip()            # 'Francia' after 'Vini Rossi' / 'Vini Bianchi'
        for sec in blk.select("section.mve-menu-section"):
            h3 = sec.find("h3")
            region = h3.get_text(" ", strip=True) if h3 else None
            for r in sec.select("div.mve-menu-row"):
                g = lambda c: (r.select_one(c).get_text(" ", strip=True) if r.select_one(c) else "")
                name, pv = g(".mve-menu-name"), g(".mve-menu-producer")
                m = re.match(r"^((?:19|20)\d{2}|s\.?a\.?|n\.?v\.?)?\s*(.*)$", pv, re.I)
                vint = find_vintage(m.group(1) or "") if m else None
                prod = _cap(m.group(2)) if m and m.group(2) else None
                rows.append(_mk(venue_id, cat, _cap(name.replace("“", "").replace("”", "").replace('"', "")), prod,
                                parse_price(g(".mve-price-value")), name, region=region or None, vintage=vint))
    return _dedupe(rows)


# ==========================================================================
# 1671 Donna Nela (Polistena): WPBakery page. Sections 'Vini <span>Rossi
# Calabresi</span>' (36px titles), producers in red spans ('Producer – Place'),
# then 'Wine Producer 21' + '€ 25,00'. Struck-out wines (<del>) are sold out.
# ==========================================================================
def b25_donnanela_html(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    for t in soup(["script", "style", "noscript", "del", "s", "strike"]):
        t.decompose()
    for d in soup.find_all("div", style=re.compile(r"font-size:\s*36px")):
        d.string = "\n@@SEC@@ " + d.get_text(" ", strip=True) + "\n"
    for sp in soup.find_all("span", style=re.compile(r"#ff0000", re.I)):
        if sp.get_text(strip=True) and not re.search(r"€|\s\d{2}$", sp.get_text(" ", strip=True)):
            sp.string = "\n@@PROD@@ " + sp.get_text(" ", strip=True) + "\n"
    lines = [clean_space(l) for l in soup.get_text("\n").splitlines() if clean_space(l)]
    rows, section, prod, pend, on = [], "", None, [], False
    for s in lines:
        if s.startswith("@@SEC@@"):
            section, prod, pend = s[8:].strip(), None, []
            on = not GLASS_RX.search(section) and not re.search(r"(?i)birr|amar|distill|cocktail", section)
            continue
        if not on:
            continue
        if s.startswith("@@PROD@@"):
            prod, pend = s[9:].split(" – ")[0].strip(), []
            continue
        m = re.fullmatch(r"€\s*(\d[\d.,]*)\s*/?", s)
        if m:
            if pend:
                txt = re.sub(r"\s*€\s*$", "", " ".join(pend))
                vm = re.search(r"\s(\d{2})$", txt)
                vint = 2000 + int(vm.group(1)) if vm and int(vm.group(1)) <= 30 else (
                    1900 + int(vm.group(1)) if vm else None)
                wine = txt[:vm.start()] if vm else txt
                if prod:
                    for p in {prod, *prod.split(" & ")}:
                        wine = re.sub(r"(?i)\s+" + re.escape(p) + r"\b", " ", wine)
                rows.append(_mk(venue_id, section, wine, prod, parse_price(m.group(1)), txt, vintage=vint))
            pend = []
            continue
        if len(s) < 90:
            pend.append(s)
    return _dedupe(rows)


# ==========================================================================
# Plain HTML lists read as text lines around the price line:
#   'name / € price / producer'  (Drogheria Culinaria, Meraki)
#   'NAME / "PRODUCER" / € price' (Osteria al Borgo)
# Lines left over that name a wine type are section headings.
# ==========================================================================
PRICE_LINE = re.compile(r"^€\s*(\d[\d.,]*)(?:\s*[-–]?\s*CAL\.?\s*€\s*\d[\d.,]*)?\s*(?:€\s*\d[\d.,]*)?$", re.I)
SEC_WORDS = re.compile(r"(?i)\b(?:ross[oi]|bianch[oi]|rosat[oi]|ros[èé]|bollicine|spumanti|champagne|dolci|passiti|"
                       r"orange|macerati|frizzanti|vini)\b")
IT_REGIONS = re.compile(r"\s+(?:Basilicata|Puglia|Sicilia|Toscana|Campania|Piemonte|Abruzzo|Calabria|Veneto|Trentino|"
                        r"Lombardia|Sardegna|Emilia-Romagna|Emilia Romagna|Friuli|Marche|Umbria|Lazio|Molise|Liguria|"
                        r"Alto Adige|Valle d.Aosta|Francia|Germania|Spagna)(?:\s*€\s*[\d.,]+)?$")


def _triplets(venue_id: str, lines: list[str], order: str, stop: re.Pattern | None = None) -> list[WineRow]:
    rows, section = [], ""
    pidx = [i for i, l in enumerate(lines) if PRICE_LINE.match(l)]
    pset = set(pidx)
    role: dict[int, str] = {}
    for i in pidx:
        if order == "npp":
            if i - 1 >= 0 and i - 1 not in pset:
                role[i - 1] = "name"
            if i + 1 < len(lines) and i + 1 not in pset and i + 2 not in pset:
                role[i + 1] = "prod"
        else:                                  # 'nPp': name, producer, price
            if i - 1 >= 0 and i - 1 not in pset:
                if i - 2 >= 0 and i - 2 not in pset and not SEC_WORDS.fullmatch(lines[i - 2]) \
                        and not (lines[i - 2].isupper() and SEC_WORDS.search(lines[i - 2]) and len(lines[i - 2]) < 25):
                    role[i - 2], role[i - 1] = "name", "prod"
                else:
                    role[i - 1] = "name"
    cur = None
    for i, l in enumerate(lines):
        if stop and stop.search(l) and i not in role:
            break
        r = role.get(i)
        if i in pset:
            if cur and not (GLASS_RX.search(section) or SKIP_RX.search(section)):
                cur["price"] = parse_price(PRICE_LINE.match(l).group(1))
                rows.append(cur)
            if order != "npp":
                cur = None
            continue
        if r == "name":
            cur = {"wine": l, "prod": None, "sec": section}
        elif r == "prod" and rows and order == "npp":
            rows[-1]["prod"] = l
        elif r == "prod" and cur:
            cur["prod"] = l
        elif r is None and len(l) < 60 and (SEC_WORDS.search(l) or l.isupper()):
            section = l
    out = []
    for r in rows:
        prod = r["prod"]
        if prod:
            prod = IT_REGIONS.sub("", prod).replace('"', "").strip(' “”')
            prod = _cap(prod) if prod.isupper() else (prod.title() if prod.islower() else prod)
        wine = _cap(r["wine"].replace('"', "")) if r["wine"].isupper() else r["wine"]
        out.append(_mk(venue_id, r["sec"], wine, prod or None, r["price"], r["wine"]))
    return _dedupe(out)


def b25_drogheria_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _text_lines(raw)
    start = lines.index("Carta dei Vini", 5) if "Carta dei Vini" in lines[5:] else 0
    return _triplets(venue_id, lines[start + 1:], "npp")


def b25_meraki_html(venue_id: str, raw: bytes) -> list[WineRow]:
    return _triplets(venue_id, _text_lines(raw)[1:], "npp")


def b25_borgo_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _text_lines(raw)
    start = next((i for i, l in enumerate(lines) if l.startswith("Ultimo Aggiornamento")), 0)
    return _triplets(venue_id, lines[start + 1:], "nPp", stop=re.compile(r"(?i)^(?:birre|distillati|bevande|acqua)"))


# ==========================================================================
# 1675 UVA – Enoteca Regionale della Calabria: Elementor/JetEngine listing;
# h2 = type, each item = h3 'Producer Wine ...' + excerpt (grapes) + price.
# Every item is printed twice (desktop / mobile). Producer via the shared
# lexicon. Cocktail and Distillati blocks are skipped.
# ==========================================================================
def b25_uva_html(venue_id: str, raw: bytes) -> list[WineRow]:
    from .shops import _producer_lexicon, _producer_from_text
    soup = _soup(raw)
    items, section = [], ""
    for el in soup.find_all(["h2", "div"]):
        if el.name == "h2":
            section = el.get_text(" ", strip=True)
            continue
        if "jet-listing-grid__item" not in (el.get("class") or []):
            continue
        if re.search(r"(?i)cocktail|distillat", section):
            continue
        h = el.find("h3")
        if not h:
            continue
        title = h.get_text(" ", strip=True)
        exc = el.select_one(".elementor-widget-theme-post-excerpt")
        pr = [d.get_text(" ", strip=True) for d in el.select(".elementor-widget-text-editor")]
        price = next((parse_price(t) for t in pr if "€" in t), None)
        items.append((section, title, exc.get_text(" ", strip=True) if exc else None, price))
    lex = _producer_lexicon([t for _, t, _, _ in items])
    rows = []
    for section, title, grapes, price in items:
        wine, prod = _producer_from_text(title, "", lex)
        if prod and (not title.lower().startswith(prod.lower()) or
                     re.fullmatch(r"(?i)cantina|cantine|tenuta|cascina|marchesi|azienda|cognac|rum|gin", prod)):
            wine, prod = title, None
        wine = _cap(wine) if wine.isupper() else wine
        prod = _cap(prod) if prod and prod.isupper() else prod
        rows.append(_mk(venue_id, section, wine.replace('"', ""), prod, price, title, grapes=grapes))
    return _dedupe(rows)


# ==========================================================================
# 1660 La Vista – Villa Traiano (Benevento): wines inside the menu page,
# 'Bollicine — Italia' headings, then 'Wine - Producer' / '€50' (price
# printed twice). Producer order varies, so the full line is the wine name.
# Stops at 'Vini al Calice' (glasses) / 'Carta dei Distillati'.
# ==========================================================================
def b25_traiano_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _text_lines(raw)
    try:
        start = [i for i, l in enumerate(lines) if l == "Carta dei Vini"][1]
    except IndexError:
        return []
    rows, section, last, prev_price_of = [], "", None, None
    for l in lines[start + 1:]:
        if re.match(r"(?i)^(?:vini al calice|carta dei distillati)", l):
            break
        if " — " in l or l in ("Rosé", "Vini da Meditazione"):
            section, last = l, None
            continue
        m = re.fullmatch(r"€\s*(\d[\d.,]*)", l)
        if m:
            if last is not None and prev_price_of is not last:
                rows.append(_mk(venue_id, section, last, None, parse_price(m.group(1)), last))
                prev_price_of = last
            continue
        if l != "*" and len(l) < 100:
            last = None if l == "Vintage" else l          # bare 'Vintage' sub-line: no full name
    return _dedupe(rows)


# ==========================================================================
# 1683 Terra Satis (Castel Lagopesole): the homepage embeds the whole cellar
# as <script id="wine-data" type="application/json"> (name, producer,
# region, price, type, glass, out). Glass pours and sold-out wines dropped.
# ==========================================================================
def b25_satis_html(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    tag = soup.find("script", id="wine-data")
    if not tag:
        return []
    rows = []
    for e in json.loads(tag.string or "[]"):
        if e.get("glass") or e.get("out"):
            continue
        desc = e.get("description") or ""
        gm = re.search(r"(?i)\bUVE\s*[:;]?\s*(.+?)(?=\s+(?:REGIONE|GRADAZIONE|ALCOL|ANNO)\b|$)", desc)
        am = re.search(r"(?i)\bANNO\s*[:;]?\s*((?:19|20)\d{2})", desc)
        price = (e["cents"] / 100) if e.get("cents") else parse_price(e.get("price") or "")
        rows.append(_mk(venue_id, e.get("type") or "", e.get("name") or "", e.get("producer") or None, price,
                        f"{e.get('name')} · {e.get('producer')}", region=e.get("region") or None,
                        grapes=gm.group(1).strip()[:80] if gm else None,
                        vintage=int(am.group(1)) if am else None))
    return _dedupe(rows)


# ==========================================================================
# 1689 Amiro (Napoli): Elementor page, 'VINI ROSSI' headings, then
# 'Wine “Producer”' / region / '€24'. The producer is inside the quotes only
# sometimes, so the line stays the wine name. Cocktail bar excluded.
# ==========================================================================
def b25_amiro_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _text_lines(raw)
    rows, section, buf = [], None, []
    for l in lines:
        if re.fullmatch(r"(?:VINI [A-Z]+|CHAMPAGNE E BOLLICINE|COCKTAIL BAR|DOVE SIAMO|CONTATTI)", l):
            section, buf = l, []
            continue
        if not section or re.search(r"COCKTAIL|DOVE|CONTATTI", section):
            continue
        m = re.fullmatch(r"€\s*(\d[\d.,]*)", l)
        if m:
            if buf:
                wine = buf[0].replace("“", "").replace("”", "").replace("‘", "").replace('"', "")
                region = buf[1] if len(buf) > 1 else None
                rows.append(_mk(venue_id, section.title(), wine, None, parse_price(m.group(1)), " ".join(buf),
                                region=region))
            buf = []
            continue
        buf.append(l)
    return _dedupe(rows)


# ==========================================================================
# 1691 La Brasa (Napoli): div.cv-category (h2 title) > div.cv-zone (h3 zone)
# > div.cv-wine with name / producer / denomination / grapes / details
# ('2021 | legno | 14% vol.') / price. Glasses, cocktails, spirits and
# liqueur categories are skipped.
# ==========================================================================
def b25_brasa_html(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for cat in soup.select(".cv-category"):
        t = cat.select_one(".cv-category__title")
        section = t.get_text(" ", strip=True) if t else ""
        if GLASS_RX.search(section) or re.search(r"(?i)calice|cocktail|distillat|liquor|amari|grappa|dolci", section):
            continue
        for w in cat.select("div.cv-wine"):
            zone = w.find_parent("div", class_="cv-zone")
            zt = zone.select_one(".cv-zone__title") if zone else None
            g = lambda c: (w.select_one(c).get_text(" ", strip=True) if w.select_one(c) else "")
            name, prod, den, grapes, det = (g(".cv-wine__name"), g(".cv-wine__producer"),
                                            g(".cv-wine__denomination"), g(".cv-wine__grapes"),
                                            g(".cv-wine__details"))
            name = name.replace('"', "").strip()
            if not prod:                       # 'Producer "Wine" 2023, Italia' style lines
                name = re.sub(r",\s*[A-Z][a-zà-ü]+$", "", name)
            dn = re.sub(r"(?i)\s+(?:docg?|igt|igp|dop|aoc|doca?)$", "", den)
            wine = name if not den or den.lower() in name.lower() else (
                den if dn.lower() == name.lower() or name.lower() in den.lower() else f"{name} {den}")
            vint = find_vintage(det.split("|")[0]) if det else find_vintage(name)
            region = zt.get_text(" ", strip=True) if zt else None
            rows.append(_mk(venue_id, section, wine, prod or None, parse_price(g(".cv-wine__price")),
                            f"{name} {prod} {den} {det}", region=region,
                            grapes=grapes.split("|")[0].strip() or None, vintage=vint))
    return _dedupe(rows)


# ==========================================================================
# 1674 Enoteca Regionale della Calabria (Cosenza): shops.woo_store JSON.
# Each product category is the producer; colour / type are attributes; the
# shop shows no prices (price "0").
# ==========================================================================
def b25_enoreg_json(venue_id: str, raw: bytes) -> list[WineRow]:
    data = json.loads(raw)
    rows = []
    for p in data.get("products", []):
        if not p.get("in_stock", True):
            continue
        at = p.get("attributes") or {}
        col = " ".join(at.get("Colore") or [])
        tip = " ".join(at.get("Tipologia") or [])
        if re.search(r"(?i)liquor|distillat|amaro|grappa|olio|confez|box", col + " " + tip + " " + p.get("name", "")):
            continue
        section = {"Fermo": "", "": ""}.get(tip, tip)
        section = clean_space(f"{section} {col}") or "Vini"
        prod = (p.get("categories") or [None])[0]
        if prod and re.search(r"(?i)^(?:vini|uncategori|senza categ)", prod):
            prod = None
        name = clean_space(re.sub(r"<[^>]+>", " ", p.get("name") or ""))
        name = _cap(name) if name.isupper() else name
        if prod:
            name = re.sub(r"(?i)\s*[-–]?\s*\b" + re.escape(prod) + r"\b", "", name).strip() or name
        den = clean_space(re.sub(r"<[^>]+>", " ", p.get("desc") or ""))
        wine = f"{name} {den}" if den and len(den) < 50 and "%" not in den and den.lower() not in name.lower() else name
        price = parse_price(p.get("price") or "")
        if price is not None and p.get("minor"):
            price = price / (10 ** int(p["minor"])) if price > 0 else None
        rows.append(_mk(venue_id, section, wine, prod, price or None, p.get("name") or "",
                        region=" ".join(at.get("Provincia") or []) or None))
    return _dedupe(rows)


# ==========================================================================
# 1669 Bob Alchimia a Spicchi (Montepaone): section.wine-group (eyebrow =
# area, h3 = type) > article.tasting-item: h4 wine, .tasting-price,
# p.wine-details 'Producer 2023, grapes, place, province'. Only the wine
# list (#carta-vini) is read: beers, cocktails and spirits are other blocks.
# ==========================================================================
def b25_bob_html(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    root = soup.find(id="carta-vini") or soup
    rows = []
    for grp in root.select("section.wine-group"):
        eb = grp.select_one(".eyebrow")
        h3 = grp.find("h3")
        section = h3.get_text(" ", strip=True) if h3 else ""
        if GLASS_RX.search(section) or re.search(r"(?i)birr|cocktail|distill|amari", section):
            continue
        area = eb.get_text(" ", strip=True).title() if eb else None
        for it in grp.select("article.tasting-item"):
            h4 = it.find("h4")
            pr = it.select_one(".tasting-price")
            det = it.select_one(".wine-details")
            if not h4:
                continue
            d = det.get_text(" ", strip=True) if det else ""
            first, _, rest = d.partition(",")
            m = re.match(r"^(.*?)\s+((?:19|20)\d{2})(?:\s+e\s+(?:19|20)\d{2})?\s*(.*)$", first)
            if m:
                prod, vint, extra = m.group(1), int(m.group(2)), m.group(3)
                grapes = (extra or rest.split(",")[0]).strip()
            else:
                prod, vint = first, None
                grapes = rest.split(",")[0].strip()
                gm = re.match(r"^(.*?)\s+((?:Gaglioppo|Magliocco|Greco|Zibibbo|Malvasia|Mantonico|Nerello|Aglianico|Glera|Chardonnay|Pinot|Nebbiolo|Sangiovese|Corvina)\b.*)$", prod)
                if gm:
                    prod, grapes = gm.group(1), gm.group(2)
            rows.append(_mk(venue_id, section, h4.get_text(" ", strip=True), prod.strip() or None,
                            parse_price(pr.get_text() if pr else ""), d, region=area, grapes=grapes or None,
                            vintage=vint))
    return _dedupe(rows)


# ==========================================================================
# 1679 Osteria L'Arco (Matera): Squarespace page, '" I ROSSI DI BASILICATA "'
# headings, then pairs 'Wine' / 'Producer<TAB>grapes denomination 14%'.
# No prices are published. Stops at '"IL BAR"'.
# ==========================================================================
def b25_arco_html(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    for t in soup(["script", "style", "noscript"]):
        t.decompose()
    lines = [l.strip() for l in soup.get_text("\n").splitlines() if l.strip()]
    rows, section, name, fmt = [], None, None, None
    for l in lines:
        h = re.fullmatch(r'["“]\s*(.+?)\s*["”]', l)
        if h:
            if re.search(r"(?i)\bbar\b", h.group(1)):
                break
            if re.search(r"(?i)formato piccolo", h.group(1)):
                fmt = 375
            else:
                section, fmt = clean_space(h.group(1)).title(), None
            name = None
            continue
        if not section:
            continue
        if "\t" not in l:
            name = l if name is None else None
            continue
        if not name:
            continue
        parts = [p.strip() for p in l.split("\t") if p.strip()]
        if len(parts) >= 3:                    # 'Fuilot<TAB>Prunotto<TAB>Barbera doc': name continues
            name = name + parts[0] if name.endswith(" i") and parts[0][:1].islower() else f"{name} {parts[0]}"
            parts = parts[1:]
        prod = parts[0] if len(parts) > 1 else None
        rest = " ".join(parts[1:]) if len(parts) > 1 else parts[0]
        rest = re.sub(r"\s*\d{1,2}(?:[.,]\d)?\s*%$", "", rest).strip()
        if prod:
            prod = re.sub(r"^(?:Cant\.|Ten\.)\s*", lambda m: {"Cant.": "Cantina ", "Ten.": "Tenuta "}[m.group(0).strip()], prod)
        sec = "Vini di Basilicata" if re.search(r"(?i)bianchi e rosati", section) else section
        if sec != section and re.search(r"(?i)\bros[eéè]\b|rosato|aglianico", name + " " + l):
            sec = "Rosati di Basilicata"
        elif sec != section:
            sec = "Bianchi di Basilicata"
        rows.append(_mk(venue_id, sec + (" (375 ml)" if fmt else ""), name, prod, None, f"{name} {l}",
                        grapes=rest or None, fmt=fmt))
        name = None
    return _dedupe(rows)


# ==========================================================================
# 1690 El Poble (Napoli): Duda photo galleries, one per type, captions
# h3.caption-title (wine, format) + .caption-text (producer); 'Mostra altri'
# items are in the HTML already. No prices. 'Vini alla Spina' (draught) and
# glasses excluded.
# ==========================================================================
def b25_poble_html(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    head_rx = re.compile(r"^\s*Vini (?:Rossi|Bianchi|Rosati|alla Spina)\s*$")
    rows = []
    for cap in soup.select(".caption-container"):
        h = cap.select_one(".caption-title")
        if not h:
            continue
        sec = cap.find_previous(string=head_rx)
        section = sec.strip() if sec else ""
        if not section or re.search(r"(?i)spina", section) or GLASS_RX.search(section):
            continue
        t = cap.select_one(".caption-text")
        prod = t.get_text(" ", strip=True) if t else ""
        title = h.get_text(" ", strip=True).replace('"', "")
        if not title:
            continue
        wine = re.sub(r"(?i)\s*\b\d{3,4}\s*ml\b", "", title)
        rows.append(_mk(venue_id, section, wine, prod or None, None, title))
    return _dedupe(rows)


REGION_IMPORTERS = {
    "b25_fiorella_pdf": b25_fiorella_pdf,
    "b25_notizia_pdf": b25_notizia_pdf,
    "b25_testardo_pdf": b25_testardo_pdf,
    "b25_verdi_pdf": b25_verdi_pdf,
    "b25_truth_pdf": b25_truth_pdf,
    "b25_nonno_pdf": b25_nonno_pdf,
    "b25_santoro_pdf": b25_santoro_pdf,
    "b25_massa_pdf": b25_massa_pdf,
    "b25_hydra_html": b25_hydra_html,
    "b25_ulmo_pdf": b25_ulmo_pdf,
    "b25_vinum_pdf": b25_vinum_pdf,
    "b25_gaonas_pdf": b25_gaonas_pdf,
    "b25_carratino_pdf": b25_carratino_pdf,
    "b25_buatta_html": b25_buatta_html,
    "b25_coevo_html": b25_coevo_html,
    "b25_pepe_html": b25_pepe_html,
    "b25_presta_brand": b25_presta_brand,
    "b25_abete_html": b25_abete_html,
    "b25_mood_html": b25_mood_html,
    "b25_donnanela_html": b25_donnanela_html,
    "b25_drogheria_html": b25_drogheria_html,
    "b25_meraki_html": b25_meraki_html,
    "b25_borgo_html": b25_borgo_html,
    "b25_uva_html": b25_uva_html,
    "b25_traiano_html": b25_traiano_html,
    "b25_satis_html": b25_satis_html,
    "b25_amiro_html": b25_amiro_html,
    "b25_brasa_html": b25_brasa_html,
    "b25_enoreg_json": b25_enoreg_json,
    "b25_bob_html": b25_bob_html,
    "b25_arco_html": b25_arco_html,
    "b25_poble_html": b25_poble_html,
}
REGION_FETCHERS: dict = {}
