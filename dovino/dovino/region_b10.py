"""Importers for Paolo's list of new venues, batch 10 (Emilia-Romagna: Rimini,
Forlì, Cesena, Piacenza, Reggio Emilia, Parma). Sources are in
sources_b10.json (importer / fetcher names prefixed ``b10_``).

Every importer has the usual signature ``fn(venue_id, raw) -> list[WineRow]``
and is registered in ``REGION_IMPORTERS``; sources that need more than one
HTTP request have a fetcher in ``REGION_FETCHERS`` (``fn(list_url) -> bytes``)
that goes through ``shops._get`` (same UA, robots.txt checked for every URL,
401/403/429 -> Blocked) and ``roma._sleep_for`` (>= 1.5 s between requests).

Paolo's per-venue notes (skip glasses, carafes, half bottles, spirits, beer,
food, large formats where asked) are applied in each importer;
pipeline.keep_row removes the rest. Venues on EnoWeb, Shopify or the
WooCommerce Store API use existing importers.
"""
from __future__ import annotations

import dataclasses
import html as htmllib
import json
import re

import requests

from .model import WineRow
from .roma import ProducerSplitter, _sleep_for
from .shops import _get, _pdf_text, _soup, _shopify_base, _text
from .region_extra import _blob_pages, _mk, _pages_blob, _pget, _tidy
from .region_lombardia import shopify_lom, woo_store_lom
from .textutil import clean_space

YEAR = r"(?:19[4-9]\d|20[0-3]\d)"
YEAR_RX = re.compile(rf"(?<!\d){YEAR}(?!\d)")
SKIP_SEC = re.compile(r"(?i)calic|bicchier|by the glass|mescita|coravin|birr|beer|cocktail|distillat|spirit|liquor|"
                      r"amar[io]\b|grapp|whisk|\brum\b|\bgin\b|vodka|cognac|armagnac|analcol|soft drink|\bsake\b|"
                      r"sidr|cider|caff[eè]|\bacqu[ae]\b|tisan|vermouth|aperitiv|digestiv|caraff|sfus|"
                      r"vino della casa|vini della casa|sorsi selezionati|mezze bottiglie|half bottle")
NOT_WINE = re.compile(r"(?i)\bcidre?\b|\bsidro\b|vermouth|\bgin\b|amaro|grappa|birra|\bbeer\b|kombucha|analcol")


def _ny(s: str) -> str:
    """Name without vintages ('2019', '2015/2017') and NV marks."""
    s = re.sub(rf"(?<!\d){YEAR}\s*/\s*(?:{YEAR}|\d{{2}})(?!\d)", " ", s)
    s = YEAR_RX.sub(" ", s)
    s = re.sub(r"(?i)(?<!\w)(?:s\.\s?a\.?|s/a|n\.v\.)(?!\w)|\bS\.?A\.?$|\bSA\b", " ", s)
    return _tidy(re.sub(r"\(\s*\)", " ", s))


def _year(*texts: str | None) -> str | None:
    for t in texts:
        m = YEAR_RX.search(t or "")
        if m:
            return m.group(0)
    return None


def _p(s: str | None) -> float | None:
    """'€ 38.00' / '1.250,00' / '45' -> float."""
    if not s:
        return None
    t = re.sub(r"[€\s]|euro", "", s, flags=re.I).strip().rstrip(".,")
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?", t):
        t = t.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d+,\d{1,2}", t):
        t = t.replace(",", ".")
    try:
        v = float(t)
    except ValueError:
        return None
    return v if 0 < v < 20000 else None


def _sec(line: str) -> str | None:
    """Wine-type heading -> section name, else None."""
    t = line.lower()
    for rx, name in ((r"champagne", "Champagne"), (r"spumant|bollicin|bolle|metodo classico|sparkling|frizzant|vivac|"
                                                    r"\bbrut\b|trento ?doc|franciacorta|prosecco|\bcava\b|cr[eé]mant",
                                                    "Bollicine"),
                     (r"bianc|white", "Bianchi"),
                     (r"rosat|\bros[eéè]\b|ros[eéè]'?$", "Rosati"), (r"orange|macerat", "Orange"),
                     (r"dolc|passit|dessert|liquoros|muffat", "Dolci"),
                     (r"ross|\bred\b", "Rossi")):
        if re.search(rx, t):
            return name
    return None


def _fmt(*texts: str | None) -> int | None:
    t = " ".join(x for x in texts if x).lower()
    if re.search(r"magnum|1[,.]5\s*l|150\s*cl|1500\s*ml", t):
        return 1500
    if re.search(r"jeroboam|3\s*l(?:itri)?\b|300\s*cl", t):
        return 3000
    if re.search(r"\b0?[,.]375\b|37[,.]5\s*cl|375\s*ml|mezza bottiglia|\bhalf\b", t):
        return 375
    if re.search(r"\b0?[,.]5\s*l\b|50\s*cl|500\s*ml", t):
        return 500
    return None


def _lines(raw: bytes, layout: bool = True) -> list[str]:
    return [l.replace("\f", "").replace("\u00a0", " ").replace("\u200b", "").replace("\u200c", "").replace("\ufeff", "").rstrip()
            for l in _pdf_text(raw, layout).splitlines()]


def _left(line: str) -> str:
    """Leftmost column of a layout line (text before a run of 2+ spaces)."""
    return re.split(r"\s{2,}", line.strip())[0] if line.strip() else ""


# ==========================================================================
# 922 Il Gatto sull'Albicocco (Rimini): 'Wine  [tag]  2023   € 38.00' then
# 'Producer   grape'; Champagne grouped under 'Producer' + 'Region, village'.
# ==========================================================================
EURO_END = re.compile(r"€\s*(\d{1,4}(?:[.,]\d{2})?)\s*$")


def b10_gatto_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section = ""
    for page in _pdf_text(raw, True).split("\f"):
        lines = [l.replace("\u00a0", " ").rstrip() for l in page.splitlines()]
        if any(re.search(r"SORSI SELEZIONATI|ANALCOLICI|\bACQUA\b|Digestivi|\bGin\b", l) for l in lines[:12]):
            continue
        header = None
        nonblank = [i for i, l in enumerate(lines) if l.strip()]
        for k, i in enumerate(nonblank):
            l = lines[i]
            s = l.strip()
            nxt = lines[nonblank[k + 1]] if k + 1 < len(nonblank) else ""
            m = EURO_END.search(l)
            if not m:
                if s.isupper() or re.match(r"(?i)\s*(ros[eè]|metodo classico|champagne|giovane|maturo)\s*$", l):
                    sc = _sec(s)
                    if sc:
                        section = sc if not (section == "Champagne" and sc == "Bollicine") else section
                        if "CHAMPAGNE" in s.upper() and s.isupper():
                            section = "Champagne"
                    header = None
                elif not l.startswith(" ") and nxt and not nxt.startswith(" ") and not EURO_END.search(nxt) \
                        and "," in nxt and not re.search(r"\d", s):
                    header = _tidy(s)                      # champagne producer heading
                continue
            if re.search(r"Vino al momento", l) or not section:
                continue
            name = _left(l)
            if not name or name.startswith("€"):
                continue
            year = _year(l[:m.start()])
            prod = None
            if nxt and not EURO_END.search(nxt) and not nxt.startswith(" ") and not nxt.strip().isupper():
                prod = _left(nxt)
                if "," in prod and header is None and not lines[nonblank[k + 1]].startswith(" "):
                    prod = prod
            if not prod:
                prod = header
            if prod:
                prod = _tidy(re.split(r"\s*/\s*", prod)[0])
            name = re.sub(r"\b\d{2}%\s*Riserva\b", " ", name)
            rows.append(_mk(venue_id, section, _ny(name), prod, l, _p(m.group(1)), year=year or "-",
                            fmt=_fmt(name)))
    return rows


# ==========================================================================
# 924 Il Pesce Innamorato (Rimini): centred blocks 'WINE NAME 60' / [grape,
# region lines] / 'PRODUCER'; half bottles in their own section.
# ==========================================================================
def b10_pesce_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    blocks, cur = [], []
    head_rx = re.compile(r"^(?:VINI\b.*|.*\bWINES|MEZZE BOTTIGLIE|HALF BOTTLES|[A-Z ]+ / [A-Z ]+|CHAMPAGNE|"
                         r"PICCOLE MAISON.*|SMALL MAISONS.*)$")
    for l in _lines(raw):
        if head_rx.match(l.strip()):
            if cur:
                blocks.append(cur)
            blocks.append([l.strip()])
            cur = []
            continue
        if l.strip() and "\f" not in l:
            cur.append(l.strip())
        else:
            if cur:
                blocks.append(cur)
            cur = []
    if cur:
        blocks.append(cur)
    section, skip = "", False
    for b in blocks:
        pi = next((i for i, x in enumerate(b) if re.search(r"\s\d{2,4}$", x) and not re.search(r"\b(?:19|20)\d\d$", x)), None)
        if pi is None:
            head = " ".join(b)
            if any(x.isupper() for x in b) and len(head) < 120:
                sc = _sec(head)
                skip = bool(SKIP_SEC.search(head) or re.search(r"(?i)mezz|half|0[,.]375|37[,.]5", head))
                if sc:
                    section = sc
                elif re.search(r"\bVINI\b", head):
                    section = clean_space(b[0]).title()
            continue
        if skip or not section or len(b) < 2:
            continue
        m = re.search(r"^(.*?)\s(\d{2,4})$", b[pi])
        name = " ".join(b[:pi] + [m.group(1)])
        fmt = _fmt(name) or (1500 if re.search(r"(?i)magnum", " ".join(b[:pi])) else None)
        name = re.sub(r"(?i)^magnum\s+", "", name)
        prod = b[-1] if len(b) - 1 > pi else None
        grapes = " / ".join(b[pi + 1:-1]) or None
        rows.append(_mk(venue_id, section, _ny(name.title() if name.isupper() else name),
                        prod.title() if prod and prod.isupper() else prod, " | ".join(b), _p(m.group(2)),
                        grapes=grapes, fmt=fmt))
    return rows


# ==========================================================================
# 960 Osteria Don Abbondio (Forlì): 'Wine 2022 Producer €.23' then
# 'Zone – grape'; or 'Wine – Producer €.25'.
# ==========================================================================
def b10_donabbondio_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, title, prev_blank = "", None, True
    for l in _lines(raw):
        s = clean_space(l)
        if not s or re.search(r"Wondershare|filigrana|PDFelement|Rimuovi", s):
            prev_blank = prev_blank or not s
            continue
        m = re.search(r"^(.*?)\s*€\s*\.?\s*(\d{1,4}(?:[.,]\d{1,2})?)\s*$", s)
        if not m:
            if len(s) < 40 and not re.search(r"[–-]", s) and _sec(s) and len(s.split()) <= 4:
                section = _sec(s)
            elif len(s) < 40 and SKIP_SEC.search(s):
                section = ""
            elif prev_blank:
                title = s
            prev_blank = False
            continue
        prev_blank = False
        if not section:
            continue
        body = m.group(1)
        prod = None
        if re.match(r"(?i)(?:“[^”]*”\s*)?annata\b", body) and title:
            label = re.match(r"(“[^”]*”)", body)
            y = _year(body)
            wine, _, prod = title.partition(" - ")
            wine = (wine + " " + label.group(1)) if label else wine
            prod = prod or (wine if re.match(r"(?i)ch[aâ]teau", wine) else None)
            pr = _p(m.group(2))
            rows.append(_mk(venue_id, section, _ny(wine), prod, title + " | " + s, None if y and pr == float(y) else pr,
                            year=y or "-"))
            continue
        if re.search(r"\s[–-]\s", body):
            body, prod = re.split(r"\s+[–-]\s+", body, maxsplit=1)
            y = _year(prod) or _year(body)
            prod = _ny(prod)
        else:
            ym = list(re.finditer(rf"{YEAR}", body))
            y = ym[-1].group(0) if ym else None
            if ym:
                prod = body[ym[-1].end():]
                body = body[:ym[-1].start()]
        prod = _tidy(prod) if prod else None
        if not prod and re.match(r"(?i)ch[aâ]teau", body):
            prod = _ny(body)
        rows.append(_mk(venue_id, section, _ny(body), prod or None, s, _p(m.group(2)), year=y or "-", fmt=_fmt(body)))
    return rows


# ==========================================================================
# 995 Sant'Agostino (Piacenza): table 'PRODUCER  WINE  grapes  2023  95 €';
# a wine may wrap onto the next line, the producer is blank for the next
# wines of the same house; 'MAGNUM (1,5lt)' on the line below.
# ==========================================================================
def b10_santagostino_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, prod, last = "", None, None
    for l in _lines(raw):
        if not l.strip():
            continue
        m = re.search(r"^(.*?)\s{2,}(S\.A\.|(?:19|20)\d\d(?:\s*/\s*\d{2,4})?)\s+(\d{1,4}(?:[.,]\d{2})?)\s*€\s*$", l)
        if not m:
            s = l.strip()
            ind = len(l) - len(l.lstrip())
            if ind >= 24 and s.isupper() and not re.search(r"\s{3,}", s) and \
                    re.search(r"VINI|CHAMPAGNE|CREMANT|METODO CLASSICO|BOLLICINE|SPUMANTI|DESSERT|DOLCI", s):
                section = "" if SKIP_SEC.search(s) else (_sec(s) or "Vini")
                last = None
                continue
            if ind and last is not None and ind < 30:
                cont = _left(s)
                if re.match(r"(?i)magnum", cont):
                    last.format_ml = 1500
                    last = None
                elif cont and not cont.startswith("(") and cont == cont.upper():
                    last.wine = _tidy(last.wine + " " + cont.title())
                continue
            last = None
            continue
        cells = [c for c in re.split(r"\s{2,}", m.group(1).rstrip())]
        if not l.startswith(" "):
            prod = cells[0].strip()
            cells = cells[1:]
        else:
            cells = [c for c in cells if c]
        if not section or not cells:
            last = None
            continue
        wine = cells[0].strip()
        grapes = cells[1].strip() if len(cells) > 1 else None
        y = m.group(2)
        r = _mk(venue_id, section, _ny(wine.title()), prod.title() if prod and prod.isupper() else prod, l,
                _p(m.group(3)), year=y if y[0].isdigit() else "-", grapes=grapes)
        rows.append(r)
        last = r
    return rows


# ==========================================================================
# 1009 Vicolo del Gusto (Reggio Emilia): 'Wine   24' / grapes /
# 'Producer | Place - Province'.
# ==========================================================================
def b10_vicolo_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    lines = [clean_space(l) for l in _lines(raw)]
    lines = [l for l in lines if l]
    section = ""
    for i, l in enumerate(lines):
        if re.fullmatch(r"[A-ZÀ-Ü' ]{4,40}", l) and "GAMBERO" not in l:
            section = _sec(l) or ("" if re.search(r"VINI D|GAMBERO", l) is None and SKIP_SEC.search(l) else section)
            if re.search(r"(?i)dolc|passit", l):
                section = "Dolci"
            continue
        m = re.search(r"^(.{4,}?)\s+(\d{1,3}(?:[.,]\d{2})?)$", l)
        if not m or not section or YEAR_RX.fullmatch(m.group(2)):
            continue
        prod = None
        for j in range(i + 1, min(i + 4, len(lines))):
            if " | " in lines[j]:
                prod = lines[j].split(" | ")[0]
                break
            if re.search(r"\s\d{1,3}$", lines[j]):
                break
        if not prod:
            continue
        name = m.group(1)
        if NOT_WINE.search(name):
            continue
        rows.append(_mk(venue_id, section, _ny(name), prod, l, _p(m.group(2)), fmt=_fmt(name)))
    return rows


# ==========================================================================
# 1024 Enoteca Ombre Rosse (Parma): 'WINE (grapes) 2021 - Producer (Region) - € 29'
# ==========================================================================
def b10_ombrerosse_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, skip, main = "", True, ""
    for l in _lines(raw):
        s = clean_space(l)
        if not s:
            continue
        m = re.search(r"^(.*?)\s*[-–]?\s*€\s*(\d{1,4}(?:[.,]\d{2})?)\s*$", s)
        if not m:
            if l.startswith("    ") and len(s) < 70:
                if re.search(r"(?i)\b(?:bicchier\w*|calic\w*|distillat\w*|cocktails?|grandi formati|liquor\w*|grapp\w*|"
                             r"amar[io]|rum|whisk\w*|gin|birr\w*)\b", s):
                    skip = True
                    continue
                sc = _sec(s)
                if re.fullmatch(r"(?i)frizzanti", s):
                    section = "Bollicine"
                elif re.fullmatch(r"(?i)fermi", s):
                    section = main
                elif sc and (re.search(r"VINI|BOLLE|CHAMPAGNE", s) or main in ("Bollicine", "Champagne")):
                    if not (main == "Dolci" and "VINI" not in s):
                        section = main = sc
                        skip = False
            continue
        if skip or not section:
            continue
        body = re.sub(r"\(([^()]*)\)", lambda g: "(" + re.sub(r"\s*[-–]\s*", "/", g.group(1)) + ")", m.group(1))
        half = bool(re.search(r"½", body))
        body = re.sub(r"[-–]?\s*½\s*(?:bott\.?|litro)\s*", " ", body)
        parts = [p.strip() for p in re.split(r"\s+[-–]\s*|\s*[-–]\s+", body) if p.strip()]
        if len(parts) > 1 and len(re.findall(r"[“”\"]", parts[0])) % 2:
            parts = [parts[0] + " - " + parts[1]] + parts[2:]
        if not parts:
            continue
        up = re.match(r"^((?:[A-ZÀ-Ý'’&.\-]{2,}\s+)+)(?=\S*[a-zà-ÿ])", parts[0])
        if up and (section == "Champagne" or len(parts) == 1):
            parts = [parts[0][up.end():], up.group(1).title()]
        if len(parts) < 2:
            continue
        wine, prod = parts[0], " - ".join(parts[1:])
        fmt = 375 if half else _fmt(body)
        if fmt and fmt > 750:
            continue                                     # Paolo: no large formats
        prod = re.sub(r"\(\s*[^()]*\)\s*$", "", re.sub(r"(?i)\b1[,.]5\s*litri\b", "", prod))
        prod = re.sub(r"^\([^()]*\)\s*[-–]?\s*", "", prod.strip())
        if not _tidy(prod) and len(parts) > 2:
            continue
        y = _year(wine) or _year(prod)
        grapes = None
        g = re.search(r"\(([^()]*)\)", wine)
        if g:
            grapes = g.group(1)
            wine = wine[:g.start()] + " " + wine[g.end():]
        wine = re.sub(r"\[[^\]]*\]|Ⓢ|Ⓑ|Ⓝ|Ⓛ|Ⓡ", " ", wine)
        wine = re.sub(r"(?i)\b1[,.]5\s*litri\b", " ", wine)
        prod = _ny(re.sub(r"Ⓢ|Ⓑ|Ⓝ", " ", prod))
        if not prod or len(prod) > 60:
            continue
        rows.append(_mk(venue_id, section, _ny(wine), prod, s, _p(m.group(2)), year=y or "-", grapes=grapes, fmt=fmt))
    return rows


# ==========================================================================
# 1029 Opera Viva (Parma): from 'CARTA DEI VINI', 'Producer, village, region'
# headings then 'Wine (grapes)   65'.
# ==========================================================================
def b10_operaviva_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    lines = _lines(raw)
    start = next((i for i, l in enumerate(lines) if "CARTA DEI VINI" in l), None)
    if start is None:
        return rows
    section, prod, skip = "", None, False
    for l in lines[start + 1:]:
        s = clean_space(l)
        if not s:
            continue
        m = re.search(r"^(.*?)\s{2,}(\d{1,4}(?:[.,]\d{2})?)\s*$", l.strip())
        if not m:
            if l.startswith("     ") or s.isupper():
                if SKIP_SEC.search(s):
                    skip = True
                    continue
                sc = _sec(s)
                if sc:
                    section, skip, prod = sc, False, None
                continue
            if "," in s and len(s) < 90:
                prod = _tidy(s.split(",")[0])
            continue
        if skip or not section or not prod:
            continue
        body = m.group(1)
        grapes = None
        g = re.search(r"\(([^()]*)\)\s*$", body)
        if g:
            grapes, body = g.group(1), body[:g.start()]
        y = _year(body)
        rows.append(_mk(venue_id, section, _ny(body), prod, s, _p(m.group(2)), year=y or "-", grapes=grapes,
                        fmt=_fmt(body)))
    return rows


# ==========================================================================
# 1035 Ai Due Platani (Parma): 'Wine “Label” 2025   € 20,00' / 'Producer – Region' / 'grapes – abv'
# ==========================================================================
def b10_platani_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    lines = [clean_space(l) for l in _lines(raw)]
    lines = [l for l in lines if l]
    section = ""
    for i, l in enumerate(lines):
        m = re.search(r"^(.*?)\s*€\s*(\d{1,4}(?:[.,]\d{2})?)$", l)
        if not m:
            if l.isupper() or re.fullmatch(r"[A-ZÀ-Ü “”\"']+", l):
                section = _sec(l) or ("" if SKIP_SEC.search(l) else section)
            continue
        if not section or i + 1 >= len(lines):
            continue
        prod = re.split(r"\s*[–-]\s*", lines[i + 1])[0]
        if re.search(r"€", lines[i + 1]) or not prod:
            continue
        name = m.group(1)
        rows.append(_mk(venue_id, section, _ny(name), prod, l + " | " + lines[i + 1], _p(m.group(2)),
                        fmt=_fmt(name)))
    return rows


# ==========================================================================
# 994 Vecchia Piacenza: table Produttore | Zona | Vino | Uve | Anno | Prezzo.
# pdftotext without -layout gives one cell per paragraph, row by row.
# ==========================================================================
def b10_vecchiapc_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    text = _pdf_text(raw, False).replace("\f", "\n\n")
    cells = [clean_space(c) for c in re.split(r"\n\s*\n", text)]
    cells = [c for c in cells if c]
    section, pend = "", []
    HDR = {"Produttore", "Zona", "Vino", "Uve", "Anno", "Prezzo"}
    i = 0
    while i < len(cells):
        c = cells[i]
        if c in HDR:
            if c == "Produttore" and pend:
                sc = _sec(pend[-1]) or ("" if SKIP_SEC.search(pend[-1]) else None)
                if sc is not None:
                    section = sc
                elif re.search(r"(?i)\bvini\b|spumant|metodo", pend[-1]):
                    section = _sec(pend[-1]) or section
            pend = []
            i += 1
            continue
        yr = re.fullmatch(rf"(?:{YEAR}(?:\s*/?\s*{YEAR})?|S\.?A\.?|s\.a\.?|N\.?V\.?)", c)
        if yr and i + 1 < len(cells) and re.fullmatch(r"\d{2,4}", cells[i + 1]):
            parts = pend
            if len(parts) >= 4 and parts[:2] == parts[2:4]:
                parts = parts[2:]
            if len(parts) > 6 or any(re.fullmatch(rf"{YEAR}.*|\d{{2,4}}", x) for x in parts) or \
                    any(len(x) > 60 for x in parts):
                pend = []
                i += 2
                continue
            if len(parts) >= 5:
                prod, zone, wine, grapes = parts[0], parts[1], " ".join(parts[2:-1]), parts[-1]
            elif len(parts) == 4:
                prod, zone, wine, grapes = parts
            elif len(parts) == 3:
                prod, zone, wine, grapes = parts[0], parts[1], parts[2], None
            else:
                prod, zone, wine, grapes = None, None, " ".join(parts), None
            if section and wine and prod:
                rows.append(_mk(venue_id, section, _ny(wine), prod, " | ".join(pend + [c, cells[i + 1]]),
                                _p(cells[i + 1]), year=_year(c) or "-", grapes=grapes, region=zone, fmt=_fmt(wine)))
            pend = []
            i += 2
            continue
        pend.append(c)
        i += 1
    return rows



# ==========================================================================
# Wix "menu" widget (menu-item-title / -description / -price): 1028, 1038
# ==========================================================================
def _wix_menu_items(raw: bytes):
    soup = _soup(raw)
    for panel in soup.select('[role="tabpanel"]') or [soup]:
        label = clean_space(panel.get("aria-label") or "")
        for sec in panel.select(".menu-section"):
            st = sec.select_one(".menu-section-title")
            stitle = clean_space(st.get_text(" ")) if st else ""
            for it in sec.select(".menu-item"):
                t = it.select_one(".menu-item-title")
                d = it.select_one(".menu-item-description")
                pr = it.select_one(".menu-item-price-bottom") or it.select_one(".menu-item-price-top")
                yield (label, stitle, clean_space(t.get_text(" ")) if t else "",
                       clean_space(d.get_text(" ")) if d else "", clean_space(pr.get_text(" ")) if pr else "")


def _upper_prefix(title: str) -> tuple[str, str]:
    """'VERMENTINO "COSTA MARINA" COLLI DI LUNI 2023 Cantina Lambruschi' -> (wine, rest)."""
    toks = title.split()
    n = 0
    in_q = False
    for t in toks:
        q = t.count('"') + t.count("“") + t.count("”")
        core = re.sub(r"[^A-Za-zÀ-ÿ]", "", t)
        if in_q or q or not core or core.isupper() or re.fullmatch(r"(?i)d[i'’]|de|del|della|e|of", core) and n:
            n += 1
            if q % 2:
                in_q = not in_q
            continue
        break
    return " ".join(toks[:n]), " ".join(toks[n:])


def b10_gattamatta(venue_id: str, raw: bytes) -> list[WineRow]:
    """1028 Osteria La Gatta Matta (Parma): tabs by type, 'WINE "LABEL" Producer 2021'."""
    rows: list[WineRow] = []
    for label, stitle, title, desc, price in _wix_menu_items(raw):
        if SKIP_SEC.search(label + " " + stitle) or not title:
            continue
        section = _sec(stitle) if re.search(r"(?i)champagne|cremant", stitle) else (_sec(label) or _sec(stitle) or "Vini")
        year = _year(title)
        t = re.sub(r"(?i)cuv[ée]e\s+\d{4}\s*\+\s*vins? de r[eèé]serv\w*", " ", title)
        wine, prod = _upper_prefix(_ny(t))
        if not wine:
            wine, prod = _ny(t), ""
        prod = _tidy(re.sub(r"(?i)\b(?:SA|S\.A\.|cuv[ée]e)\b.*$", "", prod)) or None
        rows.append(_mk(venue_id, section, wine, prod, f"{title} | {desc} | {price}", _p(price), year=year or "-",
                        grapes=desc or None, fmt=_fmt(title)))
    return rows


def b10_oad(venue_id: str, raw: bytes) -> list[WineRow]:
    """1038 Officina Alimentare Dedicata (Parma): 'WINE 2023' / 'grapes | Producer (place)';
    passiti show '€ 7 / € 30' (glass / bottle)."""
    rows: list[WineRow] = []
    for label, stitle, title, desc, price in _wix_menu_items(raw):
        if SKIP_SEC.search(label + " " + stitle) or not title:
            continue
        section = _sec(label) or "Vini"
        grapes, _, prod = desc.rpartition(" | ") if " | " in desc else ("", "", desc)
        prod = _tidy(re.sub(r"\([^()]*\)\s*$", "", prod)) or None
        prices = re.findall(r"\d{1,4}(?:[.,]\d{1,2})?", price)
        bottle = _p(prices[-1]) if prices else None
        rows.append(_mk(venue_id, section, _ny(title), prod, f"{title} | {desc} | {price}", bottle,
                        year=_year(title) or "-", grapes=grapes or None, fmt=_fmt(title)))
    return rows


# ==========================================================================
# 1030 Hostaria Tre Ville (Parma): TablePress tables 'Region | Wine | Year | Producer | Price'
# under an <h2> heading; 'Vini alla mescita' (glass) skipped.
# ==========================================================================
def b10_treville(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    soup = _soup(raw)
    for tab in soup.select("table.tablepress"):
        h = tab.find_previous(["h2", "h3"])
        head = clean_space(h.get_text(" ")) if h else ""
        if SKIP_SEC.search(head):
            continue
        for tr in tab.select("tr"):
            c = [clean_space(td.get_text(" ")) for td in tr.select("td")]
            if len(c) < 5 or not c[1]:
                continue
            region, wine, year, prod, price = c[:5]
            if re.search(r"(?i)calice", price):
                continue
            section = _sec(head) or _sec(region) or "Vini"
            if re.search(r"(?i)territorio", head):
                section = _sec(region + " " + wine) or "Vini"
            rows.append(_mk(venue_id, section, _ny(wine), prod or None, " | ".join(c), _p(price),
                            year=_year(year) or "-", region=region.title() or None, fmt=_fmt(wine)))
    return rows


# ==========================================================================
# 965 Il Portico (Cesena): 'Wine – 75cl' / '€ 16,00' / 'Producer (Region)'
# ==========================================================================
def _text_lines(raw: bytes) -> list[str]:
    soup = _soup(raw)
    for t in soup(["script", "style", "noscript", "svg"]):
        t.decompose()
    return [x for x in (clean_space(l) for l in soup.get_text("\n").splitlines()) if x]


def b10_portico(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    lines = _text_lines(raw)
    section = ""
    for i, l in enumerate(lines):
        if re.fullmatch(r"[A-ZÀ-Ü ]{5,50}", l):
            section = "" if re.search(r"PRENOTA|SEGUICI|PRIVACY|COOKIE|ORARI", l) else (_sec(l) or "")
            continue
        m = re.match(r"^(.*?)\s*[–-]\s*(\d{2,3}(?:[.,]\d)?)\s*cl$", l)
        if not m or not section or i + 2 >= len(lines):
            continue
        cl = float(m.group(2).replace(",", "."))
        if cl < 70:
            continue                                     # Paolo: no half bottles
        price = _p(lines[i + 1]) if "€" in lines[i + 1] else None
        prod = re.sub(r"\s*\([^()]*\)\s*$", "", lines[i + 2])
        rows.append(_mk(venue_id, section, _ny(m.group(1)), prod or None, " | ".join(lines[i:i + 3]), price,
                        fmt=int(cl * 10)))
    return rows


# ==========================================================================
# 959 Ferri&Menta (Forlì): '– Wine 2019 – Producer 28€ [Magnum L 1,5 90€]'
# ==========================================================================
def b10_ferriementa(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    lines = _text_lines(raw)
    section = ""
    pending = ""
    for l in lines:
        if re.fullmatch(r"[A-ZÀ-Ü' ]{3,40}", l) or re.fullmatch(r"(?i)vini della casa", l):
            sc = "Rossi" if re.fullmatch(r"SANGIOVESE.*", l) else _sec(l)
            if sc or SKIP_SEC.search(l) or re.search(r"(?i)casa", l):
                section = "" if (SKIP_SEC.search(l) or re.search(r"(?i)casa", l)) else sc
            pending = ""
            continue
        if not section:
            continue
        if l.startswith("–") and not re.search(r"\d+\s*€", l):
            pending = l                                  # wrapped onto the next line
            continue
        if pending and l.startswith("–"):
            l = pending + " " + l.lstrip("– ")
        elif pending:
            l = pending + " " + l
        pending = ""
        m = re.match(r"^[–-]\s*(.*?)\s+(\d{1,4})\s*€(.*)$", l)
        if not m:
            continue
        body, price, tail = m.group(1), m.group(2), m.group(3)
        parts = [x for x in re.split(r"\s+[–-]\s+", body) if x]
        if len(parts) < 2:
            continue
        wine, prod = " – ".join(parts[:-1]), parts[-1]
        y = _year(wine)
        rows.append(_mk(venue_id, section, _ny(wine), _tidy(prod), l, _p(price), year=y or "-", fmt=_fmt(wine) or 750))
        mg = re.search(r"(?i)magnum[^0-9€]*?(?:1[,.]5\s*l?\s*)?(\d{2,4})\s*€", tail)
        if mg:
            rows.append(_mk(venue_id, section, _ny(wine), _tidy(prod), l, _p(mg.group(1)), year=y or "-", fmt=1500))
    return rows


# ==========================================================================
# 996 Bitter (Piacenza): Webflow collection items: h3 producer, h2 wine,
# year, grapes, region, price; the collection heading names the type.
# ==========================================================================
def b10_bitter(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    soup = _soup(raw)
    pane = soup.select_one('[data-w-tab="Vini"].w-tab-pane') or soup
    for it in pane.select(".w-dyn-item"):
        mw = it.select_one(".menuitemwrapper")
        if not mw:
            continue
        h3 = mw.select_one(".div-block-13 h3")
        h2 = mw.select_one(".div-block-13 h2")
        if not h3 or not h2:
            continue
        yr = mw.select_one(".text-block-3")
        yt = clean_space(yr.get_text(" ")) if yr else ""
        small = [clean_space(x.get_text(" ")) for x in mw.select(".div-block-14 h3")]
        price = it.select_one(".costs-and-allergeni .h2")
        head = it.find_previous(lambda t: t.name == "h3" and "center" in (t.get("class") or []))
        hs = clean_space(head.get_text(" ")) if head else ""
        if SKIP_SEC.search(hs):
            continue
        section = "Orange" if re.search(r"(?i)macera", yt) else (_sec(hs) or "Vini")
        if re.search(r"(?i)fine pasto", hs):
            section = "Dolci"
        wine = clean_space(h2.get_text(" "))
        rows.append(_mk(venue_id, section, _ny(wine), clean_space(h3.get_text(" ")) or None,
                        " | ".join([h3.get_text(), wine] + small), _p(price.get_text()) if price else None,
                        year=_year(yt, wine) or "-",
                        grapes=small[0] if small else None, region=small[1] if len(small) > 1 else None,
                        fmt=_fmt(wine) or 750))
    return rows


# ==========================================================================
# 997 KZero (Piacenza): schema.org Menu JSON-LD; wines are
# 'Wine " Label " di Producer ( place )'.
# ==========================================================================
def b10_kzero(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    txt = raw.decode("utf-8", "replace")
    secs = []
    for m in re.finditer(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', txt, re.S):
        try:
            d = json.loads(m.group(1))
        except ValueError:
            continue
        stack = [d]
        while stack:
            x = stack.pop()
            if isinstance(x, list):
                stack.extend(x)
            elif isinstance(x, dict):
                if x.get("@type") == "MenuSection":
                    secs.append(x)
                stack.extend(v for v in x.values() if isinstance(v, (list, dict)))
    seen = set()
    for sec in secs:
        name = clean_space(sec.get("name") or "")
        if re.search(r"(?i)della casa|calic|birr|mezz|cocktail|amar|distill|grapp|liquor|^dolci$|dessert", name):
            continue
        section = _sec(name)
        if not section and not re.search(r"(?i)gutturnio|ducato|vini|non solo", name):
            continue
        for it in sec.get("hasMenuItem") or []:
            n = clean_space(htmllib.unescape(it.get("name") or "")).replace("\u200c", "")
            price = (it.get("offers") or {}).get("price")
            n = re.sub(r"\(\s*bio\s*\)", " ", n, flags=re.I)
            if re.search(r"(?i)ducato", name):
                # 'VINI DEL DUCATO' items are one producer's wines, named in a sub-heading the menu data lacks
                rows.append(_mk(venue_id, _sec(n) or "Vini", _ny(re.sub(r"\bDOC\b", " ", n)), None, n,
                                float(price) if price else None))
                continue
            reg = re.search(r"\(([^()]*)\)?\s*$", n)
            core = n[:reg.start()] if reg else n
            qs = [i for i, ch in enumerate(core) if ch == '"']
            after = qs[-1] if len(qs) % 2 == 0 and qs else 0
            mm = None
            for mm in re.finditer(r"\s(?:di|del|della|dei|delle)\s", core):
                if mm.start() >= after:
                    break
            else:
                mm = None
            if mm is None:
                mm2 = re.search(r'"\s*([^"]+?)\s*"\s+(.+)$', core)
                if not mm2:
                    continue
                wine, prod = core[:mm2.end(1) + 1], mm2.group(2)
            else:
                wine, prod = core[:mm.start()], core[mm.end():]
            wine, prod = _tidy(wine), _tidy(prod)
            if re.search(r"(?i)0[,.]375|mezza", n) or (wine, prod) in seen:
                continue
            seen.add((wine, prod))
            wine = re.sub(r'\s*"\s*([^"]*?)\s*"\s*', r' "\1" ', wine).strip()
            sct = section or _sec(wine) or ("Rossi" if re.search(r"(?i)gutturnio|barbera|bonarda|pinot nero|cabernet", wine)
                                           else "Vini")
            rows.append(_mk(venue_id, sct, _ny(wine), prod, n, float(price) if price else None,
                            region=_tidy(reg.group(1)) if reg and reg.group(1) else None))
    return rows


# ==========================================================================
# 1031 / 1034 Playfun 'qrcode_wine' pages: 'Wine Producer 2023' / '€ 21,00'.
# ==========================================================================
def b10_playfun_quoted(venue_id: str, raw: bytes) -> list[WineRow]:
    """1034 Osteria del Teatro: same page, the producer is the last quoted name
    ('Langhe Nebbiolo el Sartù "Parusso" 2022')."""
    rows = b10_playfun(venue_id, raw)
    for r in rows:
        q = list(re.finditer(r'["“]\s*([^"“”]+?)\s*["”]', r.wine))
        if q:
            r.producer = _tidy(q[-1].group(1))
            r.wine = _tidy(r.wine[:q[-1].start()] + " " + r.wine[q[-1].end():])
            r.flags = [f for f in r.flags if f != "producer_missing"]
    return rows


def b10_playfun(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    lines = _text_lines(raw)
    start = next((i for i, l in enumerate(lines) if l == "Zulu" or l == "Yoruba"), 0)
    section, skip, buf = "", True, []
    for l in lines[start + 1:]:
        if re.fullmatch(r"€\s*\d{1,4}(?:[.,]\d{2})?", l):
            if buf and not skip and section:
                body = " ".join(buf)
                if not NOT_WINE.search(body):
                    fmt = _fmt(body)
                    body = re.sub(r"(?i)\bcl\s*0?[,.]\d+|\b0?[,.]375\b", " ", body)
                    y = _year(body)
                    rows.append(_mk(venue_id, section, _ny(re.sub(rf"{YEAR}\s*/\s*\d{{2}}", " ", body)), None, body,
                                    _p(l), year=y or "-", fmt=fmt))
            buf = []
            continue
        if l.isupper() and len(l) < 50:
            skip = bool(SKIP_SEC.search(l) or re.search(r"(?i)calice|birr|bevande|bibite|caff|acqu", l))
            section = _sec(l) or section
            buf = []
            continue
        if re.fullmatch(r"(?i)al calice|in bottiglia", l):
            skip = l.lower() == "al calice"
            buf = []
            continue
        if len(l) < 45 and re.fullmatch(r"(?i)(?:vini )?(?:bianchi|rossi|rosati|bollicine)[\w ]*|metodo (?:charmat|classico)", l):
            section = _sec(l) or section
            buf = []
            continue
        if re.fullmatch(r"(?i)bio|biologico|naturale", l):
            continue
        buf.append(l)
        buf = buf[-3:]
    return rows



# ==========================================================================
# Divi "restro menu" (el-drm-menu-item): 1011 Bistrot Canossa, 1032 Umami.
# ==========================================================================
def _drm_items(raw: bytes):
    soup = _soup(raw)
    head = ""
    for t in soup.find_all(True):
        cls = t.get("class") or []
        if t.name in ("h1", "h2", "h3", "h4", "h5") and "el-drm-menu-item-name" not in cls:
            txt = clean_space(t.get_text(" "))
            if txt and len(txt) < 60 and (_sec(txt) or SKIP_SEC.search(txt)):
                head = txt                               # type headings only, not regions
            continue
        if "el-drm-menu-item" in cls:
            n = t.select_one(".el-drm-menu-item-name")
            pr = t.select_one(".el-drm-menu-item-price")
            d = t.select_one(".el-drm-menu-item-desc")
            yield (head, clean_space(n.get_text(" ")) if n else "", clean_space(pr.get_text(" ")) if pr else "",
                   clean_space(d.get_text(" ")) if d else "")


def _drm(venue_id: str, raw: bytes, producer_of) -> list[WineRow]:
    rows: list[WineRow] = []
    section, skip = "", False
    last_head = None
    for head, name, price, desc in _drm_items(raw):
        if head != last_head:
            last_head = head
            if SKIP_SEC.search(head):
                skip = True
            elif _sec(head):
                section, skip = _sec(head), False
        if skip or not name or not section:
            continue
        prod, wine = producer_of(name, desc)
        if not wine or NOT_WINE.search(wine):
            continue
        rows.append(_mk(venue_id, section, _ny(wine), prod, f"{name} | {desc} | {price}", _p(price),
                        year=_year(name, desc) or "-", fmt=_fmt(name) or 750))
    return rows


def b10_canossa(venue_id: str, raw: bytes) -> list[WineRow]:
    """1011 Bistrot Canossa: desc '(12,5% vol.) - Producer, place, region'."""
    def prod(name, desc):
        d = re.sub(r"(?i)\([^()]*%[^()]*\)|\b\d+[.,]?\d*\s*%\s*vol\.?|\bvol\.?\s*\d+[.,]?\d*\s*%", " ", desc)
        d = re.sub(r"^[\s\-–.]+", "", d)
        p = _tidy(re.split(r"\s*[,–]\s*|\s+-\s+", d)[0])
        p = re.sub(r"(?i)^azienda agricola\s+", "", p)
        p = p.title() if p.isupper() else p
        return p or None, re.sub(r"^DALLA [A-Z]+:\s*", "", name)
    return _drm(venue_id, raw, prod)


def b10_umami(venue_id: str, raw: bytes) -> list[WineRow]:
    """1032 Umami Gastrobar: desc 'grapes … “PRODUCER”'."""
    def prod(name, desc):
        q = re.findall(r"[“\"]([^”\"]+)[”\"]", desc)
        p = _tidy(q[-1]) if q else None
        return (p.title() if p and p.isupper() else p), name
    return _drm(venue_id, raw, prod)


# ==========================================================================
# 1039 Parma Rotta: '.menu-list .item' with title / producer / year / price,
# '.section-section' type headings.
# ==========================================================================
def b10_parmarotta(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    soup = _soup(raw)
    title_h, sub, cat = "", "", ""
    bottles, magnums = set(), []
    for t in soup.select(".section-title, .section-section, .section-category, .menu-list .item"):
        cls = t.get("class") or []
        h = clean_space(t.get_text(" "))
        if "section-title" in cls:
            title_h, sub, cat = h, "", ""
            continue
        if "section-section" in cls:
            sub, cat = h, ""
            continue
        if "section-category" in cls:
            cat = h
            continue
        if re.search(r"(?i)mezze|37[.,]5", title_h) or SKIP_SEC.search(title_h + " " + sub):
            continue                                     # Paolo: no half bottles
        magnum = bool(re.search(r"(?i)magnum", title_h))
        section = ("Champagne" if re.search(r"(?i)champagne", cat) else None) or _sec(sub) or \
            (None if magnum else _sec(title_h)) or ("Bollicine" if re.search(r"(?i)franciacorta", cat) else "Vini")
        g = lambda c: clean_space(t.select_one("." + c).get_text(" ")) if t.select_one("." + c) else ""
        name, prod, year, price = g("title"), g("producer"), g("year"), g("price")
        fmt = 1500 if magnum else (_fmt(name) or 750)
        if fmt < 750:
            continue
        grapes = t.select_one("p")
        name = re.sub(r"\(\s*\d+[,.]?\d*\s*l\.?\s*\)", " ", name)
        if prod and name.lower().startswith(prod.lower() + " "):
            name = name[len(prod):]
        r = _mk(venue_id, section, _ny(name), prod or None, f"{name} | {prod} | {year} | {price}", _p(price),
                year=_year(year) or "-", grapes=clean_space(grapes.get_text(" ")) if grapes else None, fmt=fmt)
        if magnum:
            magnums.append(r)
        else:
            bottles.add((r.wine.lower(), (r.producer or "").lower()))
            rows.append(r)
    # Paolo: skip the magnums that repeat a bottle already on the list
    rows += [r for r in magnums if (r.wine.lower(), (r.producer or "").lower()) not in bottles]
    return rows



# ==========================================================================
# 1026 Locanda Sparafucile (Parma): 'Wine (grapes)   2013   Producer   300,00'.
# The large-format and half-bottle pages are skipped, as are repeats.
# ==========================================================================
def b10_sparafucile_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, skip, seen = "", True, set()
    item = re.compile(r"^(.*?)\s{2,}(S\.A\.|s\.a\.|(?:19|20)\d\d(?:/\d{2,4})?)\s{2,}(.+?)\s{2,}(\d{1,3}(?:\.\d{3})*,\d{2})\s*$")
    for l in _lines(raw):
        s = clean_space(l)
        if not s or re.search(r"Pagina \d|Pag\.", s):
            if re.search(r"Pag\.", s):
                break                                    # the index at the end
            continue
        m = item.match(l.strip())
        if not m:
            if re.search(r"(?i)grandi formati|mezze bottiglie", s):
                skip = True
            elif re.match(r"(?i)(?:vini|spumanti|champagne)\b", s) and len(s) < 45:
                section, skip = (_sec(s) or "Vini"), False
            continue
        if skip or not section:
            continue
        wine, year, prod, price = m.groups()
        if _fmt(wine) and _fmt(wine) != 750:
            continue
        wine = re.sub(r"\(.*$", "", wine)
        key = (_ny(wine).lower(), prod.lower(), year)
        if key in seen:
            continue                                     # Paolo: repeats
        seen.add(key)
        rows.append(_mk(venue_id, section, _ny(wine), _tidy(prod), s, _p(price), year=year if year[0].isdigit() else "-"))
    return rows


# ==========================================================================
# Several HTML pages ('url | url'): fetched politely, kept as a JSON blob.
# ==========================================================================
def b10_pages_fetch(list_url: str) -> bytes:
    s = requests.Session()
    pages = []
    for u in [x.strip() for x in list_url.split(" | ") if x.strip()]:
        r = _pget(u, s)
        pages.append({"url": u, "html": r.content.decode("utf-8", errors="replace")})
    return _pages_blob(pages)


def _fix_mojibake(t: str) -> str:
    """UTF-8 read as cp1252/latin-1 ('dâ€™Alba', 'TarÃ\xa0')."""
    if not re.search(r"Ã|â€|Â", t):
        return t
    for enc in ("cp1252", "latin-1"):
        try:
            return t.encode(enc).decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    out = re.sub(r"â€™|â€˜", "’", t)
    return re.sub(r"Ã(?:\xa0|\s|$)", "à ", out).strip()


def b10_meme(venue_id: str, raw: bytes) -> list[WineRow]:
    """1037 Meme (Parma): pages 'vini-bianchi' and 'vini-rossi'; each item has
    'REGION', '35.00 euro' and 'PRODUCER - Wine'."""
    rows: list[WineRow] = []
    for pg in _blob_pages(raw):
        url = pg.get("url", "")
        soup = _soup(pg["html"].encode())
        section = _sec(url.replace("-", " ")) or "Vini"
        for it in soup.select(".menu-item"):
            spans = it.select("span")
            pp = it.select_one("p")
            if not pp or len(spans) < 2:
                continue
            region = clean_space(spans[0].get_text(" "))
            price = clean_space(spans[1].get_text(" "))
            body = clean_space(_fix_mojibake(pp.get_text(" ")))
            parts = body.split(" - ")
            if len(parts) < 2:
                continue
            k = 1
            while k < len(parts) - 1 and parts[k].isupper():   # 'BOTT - GEYL - Alsazia - Wine'
                k += 1
            prod = "-".join(parts[:k])
            wine = " - ".join(parts[k:])
            if len(parts) - k >= 2 and len(parts[k]) < 20 and not re.search(r"\d", parts[k]):
                region, wine = parts[k], " - ".join(parts[k + 1:])
            sec = (_sec(wine) or "Bollicine") if re.search(r"(?i)spumant|brut|franciacorta|prosecco|champagne|trento|"
                                                          r"metodo classico|cr[eé]mant", wine) else section
            prod = re.sub(r"SIMÄ\x8d?IÄ\x8d?", "SIMČIČ", prod)
            rows.append(_mk(venue_id, sec, _ny(wine), prod.title() if prod.isupper() else prod, body, _p(price),
                            year=_year(wine) or "-", region=region.title() or None, fmt=_fmt(wine) or 750))
    return rows



# ==========================================================================
# 925 Il Pescato del Canevone (Rimini): UPPER type / region headings, a
# producer line, then 'Wine 2021 € 45,00' lines.
# ==========================================================================
def b10_canevone(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    lines = _text_lines(raw)
    section, prod = "", None
    for l in lines:
        if re.fullmatch(r"[A-Z0-9 ’'?&.,-]{3,40}", l):
            if SKIP_SEC.search(l) or re.search(r"PRIMA O DOPO|BIRRE", l):
                section = ""
            elif re.search(r"VINI|BOLLICINE|ORANGE|PASSITI|ROSATI|CHAMPAGNE", l):
                section = _sec(l) or "Vini"
            prod = None
            continue
        m = re.search(r"^(.*?)\s*€\s*(\d{1,4}(?:[.,]\d{2})?)\s*$", l)
        if not m:
            if len(l) < 50 and not re.search(r"\d", l):
                prod = l
            continue
        if not section or not prod:
            continue
        wine = m.group(1)
        fmt = _fmt(wine) or 750
        if fmt < 750:
            continue
        wine = re.sub(r"(?i)\(\s*1[,.]5\s*l\s*\)|\bmagnum\b|sboccatura\s+\d{4}", " ", wine)
        grapes = None
        g = re.search(r"\(([^()]*)\)", wine)
        if g and not re.search(r"\d", g.group(1)):
            grapes, wine = g.group(1), wine[:g.start()] + wine[g.end():]
        wine = re.sub(r"(?<=[a-z])(?=(?:19|20)\d\d\b)", " ", wine)
        rows.append(_mk(venue_id, section, _ny(wine), prod, l, _p(m.group(2)), year=_year(wine) or "-",
                        grapes=grapes, fmt=fmt))
    return rows



# ==========================================================================
# 1013 Amici del Rifugio Crucolo (Reggio Emilia): Dishcovery menu app. The
# app reads one public JSON document, /api/v3/restaurants/<hash>/static.
# Wines are the drink categories under 'CARTA DEI VINI': 'Wine 2025 - Producer'.
# ==========================================================================
def b10_dishcovery_fetch(list_url: str) -> bytes:
    m = re.search(r"/restaurants/([0-9a-f]{16,})", list_url)
    if not m:
        raise ValueError("no restaurant hash in " + list_url)
    s = requests.Session()
    r = _pget(f"https://dishcovery.menu/api/v3/restaurants/{m.group(1)}/static?lang=it", s)
    d = r.json()
    keep = {"menudrinkcategories": d.get("menudrinkcategories") or []}
    return json.dumps(keep, ensure_ascii=False).encode()


def b10_dishcovery(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    cats = json.loads(raw).get("menudrinkcategories") or []
    wine_root = {c["id"] for c in cats if re.search(r"(?i)carta dei vini|\bvini\b", c.get("name") or "")
                 and not c.get("parent_id")}
    seen = set()
    for c in cats:
        if c.get("parent_id") not in wine_root or c["id"] in seen:
            continue
        seen.add(c["id"])
        name = clean_space(c.get("name") or "")
        if SKIP_SEC.search(name) or re.search(r"(?i)buoni|mezze|375", name):
            continue
        magnum = bool(re.search(r"(?i)magnum|1[.,]5\s*l", name))
        section = "Dolci" if re.search(r"(?i)dessert", name) else ("Orange" if re.search(r"(?i)macerat", name)
                                                                  else _sec(name) or "Vini")
        for e in c.get("menuentries") or []:
            if not e.get("visible", 1):
                continue
            n = clean_space(htmllib.unescape(e.get("name") or ""))
            mm = list(re.finditer(r"\s+[-–]\s+|(?<=[)”\"])[-–]\s*", n))
            wine, prod = (n[:mm[-1].start()], n[mm[-1].end():]) if mm else (n, "")
            sec = (_sec(wine) or section) if magnum else section
            rows.append(_mk(venue_id, sec, _ny(re.sub(r"(?i)\b750\s*ml\b", " ", wine)), _tidy(prod) or None, n,
                            _p(e.get("price")), year=_year(wine) or "-", fmt=1500 if magnum else (_fmt(wine) or 750)))
    return rows



# ==========================================================================
# 1036 daMAT Bistrot (Parma): 'Wine   24,00 €' then 'Cantina Producer - place'
# (or the grapes), then grapes; 'mescita' (glass) lines skipped.
# ==========================================================================
def b10_damat_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    lines = [clean_space(l) for l in _lines(raw)]
    lines = [l for l in lines if l]
    section = ""
    for k, l in enumerate(lines):
        m = re.search(r"^(.*?)\s+(\d{1,4},\d{2})\s*€$", l)
        if not m:
            if len(l) < 40 and re.fullmatch(r"(?i)(?:vini \w+|bolle(?: metodo classico)?|bollicine|champagne|"
                                            r"vini? (?:dolci|da dessert)|passiti|(?:i )?vini alla mescita|al calice.*)", l):
                section = "" if SKIP_SEC.search(l) else (_sec(l) or "Vini")
            continue
        if not section:
            continue
        wine = m.group(1)
        if re.search(r"(?i)calice|mescita|bicchiere|^0[,.]\d+\s*lt?\b", wine):
            continue
        nxt = lines[k + 1] if k + 1 < len(lines) else ""
        prod = None
        if nxt and "€" not in nxt and "%" not in nxt and not re.search(r"(?i)^(?:selezione|vini|bolle)", nxt) \
                and len(nxt) < 70:
            prod = re.sub(r"^(?:Cantina|Az\.? ?Agr\.?)\s+", "", re.split(r"\s+[-–]\s+|,\s*", nxt)[0])
        y = _year(wine, nxt)
        rows.append(_mk(venue_id, section, _ny(wine), prod, l + " | " + nxt, _p(m.group(2)), year=y or "-",
                        fmt=_fmt(wine) or 750))
    return rows



# ==========================================================================
# Shopify, wine collections only ('url | url'): 1025 Drogheria Pedrelli,
# whose product types are generic ('Vini') and whose catalogue is mostly
# food and spirits. The collection name becomes the product type.
# ==========================================================================
def b10_shopify_colls_fetch(list_url: str) -> bytes:
    s = requests.Session()
    out, seen = [], set()
    for u in [x.strip() for x in list_url.split(" | ") if x.strip()]:
        base = _shopify_base(u)
        coll = re.search(r"/collections/([^/?#]+)", u)
        label = coll.group(1).replace("-", " ").title() if coll else ""
        for page in range(1, 40):
            r = _pget(f"{base}?limit=250&page={page}", s)
            prods = r.json().get("products", [])
            for p in prods:
                if p.get("id") in seen:
                    continue
                seen.add(p.get("id"))
                out.append({
                    "title": p.get("title"), "vendor": p.get("vendor"), "type": label or p.get("product_type"),
                    "tags": p.get("tags"), "handle": p.get("handle"),
                    "body": _text(p.get("body_html"))[:600],
                    "variants": [{"title": v.get("title"), "price": v.get("price"),
                                  "available": v.get("available")} for v in p.get("variants", [])],
                })
            if len(prods) < 250:
                break
    p0 = re.match(r"https?://[^/]+", list_url)
    return json.dumps({"source": (p0.group(0) if p0 else "") + "/products.json", "products": out},
                      ensure_ascii=False).encode()


def b10_shopify_colls(venue_id: str, raw: bytes) -> list[WineRow]:
    return shopify_lom(venue_id, raw)




# ==========================================================================
# Generic shop importers with Paolo's 'no magnums / no large formats' note
# (964 Cavour 55, 961 Gusto DiVino): bottles of 750 ml (and 500 ml dessert) only.
# ==========================================================================
_BIG_RX = re.compile(r"(?i)\bmagnum\b|jeroboam|mathusalem|\b(?:1[.,]5|3|5|6)\s*l(?:t|itri)?\b|\b(?:150|300)\s*cl\b")


def _clean_shop_name(r: WineRow) -> WineRow:
    """Shop titles carry the producer, the vintage and the size: 'Meletti
    Cavallari – ‘Borgeri’ Bolgheri bianco DOC 2024 – 0,75'."""
    w = r.wine
    w = re.sub(r"(?i)\s*[-–]?\s*\b0[,.]75\s*(?:l|lt|cl)?\b|\b75\s*cl\b|\b750\s*ml\b", " ", w)
    if r.vintage:
        w = re.sub(rf"\s*\b{r.vintage}\b", " ", w)
    w = re.sub(r"\s+[-–]\s*$", "", clean_space(w))
    if r.producer and re.search(r"\s[-–]\s", w):
        head, rest = re.split(r"\s+[-–]\s+", w, maxsplit=1)
        pw = {x for x in re.findall(r"\w+", r.producer.lower()) if len(x) > 2}
        hw = {x for x in re.findall(r"\w+", head.lower()) if len(x) > 2}
        if hw and hw <= pw:
            w = rest
    if w.isupper():
        w = w.title().replace("Doc", "DOC").replace("Docg", "DOCG").replace("Igt", "IGT")
    prod = r.producer.title() if r.producer and r.producer.isupper() else r.producer
    w = clean_space(w).strip(" -–")
    if w and (w != r.wine or prod != r.producer):
        r = dataclasses.replace(r, wine=w, producer=prod)
    return r


def _bottles_only(rows: list[WineRow]) -> list[WineRow]:
    return [_clean_shop_name(r) for r in rows
            if (r.format_ml or 750) <= 750 and not _BIG_RX.search(f"{r.wine} {r.raw}")]


def b10_shopify_750(venue_id: str, raw: bytes) -> list[WineRow]:
    return _bottles_only(shopify_lom(venue_id, raw))


def b10_woo_750(venue_id: str, raw: bytes) -> list[WineRow]:
    return _bottles_only(woo_store_lom(venue_id, raw))


REGION_IMPORTERS = {
    "b10_gatto_pdf": b10_gatto_pdf,
    "b10_pesce_pdf": b10_pesce_pdf,
    "b10_donabbondio_pdf": b10_donabbondio_pdf,
    "b10_santagostino_pdf": b10_santagostino_pdf,
    "b10_vicolo_pdf": b10_vicolo_pdf,
    "b10_ombrerosse_pdf": b10_ombrerosse_pdf,
    "b10_operaviva_pdf": b10_operaviva_pdf,
    "b10_platani_pdf": b10_platani_pdf,
    "b10_vecchiapc_pdf": b10_vecchiapc_pdf,
    "b10_gattamatta": b10_gattamatta,
    "b10_oad": b10_oad,
    "b10_treville": b10_treville,
    "b10_portico": b10_portico,
    "b10_ferriementa": b10_ferriementa,
    "b10_bitter": b10_bitter,
    "b10_kzero": b10_kzero,
    "b10_playfun_quoted": b10_playfun_quoted,
    "b10_playfun": b10_playfun,
    "b10_canossa": b10_canossa,
    "b10_umami": b10_umami,
    "b10_parmarotta": b10_parmarotta,
    "b10_sparafucile_pdf": b10_sparafucile_pdf,
    "b10_meme": b10_meme,
    "b10_canevone": b10_canevone,
    "b10_dishcovery": b10_dishcovery,
    "b10_damat_pdf": b10_damat_pdf,
    "b10_shopify_colls": b10_shopify_colls,
    "b10_shopify_750": b10_shopify_750,
    "b10_woo_750": b10_woo_750,
}
REGION_FETCHERS = {"b10_pages": b10_pages_fetch, "b10_dishcovery": b10_dishcovery_fetch,
                   "b10_shopify_colls": b10_shopify_colls_fetch}
