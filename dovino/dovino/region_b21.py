"""Importers for batch 21 of Paolo's list of December 2026 (Umbria, Marche,
Rome; census numbers 1476-1521). Sources are in sources_b21.json (ids
``n<census>_<slug>``).

Every importer has the usual signature ``fn(venue_id, raw) -> list[WineRow]``
and is registered in ``REGION_IMPORTERS`` under a ``b21_`` name; fetchers
(``fn(list_url) -> bytes``) are in ``REGION_FETCHERS``. Requests go through
region_extra._pget (robots.txt checked, >= 1.5 s between requests).

Paolo's per-venue notes (skip glasses, beer, spirits, magnums...) are applied
in each importer; pipeline.keep_row removes the rest.
"""
from __future__ import annotations

import json
import re
from collections import Counter

import requests

from .model import WineRow
from .producers import guess as guess_producer
from .roma import ProducerSplitter
from .region_extra import (GLASS_RX, SKIP_RX, _grapes_paren, _mk, _pdf_lines, _pget, _price, _tidy,
                           _upper)
from .shops import _soup, _split_urls, pages_fetch
from .textutil import clean_space

YEAR = r"(?:19[4-9]\d|20[0-3]\d)"
MAGNUM_RX = re.compile(r"(?i)\bmagnum\b|1[,.]5\s*(?:l|lt|litri)\b|\b150\s*cl\b|jeroboam|mathusalem|\b3\s*(?:l|lt)\b")
EURO_END = re.compile(r"\s*(?:€\s*)?(\d{1,3}(?:\.\d{3})*(?:,\d{2})?|\d+(?:[.,]\d{1,2})?)\s*(?:€|eur)?\s*$", re.I)


def _section_kind(s: str) -> str:
    return s


def _lines_text(raw: bytes) -> list[str]:
    return _pdf_lines(raw)


# ==========================================================================
# 1484 Radici - Borgo La Chiaracia (Castel Giorgio): producer line
# 'Boveri – Costa Vescovato (Al)' then wines '“Label” Denomination 2021
# (Grapes)   € 48,00'; centred upper-case sections ('EMILIA BIANCHI').
# ==========================================================================
RADICI_PRICE = re.compile(r"^(?P<body>.+?)\s{2,}€\s*(?P<p>\d{1,3}(?:\.\d{3})*,\d{2})\s*$")


def b21_radici_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, producer, skip = "", None, False
    for line in _lines_text(raw):
        s = line.strip()
        if not s:
            continue
        if s.startswith("Ristorante Radici"):
            break
        m = RADICI_PRICE.match(s)
        if not m and _upper(s) and len(s) < 60 and "–" not in s and not re.search(r"\(\w", s):
            section = s.title()
            skip = bool(GLASS_RX.search(s) or SKIP_RX.search(s))
            continue
        if not m:
            if re.fullmatch(r"\(\d+ ?ml\.?\)", s):
                continue
            producer = _tidy(re.split(r"\s[–-]\s|\s[–-]|\(", s)[0])
            continue
        if skip or not section:
            continue
        body = m.group("body")
        wine, grapes = _grapes_paren(body)
        if grapes and re.search(r"\bml\b", grapes):
            grapes = None
        if MAGNUM_RX.search(body):
            continue
        wine = re.sub(rf"\b{YEAR}\b", " ", wine)
        wine = re.sub(r"(?i)\s*-?\s*0?,?\d{3}\s*ml\s*-?|\(\s*0,375\s*ml\s*\)", " ", wine)
        rows.append(_mk(venue_id, section, wine, producer, s, _price(m.group("p")),
                        year=(re.search(rf"\b{YEAR}\b", body) or [None])[0], grapes=grapes))
    return rows


# ==========================================================================
# 1485 Borgo Santa Cecilia (Gubbio): 'WINE 2018 - GRAPES - 14,5%   60€'
# (may wrap) then the producer line 'Producer | Zone'. A price may sit on a
# line of its own just above the wine, or as '| 60' inside the wine line.
# Running page labels ('VINI ROSSI      PIEMONTE') are ignored.
# ==========================================================================
SC_PRICE = re.compile(r"\s(\d{2,4})\s?€\s*$")


def b21_santacecilia_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, skip = "", True
    wine: list[str] = []
    price = pending = None
    for line in _lines_text(raw):
        s = line.strip()
        if not s:
            continue
        m = re.fullmatch(r"(\d{2,4})\s?€", s)
        if m:
            pending = float(m.group(1))
            continue
        is_upper = _upper(s)
        s = re.sub(r"^(VINI [A-Z’' ]+?)\s{4,}\d{2,4}\s?€$", r"\1", s)     # label carrying a stray price
        if (is_upper and not re.search(r"\d|%| - |€|\|", s)) or re.search(r"\S\s{10,}[A-Z]{4}", s):
            if re.search(r"\S\s{10,}\S", s) or s.startswith("LISTA VINI") or not re.search(r"[A-Z]{3}", s):
                continue                      # page label / title
            if GLASS_RX.search(s):
                skip = True
            elif not (skip and s in ("BIANCHI", "ROSSI", "SERVITI CON IL CORAVIN")):
                skip = False
            section = s.title()
            wine, price = [], None
            continue
        if is_upper or "%" in s:
            mp = SC_PRICE.search(s)
            if mp:
                price = float(mp.group(1))
                s = s[:mp.start()]
            mpipe = re.search(r"\|\s*(\d{2,4})\s*$", s)
            if mpipe:
                price = price or float(mpipe.group(1))
                s = s[:mpipe.start()]
            wine.append(s.strip())
            continue
        if not wine:
            continue
        mp = SC_PRICE.search(s)
        if mp:
            price = price or float(mp.group(1))
            s = s[:mp.start()]
        producer = _tidy(s.split("|")[0])
        price = price or pending
        text = clean_space(" ".join(wine))
        parts = [p.strip() for p in re.split(r"\s+-\s+|\s-(?=[A-Z])", text)]
        name = parts[0]
        grapes = ", ".join(p for p in parts[1:] if "%" not in p) or None
        if not skip and section:
            rows.append(_mk(venue_id, section, re.sub(rf"\b{YEAR}\b", " ", name), producer, text + " | " + s,
                            price, year=(re.search(rf"\b{YEAR}\b", name) or [None])[0], grapes=grapes))
        wine, price, pending = [], None, None
    return rows


# ==========================================================================
# 1491 Jacopone da Peppino (Todi): 'PRODUCER - region' then
# 'Wine 2023 [MACERATO]   30'. The layout text keeps each price on its wine
# line but splits words ('mar c h e'); the raw text has the words right, so
# each name is taken back from the raw line with the same letters.
# ==========================================================================
def _nospace(s: str) -> str:
    return re.sub(r"\s+", "", s).lower()


def b21_jacopone_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    fixed = {}
    for l in _pdf_lines(raw, layout="raw"):
        l = clean_space(re.sub(r"\s\d{2,3}$", "", l.strip()))
        if l:
            fixed.setdefault(_nospace(l), l)

    def fix(t: str) -> str:
        return fixed.get(_nospace(t), clean_space(t))

    rows: list[WineRow] = []
    section, producer, started = "", None, False
    for line in _lines_text(raw):
        s = line.strip()
        if not s:
            continue
        m = re.match(r"^(?P<w>.+?)\s{2,}(?:(?P<tag>MACERATO)\s+)?(?P<p>\d{2,4})$", s)
        if not m and " - " not in s:
            if re.fullmatch(r"(?i)(bollicine|bianchi|rosati|rossi|dolci|passiti|champagne)( \w+)?", clean_space(s)):
                if clean_space(s).upper() == "BOLLICINE":
                    started = True
                section = clean_space(s).title()
            continue
        if not m:
            producer = fix(s).split(" - ")[0].strip()
            producer = producer.title() if producer.islower() or producer.isupper() else producer
            continue
        if not started:
            continue
        name = fix(m.group("w"))
        if MAGNUM_RX.search(name) or re.search(r"(?i)magnum", m.group("w")):
            continue
        name = re.sub(r"(?i)\s*-\s*solo \d+ bott\.?", "", name)
        if m.group("tag"):
            name = re.sub(r"\s*MACERATO$", "", name)
        yr = re.search(rf"\b{YEAR}\b", name)
        rows.append(_mk(venue_id, section, re.sub(rf"\b{YEAR}\b", " ", name), producer, s, float(m.group("p")),
                        year=yr.group(0) if yr else None))
    return rows


# ==========================================================================
# 1493 Tenuta San Pietro a Pettine (Trevi): a table printed in columns
# 'Producer   Grapes   Denomination   2019   26', the wine name on the
# line(s) above in the first column; flush-left region names and upper-case
# type sections (BOLLICINE, BIANCHI, ROSATI, ROSSI, Vini da Dessert).
# ==========================================================================
IT_REGIONS = {"umbria", "piemonte", "veneto", "lombardia", "toscana", "marche", "lazio", "campania", "puglia",
              "sicilia", "sardegna", "liguria", "abruzzo", "molise", "calabria", "basilicata", "emilia romagna",
              "friuli venezia giulia", "trentino alto adige", "valle d’aosta", "valle d'aosta", "francia", "germania",
              "austria", "slovenia", "italia", "mondo", "v", "t"}
SP_PRICE = re.compile(r"^(?P<body>\S.*?)\s{2,}(?:(?P<y>" + YEAR + r")\s+)?(?P<p>\d{2,4})$")


def b21_sanpietro_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, name = "", []
    for line in _lines_text(raw):
        if not line.strip():
            continue
        s = line.strip()
        m = SP_PRICE.match(line)
        if not m:
            if line.startswith(" "):
                if re.fullmatch(r"(?i)bollicine|vini da dessert|vecchie annate", s):
                    section = s.title() if s != "Vecchie annate" else section
                continue
            col1 = re.split(r"\s{3,}", s)[0]
            if col1.lower() in IT_REGIONS:
                continue
            if re.fullmatch(r"BOLLICINE|BIANCHI|ROSATI|ROSSI", col1):
                section, name = col1.title(), []
                continue
            name.append(col1)
            continue
        cols = re.split(r"\s{2,}", m.group("body"))
        producer = cols[0]
        grapes = cols[1] if len(cols) > 2 else None
        denom = cols[-1] if len(cols) > 1 else ""
        wine = clean_space(" ".join(name)) or denom
        name = []
        yr = m.group("y") or (re.search(rf"\b{YEAR}\b", wine) or [None])[0]
        if not section or MAGNUM_RX.search(wine):
            continue
        rows.append(_mk(venue_id, section, re.sub(rf"\b{YEAR}\b", " ", wine), producer, s, float(m.group("p")),
                        year=yr, grapes=_tidy(grapes) if grapes else None))
    return rows


# ==========================================================================
# 1495 Hotel Emilia (Portonovo): 'Producer - Region   Label   2024   25 €'
# then the denomination / grapes on the lines below. Sections
# 'Vini bianchi italiani | Italians white Wines'; the glass list is first.
# ==========================================================================
EM_ITEM = re.compile(r"^\s*(?P<prod>\S.*?)\s{2,}(?P<label>\S.*?)(?:\s{2,}(?P<y>" + YEAR +
                     r"|S\.a\.)\s+(?P<p>\d{2,4})\s*€)?$")


def b21_emilia_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, skip, cur, pend = "", True, None, None

    def flush():
        if cur and not skip and cur["price"]:
            label = cur["label"]
            if cur["desc"] and not re.search(r"\b(DOCG?|IGT|DOGC)\b", label) and \
                    not re.search(r"%|^\d", cur["desc"][0]):
                label = f"{label} {cur['desc'][0]}"
            rows.append(_mk(venue_id, section, label, cur["prod"], cur["raw"], cur["price"],
                            year=cur["y"] if cur["y"] and cur["y"][0].isdigit() else "-"))

    for line in _lines_text(raw):
        s = line.strip()
        if not s:
            continue
        if "|" in s and not re.search(r"\d", s):
            flush()
            cur = None
            section = s.split("|")[0].strip()
            skip = bool(GLASS_RX.search(s))
            continue
        mp = re.fullmatch(r"(" + YEAR + r"|S\.a\.)\s+(\d{2,4})\s*€", s)
        if mp:
            pend = (mp.group(1), float(mp.group(2)))
            continue
        if re.fullmatch(r"(?i)regione \w+|altre regioni|metodo classico|champagne|toscana", s) and cur is None:
            continue
        m = EM_ITEM.match(line)
        if m and (m.group("p") or pend) and len(line) - len(line.lstrip()) < 12:
            flush()
            y, p = (m.group("y"), float(m.group("p"))) if m.group("p") else pend
            pend = None
            cur = {"prod": _tidy(m.group("prod").split(" - ")[0]), "label": _tidy(m.group("label")), "y": y,
                   "price": p, "desc": [], "raw": s}
            continue
        if cur is not None:
            cur["desc"].append(s)
    flush()
    return rows


# ==========================================================================
# 1500 Attico sul Mare (Grottammare): flush-left upper-case producer
# 'CENTINARI - Franciacorta - Lombardia', then 'Wine   [2018]   52 €' and a
# grapes line; a line with only '2012   600 €' is one more vintage of the
# wine above. Centred headings: main type (BOLLICINE NAZIONALI...) and
# '— MARCHE ROSÉ —' sub-sections. The glass pages come first; magnums out.
# ==========================================================================
AT_PRICE = re.compile(r"^(?P<w>.*?)\s{2,}(?:(?P<y>" + YEAR + r")\s+)?(?P<p>\d{1,2}(?:\.\d{3})|\d{2,4})\s?€$")
AT_TYPES = re.compile(r"^(BOLLICINE|BIANCHI|ROSATI|ROSSI|SPONTANEAMENTE|VINI E SPUMANTI)")


def b21_attico_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    main, sub, skip, started, producer, last = "", "", True, False, None, None
    prev_wine = False
    for line in _lines_text(raw):
        s = line.strip()
        if not s or re.fullmatch(r"\d{1,2}", s):
            continue
        indent = len(line) - len(line.lstrip())
        if indent >= 15 and not re.search(r"€", s):
            if "CALICE" in s or "PERCORSI" in s:
                skip, started = True, True
            elif AT_TYPES.match(s) and started:
                skip, main, sub = False, s.title(), ""
            elif s.startswith("—"):
                sub = s.strip("— ").title()
            continue
        m = AT_PRICE.match(s) if indent < 15 else re.fullmatch(r"(?P<w>)(?P<y>" + YEAR + r")\s+(?P<p>\d{1,2}(?:\.\d{3})|\d{2,4})\s?€", s)
        if m is None:
            head = re.split(r"\s[-–]\s", s)[0]
            if indent < 15 and _upper(head) and s != "CARTA VINI" and (not prev_wine or " - " in s):
                producer = None if "CASSA" in s else _tidy(head)
            prev_wine = False
            continue
        prev_wine = True
        if skip or not main or not producer:
            continue
        wine = m.group("w").strip() or (last or "")
        if indent < 15 and m.group("w").strip():
            last = wine
        if not wine or MAGNUM_RX.search(wine):
            continue
        section = f"{main} - {sub}" if sub else main
        rows.append(_mk(venue_id, section, wine, producer, s, _price(m.group("p")), year=m.group("y") or "-"))
    return rows


# ==========================================================================
# 1502 Lo Scudiero (Pesaro): flush-left producer line, then
# 'Wine   Grapes   [0,500]   2015|s.a.   €45'. Centred upper-case headings are
# types (CHAMPAGNE, VINI BIANCHI...), other centred lines zones. Glass pages
# before CHAMPAGNE and spirits from DISTILLATI on are skipped.
# ==========================================================================
SC2_ITEM = re.compile(r"^(?P<w>\S.*?)(?:\s{2,}(?P<g>\S.*?))?(?:\s{2,}(?P<f>0,\d{3}))?\s{2,}(?P<y>" + YEAR +
                      r"|s\.a\.?)\s+€\s?(?P<p>\d{2,5})$")


def b21_scudiero_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    main, sub, producer, started = "", "", None, False
    for line in _lines_text(raw):
        s = line.strip()
        if not s or re.fullmatch(r"\d{1,2}", s):
            continue
        if line.startswith(" "):
            if _upper(s) and not re.search(r"€|\d", s):
                if s == "CHAMPAGNE":
                    started = True
                if "DISTILLATI" in s:
                    break
                if re.search(r"VINI|CHAMPAGNE|METODO", s):
                    main, sub = s.title(), ""
                else:
                    sub = s.title()
            elif not re.search(r"€|,|→|->", s) and len(s) < 40:
                sub = s
            continue
        if not started:
            continue
        m = SC2_ITEM.match(s)
        if not m:
            if not re.search(r"€", s):
                producer = _tidy(re.sub(r"\s+Bio$", "", s))
            continue
        fmt = {"0,375": 375, "0,500": 500, "0,750": 750}.get(m.group("f") or "", None)
        if re.search(r"\bMg\b", m.group("w")):
            fmt = 1500
        if MAGNUM_RX.search(m.group("w")):
            continue
        section = main if not sub or sub.upper() == main.upper() else f"{main} - {sub}"
        rows.append(_mk(venue_id, section, m.group("w"), producer, s, float(m.group("p")),
                        year=m.group("y") if m.group("y")[0].isdigit() else "-", grapes=m.group("g"), fmt=fmt))
    return rows


# ==========================================================================
# 1511 La Ginestra in Fiore (Sirolo): an upper-case name line
# '"ARNALDO" VERDICCHIO …' then 'Producer | Place (AN) | grapes | 2021 | 38€'.
# Champagne pages flip it: 'MAISON | zone' heading, then 'WINE | grapes |
# 2010 | 200€'. Drop capitals come out on their own line just below
# (' ISONI BRUT' / 'P'), or as 'S USUMANIELLO'; they are put back.
# The glass pages, the dessert wines (60 ml glasses) and spirits are out.
# ==========================================================================
GI_TYPES = re.compile(r"^(CHAMPAGNE|SPUMANTI|BIANCHI|ROSSI|ROSATI|SELEZIONE|ALTRI VITIGNI|VINI AL CALICE|"
                      r"VINI DA DESSERT|SPIRITS|ACQUA)")


def b21_ginestra_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines: list[str] = []
    for l in _pdf_lines(raw):
        st = l.strip().replace("\u200b", "")
        if not st:
            continue
        if re.fullmatch(r"[A-ZÀ-Ü]", st) and lines:
            prev = lines[-1]
            q = re.match(r"^(\s*[\"“”']?\s*)(.*)$", prev)
            lines[-1] = (q.group(1).rstrip() + " " if q.group(1).strip() else "") + st + q.group(2).lstrip() \
                if q else st + prev.strip()
            continue
        st = re.sub(r"^([\"“]?\s*)([A-Z]) ([A-ZÀ-Ü]{2,})", r"\1\2\3", st)
        lines.append(("        " if l.startswith("        ") else "") + st)
    rows: list[WineRow] = []
    section, skip, name, maison = "", True, None, None
    for line in lines:
        s = line.strip()
        if line.startswith("        ") and "|" not in s:
            if GI_TYPES.match(s):
                if s.startswith(("VINI DA DESSERT", "SPIRITS")):
                    break
                skip = s.startswith(("VINI AL CALICE", "ACQUA"))
                section, name, maison = s.title(), None, None
            continue
        if skip:
            continue
        if "|" not in s:
            name = clean_space(s.replace("\"", "“", 1).replace("\"", "”", 1))
            name = re.sub(r"“\s+", "“", name)
            continue
        parts = [p.strip() for p in s.split("|")]
        mp = re.fullmatch(r"(\d{2,4})\s?€", parts[-1])
        if not mp:
            if not name:
                maison = parts[0].title() if parts[0].isupper() else parts[0]
            continue
        if not parts[0]:
            continue                                   # '|242| 100€': other edition of the wine above
        if name:
            wine, producer = name, parts[0]
        else:
            wine, producer = parts[0], maison
        year = next((p for p in parts[1:-1] if re.fullmatch(YEAR, p)), None)
        grapes = next((p for p in parts[1:-1] if "%" in p or re.search(r"(?i)pinot|chardonnay|meunier", p)), None)
        fmt = 375 if re.search(r"(?i)37[,.]?5\s*cl", s) else None
        if not MAGNUM_RX.search(wine + " " + s):
            rows.append(_mk(venue_id, section, wine, producer, s, float(mp.group(1)), year=year or "-",
                            grapes=grapes, fmt=fmt))
        name = None
    return rows


def _guess_split(text: str) -> tuple[str, str | None]:
    """Producer known from other lists (producers.json) found inside the name -> (name without it, producer)."""
    p = guess_producer(text)
    if not p:
        return text, None
    words = [re.escape(w) for w in re.findall(r"[\w’'.&-]+", p)]
    rx = re.compile(r"\b" + r"[\s’'.,&-]*".join(words) + r"\b", re.I)
    name = _tidy(rx.sub(" ", text, count=1))
    return (name or text), p


# ==========================================================================
# 1519 Nino (Rome): 'DENOMINATION Producer Label 2020   € 100,00' with the
# grapes on the next line. Producer only inside the name: taken from the
# producers already known on Dovino (producers.py). Sections are centred
# (SPUMANTI, CHAMPAGNE, BIANCHI, ROSSI, LE MAGNUM, LE MEZZE BOTTIGLIE);
# the house wine / glass block comes first and 'PER FINIRE' (spirits) ends.
# ==========================================================================
NI_ITEM = re.compile(r"^(?P<w>\S.*?)\s{2,}€\s?(?P<p>\d{1,3}(?:\.\d{3})?(?:[,.]\d{2}))$")


def b21_nino_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    main, region, started, fmt = "", "", False, 750
    items = []
    for line in _lines_text(raw):
        s = line.strip()
        if not s:
            continue
        indent = len(line) - len(line.lstrip())
        if "€" not in s and _upper(s) and not re.search(r"\d", s):
            if indent >= 20 or s in ("CHAMPAGNE", "BIANCHI E ROSATI", "ROSSI"):
                if s == "SPUMANTI":
                    started = True
                if s == "PER FINIRE":
                    break
                if s == "LE MEZZE BOTTIGLIE":
                    fmt = 375
                elif s == "LE MAGNUM":
                    fmt = 1500
                else:
                    main, region = s.title(), ""
                if fmt == 375 and s != "LE MEZZE BOTTIGLIE":
                    main = s.title()
            else:
                region = s.title()
            continue
        m = NI_ITEM.match(s)
        if not m or not started or fmt == 1500:
            continue
        text = clean_space(m.group("w"))
        yr = re.search(rf"\b{YEAR}\b", text)
        name = clean_space(re.sub(rf"\b{YEAR}\b", " ", text))
        md = re.match(r"^((?:[A-ZÀ-Ü’'`.]{2,}\s+|[A-Z]’|D’|DI\s|DEL\s)+(?:(?:Superiore|superiore|Riserva|Ris\.|"
                      r"Gran [Ss]el\.|Classico|IGT)\s+)*)(.+)$", name)
        denom, rest = (md.group(1).strip(), md.group(2)) if md else ("", name)
        items.append((main, denom, rest, name, s, m.group("p"), yr.group(0) if yr else "-", region, fmt))
    firsts = Counter(_lead(it[2]) for it in items if it[1])
    for main, denom, rest, name, s, p, yr, region, fmt in items:
        rest2, producer = _guess_split(rest)
        if producer and rest2 != rest:
            name = clean_space(f"{denom} {rest2}")
        else:
            name, producer = _guess_split(name)
        if not producer and denom and firsts[_lead(rest)] >= 2:
            producer = _lead(rest)
            name = clean_space(f"{denom} {rest[len(producer):]}")
        rows.append(_mk(venue_id, main, name, producer, s, _price(p), year=yr,
                        region=region or None, fmt=fmt, guessed=bool(producer)))
    return rows


def _lead(rest: str) -> str:
    toks = rest.split()
    n = 2 if toks and toks[0] in ("Cantine", "Tenuta", "Tenute", "Castello", "Fattoria", "Podere", "Villa") else 1
    return " ".join(toks[:n])


def _splitter(texts: list[str]):
    """'Producer Wine …' -> (wine, producer, guessed): a producer known on Dovino at the start of the
    text first, else the repeated-prefix rule of roma.ProducerSplitter."""
    ps = ProducerSplitter(texts)

    def split(text: str) -> tuple[str, str | None, bool]:
        p = guess_producer(text)
        if p:
            name, prod = _guess_split(text)
            low = _nospace(text)
            if low.startswith(_nospace(p)[:6]) and name != text:
                return name, prod, True
        return ps.split(text)
    return split


# ==========================================================================
# 1520 B24 (Rome): 'Producer Wine 2018   Grapes   60' (the year may stick to
# the grapes: '2021Aglianico'); a name may wrap onto the line above.
# Type headings Bolle / Rosè / Bianchi / Rossi (also as page tabs 'ROSSI_'),
# regions in (spaced) capitals.
# ==========================================================================
B24_ITEM = re.compile(r"^(?P<b>\S.*?)\s{2,}(?P<p>\d{2,4})$")


def b21_b24_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    items = []
    kind, region, started, wrap = "", "", False, ""
    for line in _lines_text(raw):
        s = line.strip()
        if not s:
            continue
        mk = re.fullmatch(r"(BOLLE|ROSÈ|ROSE|BIANCHI|ROSSI)_", s)
        if re.fullmatch(r"Bolle|Rosè|Bianchi|Rossi", s) or mk:
            kind = (mk.group(1) if mk else s).title()
            started = started or s == "Bolle"
            wrap = ""
            continue
        if not started:
            continue
        m = B24_ITEM.match(s)
        if not m:
            if _upper(s) and not re.search(r"\d", s):
                region = re.sub(r"(?<=\S) (?=\S)", "", s) if re.search(r"\b\w \w \w\b", s) else s
                region, wrap = region.title(), ""
            else:
                wrap = clean_space(f"{wrap} {s}")
            continue
        body = m.group("b")
        ys = list(re.finditer(rf"(?<!\d){YEAR}(?=[A-Z\s]|$)", body))
        if ys:
            y = ys[-1]
            wine, grapes, year = body[:y.start()], body[y.end():], y.group(0)
        else:
            parts = re.split(r"\s{2,}", body, maxsplit=1)
            wine, grapes, year = parts[0], parts[1] if len(parts) > 1 else "", "-"
        items.append((kind, region, clean_space(f"{wrap} {wine}"), _tidy(grapes) or None, year, float(m.group("p")), s))
        wrap = ""
    split = _splitter([it[2] for it in items])
    rows = []
    for kind, region, text, grapes, year, price, raw_line in items:
        wine, producer, guessed = split(text)
        rows.append(_mk(venue_id, kind, wine, producer, raw_line, price, year=year, grapes=grapes,
                        region=region or None, guessed=guessed))
    return rows


# ==========================================================================
# 1477 Civico 25 (Perugia): accordion panels ('Vini bianchi', 'Vini rossi'…),
# each a table 'NAME | 2015 | PRODUCER | €80,00' with region rows. Magnums out.
# ==========================================================================
def b21_civico_html(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    for panel in _soup(raw).select(".panel"):
        h = panel.select_one(".panel-title")
        section = clean_space(h.get_text()) if h else ""
        if not section or GLASS_RX.search(section) or SKIP_RX.search(section):
            continue
        region = None
        for tr in panel.select("tr"):
            cells = [clean_space(td.get_text(" ")) for td in tr.find_all("td")]
            vals = [c for c in cells if c]
            if len(vals) == 1 and not re.search(r"\d", vals[0]):
                region = vals[0].title()
                continue
            if len(cells) < 4 or not re.search(r"\d", cells[3]):
                continue
            name, year, producer, price = cells[:4]
            if not name or MAGNUM_RX.search(name + " " + year):
                continue
            rows.append(_mk(venue_id, section, name, producer, " | ".join(cells), _price(price.replace("€", "")),
                            year=year or "-", region=region))
    return rows


# ==========================================================================
# 1479 Il Vizio (Perugia) on Foodboard smartmenu: one tab panel per type
# (names from the nav buttons), articles with <h3> name, meta parts
# 'year | grapes | ageing | producer | zone' and the price; region headings
# are articles without meta. Glass tabs are skipped; the Magnum tab is kept
# as 1500 ml.
# ==========================================================================
FB_REGION = re.compile(r"(?i)\b(umbria|toscana|piemonte|veneto|lombardia|marche|lazio|campania|puglia|sicilia|sardegna|"
                       r"liguria|abruzzo|molise|calabria|basilicata|emilia|romagna|friuli|trentino|alto adige|"
                       r"a\.a\.|aosta|francia|spagna|germania|austria|grecia|slovenia|portogallo|ungheria|"
                       r"georgia|libano|jura|champagne|borgogna|bourgogne|bordeaux|loira|alsazia|rodano|salento|"
                       r"langhe|mosella|italia)\b")


def b21_foodboard_html(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    names = {b.get("data-nav-id"): clean_space(b.get_text()) for b in soup.select("button[data-nav-id]")}
    rows: list[WineRow] = []
    for panel in soup.select("section[data-nav-panel]"):
        section = names.get(panel.get("data-nav-panel"), "")
        if not section or GLASS_RX.search(section) or SKIP_RX.search(section):
            continue
        fmt = 1500 if "magnum" in section.lower() else None
        region = None
        for art in panel.select("article"):
            h = art.select_one("h3")
            name = clean_space(h.get_text()) if h else ""
            parts = [clean_space(x.get_text()) for x in art.select(".sm-product__descriptions .sm-product__meta-part")]
            prices = [clean_space(x.get_text()) for x in art.select(".sm-product__prices .sm-product__meta-part")]
            if not parts and not prices:
                region = name.title()
                continue
            if not prices or not name:
                continue
            year = next((p for p in parts if re.fullmatch(rf"{YEAR}|S\.?A\.?", p, re.I)), None)
            grapes = next((p for p in parts if "%" in p), None)
            cands = [p for p in parts if p not in (year, grapes) and not re.search(r"(?i)\bmesi\b|\banni\b|\buve\b|"
                                                                                r"\blegno|acciaio|anfora|cemento|"
                                                                                r"\d+ ?%", p)]
            cands = [p for p in cands if not re.fullmatch(r"[A-Z]{2}", p)]       # RM / NM
            if len(cands) >= 2:
                last_zone, prev_zone = bool(FB_REGION.search(cands[-1])), bool(FB_REGION.search(cands[-2]))
                producer = cands[-1] if prev_zone and not last_zone else cands[-2]
            else:
                producer = cands[0] if cands and not FB_REGION.search(cands[0]) else None
            rows.append(_mk(venue_id, section, name, producer, " | ".join([name] + parts + prices),
                            _price(prices[0]), year=year if year and year[0].isdigit() else "-", grapes=grapes,
                            region=region, fmt=fmt))
    return rows


def _html_lines(raw: bytes) -> list[str]:
    soup = _soup(raw)
    for t in soup(["script", "style", "noscript", "svg"]):
        t.decompose()
    out = [clean_space(x) for x in soup.get_text("\n").split("\n")]
    return [x for x in out if x]


# ==========================================================================
# 1486 Cantina Vèra (Orvieto), English page: 'Label 2025 24 €' then
# 'Denomination – Producer' ('Producer – Zone – Francia' for foreign wines).
# Type headings WHITE / RED / ROSE / SPARKLING / SWEET WINES, region
# headings in capitals; 'NOT AVAILABLE' / 'NON DISPONIBILE' items are left out.
# ==========================================================================
VE_ITEM = re.compile(r"^(?P<w>.+?)\s*[–-]?\s*(?P<p>\d{1,3}(?:,\d{1,2})?)\s?€\s*(?P<na>NON DISPONIBILE)?$")
VE_ZONE = re.compile(r"(?i)^(francia|france|alsace|bourgogne|bourgone|borgogna|loira|rodano|champagne|germania|austria|"
                     r"slovenia|spagna|umgheria|ungheria|portogallo|-?francia|franci|a|bio|bourgogne, francia)$")


GRAPE_START = re.compile(r"(?i)^(cabernet|merlot|sirah|syrah|shiraz|pinot|chardonnay|sauvignon|riesling|gamay|grenache|"
                         r"sangiovese|nebbiolo|malbec|carmenere|tempranillo|champagne|champagme|cile|california|"
                         r"australia|credits)\b")


def b21_vera_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    rows: list[WineRow] = []
    kind, region, started, i, skip = "", None, False, 0, False
    champ_split = _splitter([re.sub(r"\s*\d+\s?€.*$", "", x) for x in lines if re.search(r"\d\s?€", x)])
    while i < len(lines):
        s = lines[i]
        i += 1
        if re.fullmatch(r"(WHITE|RED|ROSE|ROSÉ|SPARKLING|SWEET|INTERNATIONAL) WINES|WHITE|RED|ROSE|SPARKLING", s):
            kind = s.title() if "WINES" in s or not kind.startswith("International") else f"International {s.title()}"
            started = True
            continue
        if not started:
            continue
        if s.startswith("Un Pasto") or s.startswith("©") or s == "Cantina Vera":
            break
        if _upper(s) and not re.search(r"\d|€", s) and s not in ("NOT AVAILABLE",):
            if s == "MAGNUM":
                skip = True
            elif s == "CHAMPAGNE":
                kind, skip, region = "Champagne", False, None
            else:
                region = s.title()
            continue
        if skip:
            continue
        if s.endswith("€") is False and re.fullmatch(r"\d{1,3}", s):
            continue
        m = VE_ITEM.match(s if not (i < len(lines) and lines[i] == "€") else s + " €")
        if not m:
            continue
        desc = []
        while i < len(lines) and not VE_ITEM.match(lines[i]) and not _upper(lines[i]) or \
                (i < len(lines) and lines[i] in ("NOT AVAILABLE", "€")):
            desc.append(lines[i])
            i += 1
        if m.group("na") or "NOT AVAILABLE" in desc or "NON DISPONIBILE" in " ".join(desc):
            continue
        d = clean_space(" ".join(x for x in desc if x not in ("€", "Bio")))
        fmt = None
        mf = re.search(r"(?i)\b(375|500|750|1500)\s*ml\b", d)
        if mf:
            fmt = int(mf.group(1))
            d = _tidy(d[:mf.start()] + d[mf.end():])
        parts = [p for p in (x.strip() for x in re.split(r"\s[–-]\s?|[–-]\s|\s–", d)) if p]
        prods = [p for p in parts if not VE_ZONE.match(p) and "%" not in p and not GRAPE_START.match(p)]
        producer = prods[-1] if len(prods) >= 2 or (prods and "–" not in d and len(parts) == 1 and
                                                    kind.startswith("International")) else (prods[-1] if prods and len(parts) > 1 else None)
        wine = m.group("w")
        if MAGNUM_RX.search(wine + " " + d):
            continue
        if kind == "Champagne":
            w2, producer, _g = champ_split(_tidy(wine))
            wine = w2.replace("–", " ").strip()
        yr = re.search(rf"\b{YEAR}\b", wine)
        name = _tidy(re.sub(rf"\b{YEAR}\b|\s-\s.*$", " ", wine)) if yr else wine
        rows.append(_mk(venue_id, kind, name, producer, f"{s} | {d}", _price(m.group("p")),
                        year=yr.group(0) if yr else "-", region=region, fmt=fmt,
                        grapes=prods[0] if len(prods) >= 2 and "%" in prods[0] else None))
    return rows


# ==========================================================================
# 1487 Il Giardino da Giovanni (Orvieto), Italian page: 'Wine “Producer” doc'
# then '€ 13,00'; headings are lines followed by an item. Dessert wines
# carry '(bicchiere € 4,00)' / '(bott. 500 ml € 24,00)': bottle price kept.
# Glasses, water, beer, magnums and spirits (from 'Clairin Rum') are out.
# ==========================================================================
GG_PRICE = re.compile(r"^(?:\(bott\.\s*(?P<ml>0?,?\d{3})\s*ml\s*)?€?\s?(?P<p>\d{1,3},\d{2})\s*\)?$")


def b21_giardino_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines: list[str] = []
    for x in _html_lines(raw):
        if x in ("”", "\"") and lines:
            lines[-1] += x
        else:
            lines.append(x)
    rows: list[WineRow] = []
    section, skip, small, kind = "", True, False, ""
    for i, s in enumerate(lines):
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        nxt2 = lines[i + 2] if i + 2 < len(lines) else ""
        if GG_PRICE.match(s) or s.startswith("(bicchiere"):
            continue
        if GG_PRICE.match(nxt) or nxt.startswith("(bicchiere"):
            if skip:
                continue
            pl = nxt2 if nxt.startswith("(bicchiere") else nxt
            m = GG_PRICE.match(pl)
            if not m:
                continue
            fmt = int(m.group("ml").replace("0,", "")) if m.group("ml") else (375 if small else None)
            mp = re.search(r"[“\"](.+?)[”\"]", s)
            producer = _tidy(mp.group(1)) if mp else None
            wine = _tidy(s[:mp.start()] + " " + s[mp.end():]) if mp else s
            wine = re.sub(r"(?i)\s+\b(docg?|igt|igp)\b\s*", " ", wine).strip()
            rows.append(_mk(venue_id, section, wine, producer, f"{s} | {pl}", _price(m.group("p")), fmt=fmt))
            continue
        if (GG_PRICE.match(nxt2) or nxt2.startswith("(bicchiere")) and len(s) < 45 and not s.endswith("."):
            if "Rum" in s or s.startswith("Clairin"):
                break
            if re.search(r"(?i)^vini |bianchi|rosati|bollicine|champagne|passiti", s):
                section = kind = s
            else:
                section = f"{kind} - {s}"
            skip = bool(GLASS_RX.search(s) or SKIP_RX.search(s) or re.search(r"(?i)magnum|acqua|birr", s))
            small = "375" in s
    return rows


# ==========================================================================
# 1490 Trattoria Foco (Marmore): 'Producer / Town' headings, then items
# 'Wine' / '€18' / 'Denomination 13%'. Rosés are 'Wine — Producer', the
# sparkling block 'Wine' / '€28' / 'Producer'. Dessert wines (glass prices)
# and spirits are out.
# ==========================================================================
FO_PRICE = re.compile(r"^€\s?(\d{1,3}(?:,\d{2})?)$")


def b21_foco_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    rows: list[WineRow] = []
    kind, region, producer, started = "", None, None, False
    for i, s in enumerate(lines):
        if s.lower() == "carta dei vini" and not started and i > 5:
            started = True
            continue
        if not started or FO_PRICE.match(s):
            continue
        if s.upper().startswith(("DOLCI", "AMARI")):
            break
        if re.fullmatch(r"(?i)vini bianchi|vini rossi|rosati|mossi", s):
            kind = s.title()
            continue
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        m = FO_PRICE.match(nxt)
        if not m:
            if " / " in s:
                producer = _tidy(s.split(" / ")[0])
            elif re.fullmatch(r"[A-Z][a-zà-ù]+(?: [A-Z][a-zà-ù]+)*", s) and len(s) < 25 and \
                    not FO_PRICE.match(lines[i - 1] if i else ""):
                region = s
            continue
        name, prod = s, producer
        after = lines[i + 2] if i + 2 < len(lines) else ""
        if "—" in s:
            name, _, prod = (x.strip() for x in s.partition("—"))
            prod = prod or (after if kind == "Mossi" else None)
        elif kind == "Mossi":
            prod = after
        if not name or MAGNUM_RX.search(name):
            continue
        rows.append(_mk(venue_id, kind, name, prod, f"{s} | {nxt} | {after}", _price(m.group(1)),
                        region=region if kind not in ("Rosati", "Mossi") else None))
    return rows


# ==========================================================================
# 1494 Il Laghetto (Portonovo): 'Producer' / 'Wine 2024' / '€25,00' /
# '(grapes)'; a producer line is left out when it repeats; headings are the
# lines above a producer (types 'Vini Bianchi delle Marche', zones
# 'Franciacorta'). Dessert wines '€ 5,00 - 18,00' keep the bottle price.
# ==========================================================================
LA_PRICE = re.compile(r"^€\s?(\d{1,3}(?:\.\d{3})?,\d{2})(?:\s*-\s*(\d{1,3},\d{2}))?$")


def b21_laghetto_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    try:
        start = lines.index("Carta dei Vini")
    except ValueError:
        return []
    lines = lines[start + 1:]
    is_item = [i + 1 < len(lines) and bool(LA_PRICE.match(lines[i + 1])) for i in range(len(lines))]
    rows: list[WineRow] = []
    kind, zone, producer = "", None, None
    for i, s in enumerate(lines):
        if s.startswith("orari di apertura"):
            break
        if LA_PRICE.match(s) or s.startswith("("):
            continue
        if is_item[i]:
            m = LA_PRICE.match(lines[i + 1])
            price = m.group(2) or m.group(1)
            grapes = lines[i + 2].strip("()") if i + 2 < len(lines) and lines[i + 2].startswith("(") else None
            yr = re.search(rf"\b{YEAR}\b", s)
            name = _tidy(re.sub(rf"\b{YEAR}\b|\bs\.a\.?", " ", s))
            if not MAGNUM_RX.search(s):
                section = f"{kind} - {zone}" if zone else kind
                rows.append(_mk(venue_id, section, name, producer, f"{s} | {lines[i + 1]}", _price(price),
                                year=yr.group(0) if yr else "-", grapes=grapes))
            continue
        if i + 1 < len(lines) and is_item[i + 1]:
            producer = s
        elif re.match(r"(?i)^(vini|spumante|bollicine|champagne)", s):
            kind, zone = s, None
        else:
            zone = s
    return rows


PROD_TAIL = re.compile(r"\s((?:Az\.\s?Agr\.|Azienda Agricola|Cantina|Cantine|Tenuta|Tenute|Fattoria|Podere|Poderi|"
                       r"Società Agricola|Soc\. Agr\.|Domaine|Maison|Château|Chateau)\s.+)$")


MARKER_RX = re.compile(r"(?i)\b(?:D\.?O\.?C\.?G?\.?|DOCG?|IGT|IGP|AOC|Metodo (?:Classico|Charmat|Scacchi|Ancestrale)|"
                       r"(?:Extra )?Brut(?: Nature)?|Extra Dry|Dosaggio Zero|Pas Dos[eéè]|1er Cru|Grand Cru|Premier Cru|"
                       r"Sup\.|Superiore|Classico|Rosato|Ros[éè]|Passito|Riserva|Millesimato|Pinot Nero|Chardonnay|"
                       r"Sauvignon|Verdicchio|Pecorino|Passerina|Bianchello del Metauro|Sangiovese|Montepulciano|"
                       r"Lacrima|Rosso Conero|Rosso Piceno|Sancerre|Chablis|Prosecco|lt\. ?0,\d+)(?=\s|$)")


def _producer_from_tail(name: str) -> tuple[str, str | None]:
    """Producer printed at the end of the title: a producer known on Dovino, else a 'Tenuta …' tail."""
    p = guess_producer(name)
    if p:
        n2, p2 = _guess_split(name)
        if n2 != name:
            return n2, p2
    m = PROD_TAIL.search(name)
    if m and m.start() > 3:
        return _tidy(name[:m.start()]), _tidy(re.sub(r"^(?:Az\.\s?Agr\.|Azienda Agricola)\s+", "", m.group(1)))
    marks = list(MARKER_RX.finditer(name))
    if marks:
        tail = _tidy(name[marks[-1].end():])
        if tail and re.fullmatch(r"(?:[A-ZÀ-Ü][\w’'.&-]*|di|de|del|della|dei|et|e|&|L\.E\.)(?:\s(?:[A-ZÀ-Ü][\w’'.&-]*|"
                                 r"di|de|del|della|dei|et|e|&|Fils|Fille|L\.E\.))*", tail) and len(tail.split()) <= 5:
            return _tidy(name[:marks[-1].end()]), tail
    return name, None


# ==========================================================================
# 1498 AlMare (Fano): WordPress 'pt-food-menu' items, title 'Label Type
# Producer' (producer only at the end of the title), price '27.00€', <h3>
# types and <h6> provinces. Beer and dessert sections are out.
# ==========================================================================
def b21_almare_html(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows: list[WineRow] = []
    kind, zone, skip = "", None, True
    for el in soup.find_all(["h3", "h6", "div"]):
        cls = el.get("class") or []
        if el.name == "h3":
            kind, zone = clean_space(el.get_text()), None
            skip = bool(SKIP_RX.search(kind) or re.search(r"(?i)birr|omnia", kind))
            continue
        if el.name == "h6" and "pt-food-menu-title" not in cls:
            zone = clean_space(el.get_text()).title()
            continue
        if el.name != "div" or "pt-food-menu-main" not in cls or skip:
            continue
        t = el.select_one(".pt-food-menu-title")
        pr = el.select_one(".pt-food-menu-price")
        if not t or not pr:
            continue
        title = clean_space(t.get_text())
        if MAGNUM_RX.search(title):
            continue
        yr = re.search(rf"\b{YEAR}\b", title)
        name, producer = _producer_from_tail(_tidy(re.sub(rf"\b{YEAR}\b", " ", title)))
        price = _price(re.sub(r"[^\d.,]", "", pr.get_text()))
        section = f"{kind} - {zone}" if zone else kind
        mf = re.search(r"lt\. ?0,(\d+)", title)
        fmt = int(mf.group(1).ljust(3, "0")) if mf else None
        name = _tidy(re.sub(r"\s*lt\. ?0,\d+", " ", name))
        rows.append(_mk(venue_id, section, name, producer, f"{title} | {pr.get_text()}", price,
                        year=yr.group(0) if yr else "-", guessed=bool(producer), fmt=fmt))
    return rows


# ==========================================================================
# 1482 I Viaggi di Emme (Assisi): 'Producer' / 'Place - Region' / 'Wine' /
# ['grapes'] / '33€'; following wines of the same producer only 'Wine' /
# ['grapes'] / price. Headings 'Bianchi – White Wines'; glasses at the end.
# ==========================================================================
EM2_PRICE = re.compile(r"^(\d{1,3})\s?€$")


def b21_emme_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    try:
        lines = lines[lines.index("Bollicine – Sparkling"):]
    except ValueError:
        return []
    rows: list[WineRow] = []
    kind, producer, block = "", None, []
    for i, s in enumerate(lines):
        if GLASS_RX.search(s):
            break
        near_price = any(EM2_PRICE.match(x) for x in lines[i + 1:i + 3])
        if re.search(r"– (?:Sparkling|White|Red|Rosé) Wines?$|– Sparkling$", s) or \
                (s in ("Rosè", "Rosé") and not near_price):
            kind, block = s.split("–")[0].strip(), []
            continue
        m = EM2_PRICE.match(s)
        if not m:
            block.append(s)
            continue
        if len(block) >= 3:
            producer, block = block[0], block[2:]
        if not block:
            continue
        wine = block[0]
        grapes = block[1] if len(block) > 1 and block[1] != wine else None
        yr = re.search(rf"\b{YEAR}\b", wine)
        name = _tidy(re.sub(rf"\s*[–-]?\s*\b{YEAR}\b", " ", wine))
        rows.append(_mk(venue_id, kind, name, producer, " | ".join(block + [s]), float(m.group(1)),
                        year=yr.group(0) if yr else "-", grapes=grapes))
        block = []
    return rows


# ==========================================================================
# 1483 Il Vicoletto del Gusto (Bevagna): the page prints the list three
# times (all copies are read and the rows de-duplicated).
# 'Producer' / '– “Label” Denomination, Vol. 14% – 44€' (split over several
# lines) / '(grapes)'. Headings: MAGNUM, Champagne, Crémant, Bollicine,
# Metodo ancestrale, VINI BIANCHI / ROSATI / ROSSI, PASSITI.
# ==========================================================================
VI_HEAD = re.compile(r"(?i)^(magnum|champagne|crémant|bollicine|metodo ancestrale|vini bianchi|vini rosati|vini rossi|"
                     r"passiti)$")
VI_PRICE = re.compile(r"–\s*(?:€\s?)?(\d{1,3})\s?€?$")


def b21_vicoletto_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    marks = [i for i, x in enumerate(lines) if x == "CARtA"]
    if not marks:
        return []
    lines = lines[marks[0] + 1:]
    rows: list[WineRow] = []
    seen = set()
    kind, block, in_paren = "", [], False
    for s in lines:
        if in_paren or s.startswith("("):
            in_paren = not s.endswith(")")
            continue
        if VI_HEAD.match(s):
            kind, block = s.title(), []
            continue
        if s.startswith(("Allergeni", "Abbiamo vini")) or s in ("DEI VINI", "CARtA"):
            block = []
            continue
        m = VI_PRICE.search(s)
        block.append(s)
        if not m:
            continue
        producer = block[0] if not block[0].startswith("–") else None
        text = clean_space(" ".join(block[1:] if producer else block))
        text = VI_PRICE.sub("", text)
        text = re.sub(r",?\s*Vol\.?\s*[\d,.]+\s*%", "", text)
        text = _tidy(text.strip("– "))
        block = []
        if not text or not kind:
            continue
        yr = re.search(rf"\b{YEAR}\b", text)
        mf = re.search(r"(\d{3})\s?ml\b", text)
        fmt = 1500 if kind == "Magnum" else (int(mf.group(1)) if mf else None)
        name = _tidy(re.sub(rf"\b{YEAR}\b|\d{{3}}\s?ml\b", " ", text))
        key = (name, producer, yr.group(0) if yr else None, m.group(1))
        if key in seen:
            continue
        seen.add(key)
        rows.append(_mk(venue_id, kind, name, producer, text, float(m.group(1)),
                        year=yr.group(0) if yr else "-", fmt=fmt))
    return rows


# ==========================================================================
# 1510 Mascalzone (Senigallia): sections from the page's own menu; most
# have producer headings 'Azienda Agricola F.lli Bucci Ostra Vetere (AN)'
# followed by 'Verdicchio classico superiore doc “Bucci” € 29'; the house
# selection and Italian/French sparkling print the producer in the line.
# Half bottles ('Le Mezzette'), glasses and 'secondo quotazione' are out.
# ==========================================================================
MA_TOWNS = ("Serra de’ Conti", "Castel Raimondo", "Potenza Picena", "Ostra Vetere", "Poggio San Marcello",
            "Ascoli Piceno", "Senigallia")
MA_LEGAL = re.compile(r"^(?:Azienda (?:Agricola|Agraria|Vitivinicola)|Società [Aa]gricola|Casa Vinicola|Azienda)\s+")


def b21_mascalzone_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    try:
        nav = lines.index("Tutti i vini")
    except ValueError:
        return []
    heads = []
    for x in lines[nav + 1:]:
        if x in heads:
            break
        heads.append(x)
    body = lines[nav + 1 + len(heads):]
    rows: list[WineRow] = []
    section, producer, skip = "", None, True
    for s in body:
        if s.startswith("Mascalzone") and section:
            break
        if s in heads or s in ("Le Mezzette", "Vini al Calice"):
            section, producer = s, None
            skip = bool(GLASS_RX.search(s) or "Mezzette" in s)
            continue
        if skip:
            continue
        m = re.search(r"€\s?(\d{1,3})\b", s)
        if not m:
            if "€" not in s:
                h = MA_LEGAL.sub("", re.sub(r"\s*\([A-Za-z]{2}\)\s*$", "", s))
                h = h.replace("“", "").replace("”", "").strip()
                town = next((t for t in MA_TOWNS if h.endswith(" " + t)), None)
                producer = _tidy(h[:-len(town)] if town else h.rsplit(" ", 1)[0] if " " in h else h)
            continue
        text = _tidy(s[:m.start()])
        prod = producer
        q = list(re.finditer(r"“\s*(.+?)\s*[”“]", text))
        tail = _tidy(text[q[-1].end():]) if q else ""
        if producer is None:
            if tail:
                prod, text = re.sub(r"^Az\.?\s?Agr(?:aria)?\.?\s*", "", tail), _tidy(text[:q[-1].end()])
            elif q and re.match(r"(?i)champagne|cremant", text):
                prod = q[-1].group(1)
                text = _tidy(text[:q[-1].start()] + " " + text[q[-1].end():])
            else:
                text, prod = _producer_from_tail(text)
        text = re.sub(r"“\s+", "“", re.sub(r"\s+”", "”", text))
        rows.append(_mk(venue_id, section, text, prod, s, float(m.group(1))))
    return rows


# ==========================================================================
# 1504 Polo (Pesaro): three pages (vini rossi / bianchi / frizzanti, fetched
# with n26c_pages), items 'Label' / 'Grapes Denomination [2021] Producer' /
# '40.00' / '€'; region headings between. The producer is the tail of the
# description line (after the last vintage / D.O.C. / I.G.T. / 'mesi' / ',').
# ==========================================================================
PO_CUT = re.compile(r"(?i)(?:\b" + YEAR + r"(?:\s?-\s?\d{2})?\b|\bD\.?O\.?C\.?G?\.?(?=\s)|\bDOCG?\b|I\.?G\.?T\.?(?: Rosso| Bianco)?"
                    r"|\bIGT\b|\bmesi\b|\bclassico\b|\b(?:Riserva|Superiore|Extra Dry|Brut)\b|%|,|\.(?=\s)|"
                    r"\b(?:Sangiovese|Montepulciano|Merlot|Cabernet(?: Sauvignon| Franc)?|Pinot (?:Nero|Bianco|Grigio)|"
                    r"Chardonnay|Verdicchio|Pecorino|Passerina|Bianchello|Lacrima|Nebbiolo|Sauvignon|Glera|Riesling|"
                    r"Orange wine|Rosso|Bianco)\b)\s*")


def _tail_producer(desc: str) -> str | None:
    p = guess_producer(desc)
    if p:
        return p
    cuts = list(PO_CUT.finditer(desc))
    if not cuts:
        return None
    tail = _tidy(desc[cuts[-1].end():])
    tail = re.sub(r"^(?:Az\.?\s?(?:Agr\.)?|Azienda (?:Vitivinicola |Agricola )?(?:Biologica )?|Fatt\.)\s*", "", tail)
    return tail if tail and len(tail.split()) <= 5 and tail[0].isupper() else None


PO_ZONE = re.compile(r"(?i)^(marche|piemonte|toscana|veneto|alto adige|campania|friuli|sicilia|italia \w+|francia|"
                     r"germania|new zealand|slovenia|prosecchi|metodo classico \w+|champagne|lambruschi|moscato|"
                     r"pesaro urbino|frizzanti \w+)$")


def b21_polo_pages(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    for page in json.loads(raw)["pages"]:
        kind = {"rossi": "Vini Rossi", "bianchi": "Vini Bianchi", "frizzanti": "Vini Frizzanti"}.get(
            page["url"].rstrip("/").rsplit("-", 1)[-1], "")
        lines = _html_lines(page["html"].encode())
        ps = [i for i in range(len(lines) - 1) if re.fullmatch(r"\d{1,4}\.\d{2}", lines[i]) and lines[i + 1] == "€"]
        zone, prev = None, None
        for p in ps:
            if prev is None:
                # first item: name + description just above the price (a zone heading may precede)
                blk = lines[max(0, p - 3):p]
                blk = blk[-2:] if not (len(blk) == 3 and PO_ZONE.match(blk[0])) else blk
            else:
                blk = lines[prev + 2:p]
            prev = p
            if len(blk) >= 3 and PO_ZONE.match(blk[0]):
                zone, blk = blk[0], blk[1:]
            if len(blk) < 2 or len(blk) > 3:
                continue
            name, desc = blk[0], " ".join(blk[1:])
            price = lines[p]
            fm = re.search(r"(?i)(?:lt\.?\s*)?([01]),(\d{3})\b", name)
            fmt = None
            if fm:
                fmt = int(fm.group(1)) * 1000 + int(fm.group(2))
                name = _tidy(name[:fm.start()] + name[fm.end():])
            yr = re.search(rf"\b{YEAR}\b", desc) or re.search(rf"\b{YEAR}\b", name)
            rows.append(_mk(venue_id, f"{kind} - {zone}" if zone else kind, re.sub(rf"\s*\b{YEAR}\b", "", name),
                            _tail_producer(blk[-1]), f"{name} | {desc} | {price}", float(price),
                            year=yr.group(0) if yr else "-", fmt=fmt, guessed=True))
    return rows


# ==========================================================================
# 1505 Stappiamo (San Benedetto del Tronto): glasses first (VINI AL CALICE),
# then the bottles from the first 'CHAMPAGNE' heading: 'Producer' / 'Wine' /
# '€60' / 'grapes'; one producer may have several wines. Reds are not
# listed ('Da consultare lo scaffale'); food after '- I nostri piatti -'.
# ==========================================================================
ST_PRICE = re.compile(r"^€\s?(\d{1,4})(?:,00)?$")
ST_HEAD = re.compile(r"^(CHAMPAGNE|CREMANT|FRANCIACORTA|TRENTO DOC|METODO CLASSICO ITALIA|BIANCHI|ROSATI|ROSSI|PASSETTI)$")
ST_ZONE = re.compile(r"(?i)^(non specificare|italia|francia|borgogna|alsazia|loira|resto del mondo)$")


def b21_stappiamo_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    try:
        start = next(i for i, x in enumerate(lines) if x == "CHAMPAGNE" and i > lines.index("VINI AL CALICE"))
    except (StopIteration, ValueError):
        return []
    lines = lines[start:]
    rows: list[WineRow] = []
    kind, producer = "", None
    for i, s in enumerate(lines):
        if s.startswith("- I nostri piatti"):
            break
        if ST_HEAD.match(s):
            kind, producer = s.title(), None
            continue
        if ST_PRICE.match(s) or ST_ZONE.match(s):
            continue
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        m = ST_PRICE.match(nxt)
        if not m:
            if i >= 1 and not ST_PRICE.match(lines[i - 1]) or i == 0:
                producer = s                      # not the grapes line after a price
            continue
        prev, prev2 = lines[i - 1], lines[i - 2] if i >= 2 else ""
        prod = producer
        if ST_PRICE.match(prev2) or ST_ZONE.match(prev) or ST_HEAD.match(prev):
            prod = producer if not (ST_ZONE.match(prev) or ST_HEAD.match(prev)) else None
        grapes = lines[i + 2] if i + 2 < len(lines) and not ST_PRICE.match(lines[i + 2]) else None
        name = s
        if prod is None:
            name, prod = _guess_split(s)
        yr = re.search(rf"\b{YEAR}\b", name)
        rows.append(_mk(venue_id, kind, re.sub(rf"\s*\b{YEAR}\b", "", name), prod, f"{s} | {nxt}", float(m.group(1)),
                        year=yr.group(0) if yr else "-", grapes=grapes))
    return rows


# ==========================================================================
# 1507 Raggiazzurro (Senigallia): 'Wine' / 'Producer, Town[, Region]' / '€' /
# '45.00', group + zone headings in between. The house wine, glasses and
# carafes come before 'Bollicine Italiane'; the passiti at the end are
# sold by the glass (5-15 €) and are left out.
# ==========================================================================
RA_PRICE = re.compile(r"^\d{1,4}\.\d{2}$")


def b21_ragg_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    try:
        a = lines.index("Bollicine Italiane")
        b = lines.index("Vini Passiti ed Aromatizzati", a)
    except ValueError:
        return []
    lines = lines[a:b]
    rows: list[WineRow] = []
    ps = [i for i in range(2, len(lines) - 1) if lines[i] == "€" and RA_PRICE.match(lines[i + 1])]
    prev, zone = -2, ""
    for p in ps:
        heads = [x for x in lines[prev + 2:p - 2] if x != "No posts found."]
        prev = p
        if heads:
            zone = heads[-1]
        name, place = lines[p - 2], lines[p - 1]
        producer = _tidy(place.split(",")[0])
        g = re.search(r"\(([^)]*)\)\s*$", name)
        grapes = g.group(1) if g and not re.search(r"\d+\s*mesi", g.group(1)) else None
        g2 = re.search(r"\(([a-zà-ü ,]+)\)\s*$", place)
        if g2 and not grapes:
            grapes = g2.group(1)
        if grapes and g:
            name = _tidy(name[:g.start()])
        yr = re.search(rf"\b{YEAR}\b", name)
        rows.append(_mk(venue_id, zone, re.sub(rf"\s*\b{YEAR}\b", "", name), producer, f"{name} | {place}",
                        float(lines[p + 1]), year=yr.group(0) if yr else "-", grapes=grapes))
    return rows


# ==========================================================================
# 1508 Gassa (Senigallia): 'Producer – Place' / 'Wine 2021 | 28 eur[, cal. 8]'
# / 'grapes'; headings in between. Beers and ciders are left out; the
# glass price ('cal.') is ignored, the bottle price kept.
# ==========================================================================
GA_WINE = re.compile(r"^(.*?)\s*\|\s*(\d{1,4})\s?eur\b", re.I)


def b21_gassa_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    try:
        lines = lines[lines.index("Vedi la carta dei vini") + 1:lines.index("MENU FOOD")]
    except ValueError:
        return []
    joined: list[str] = []
    for x in lines:                       # 'Wine' / '2021 |' / '35' / 'eur' split over lines
        if joined and (x == "|" or x.endswith("|") or x == "eur" or re.fullmatch(r"\d{1,4}", x)) \
                and not GA_WINE.match(joined[-1]):
            joined[-1] = f"{joined[-1]} {x}"
        else:
            joined.append(x)
    lines = joined
    rows: list[WineRow] = []
    section, zone, skip = "", "", False
    after_wine = False
    for i, s in enumerate(lines):
        m = GA_WINE.match(s)
        if m:
            after_wine = True
            if skip:
                continue
            prev = lines[i - 1] if i else ""
            prev_is_grapes = i >= 2 and GA_WINE.match(lines[i - 2]) is not None
            producer = None if prev_is_grapes or GA_WINE.match(prev) else _tidy(prev.split(" – ")[0])
            text = _tidy(m.group(1))
            grapes = lines[i + 1] if i + 1 < len(lines) and not GA_WINE.match(lines[i + 1]) else None
            fm = re.search(r"(\d{2}),?(\d)?\s?cl\b", text)
            fmt = None
            if fm:
                fmt = int(fm.group(1)) * 10 + (int(fm.group(2)) if fm.group(2) else 0)
                text = _tidy(text[:fm.start()] + text[fm.end():])
            yr = re.search(rf"\b{YEAR}\b", text)
            name = _tidy(re.sub(rf"\b{YEAR}\b|\bS\.A\.", " ", text))
            rows.append(_mk(venue_id, f"{section} - {zone}" if zone and zone != section else section, name, producer,
                            s, float(m.group(2)), year=yr.group(0) if yr else "-", fmt=fmt,
                            grapes=grapes.replace(" – ", ", ") if grapes else None))
            continue
        if after_wine:                    # grapes line
            after_wine = False
            continue
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        if GA_WINE.match(nxt):            # producer line
            continue
        if s.isupper() or s in ("Champagne", "Rosati", "Rossi nazionali", "Rossi internazionali"):
            section, zone = s.title(), ""
            skip = s.startswith("BIRRE")
        elif "%" not in s and " – " not in s:
            zone = s
    return rows


# ==========================================================================
# 1518 Osteria La Gensola (Roma): 'Producer – Town (PR)' / '[2019 ]Wine DOC —
# € 90,00' / description / '13,00% vol'; zone headings ('Trento DOC',
# 'Piemonte – Langhe') and main headings ('Vini bianchi italiani',
# 'Champagne', 'Bollicine – Spumanti italiani').
# ==========================================================================
GE_WINE = re.compile(r"^(.*?)\s*—\s*€\s?([\d.]+,\d{2})\s*$")
GE_PROD = re.compile(r"^(.+?)\s*[–-]\s+.+\([A-Z]{2}\)\s*$|^(.+?)\s+[–-]\s+[A-ZÀ-Ü][\w'’ .-]+$")
GE_MAIN = re.compile(r"^(?:Vini .+|Champagne|Bollicine – .+)$")


def b21_gensola_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    try:
        lines = lines[lines.index("Carta dei Vini") + 1:]
    except ValueError:
        return []
    rows: list[WineRow] = []
    main, zone, producer = "", "", None
    for i, s in enumerate(lines):
        if s.startswith("RAW SERVIZI"):
            break
        m = GE_WINE.match(s)
        if m:
            text = re.sub(rf"^({YEAR})(?=[A-Z])", r"\1 ", m.group(1))
            yr = re.match(rf"^{YEAR}\b", text) or re.search(rf"\b(?:millesimo )?{YEAR}\b", text)
            year = re.search(YEAR, yr.group(0)).group(0) if yr else "-"
            fmt = 1500 if MAGNUM_RX.search(text) else None
            name = _tidy(re.sub(rf"\b(?:millesimo )?{YEAR}\b|\bMAGNUM\b", " ", text).strip(" –"))
            price = float(m.group(2).replace(".", "").replace(",", "."))
            rows.append(_mk(venue_id, f"{main} - {zone}" if zone else main, name, producer, s, price,
                            year=year, fmt=fmt))
            continue
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        if GE_MAIN.match(s) and len(s) < 45:
            main, zone, producer = s, "", None
        elif GE_WINE.match(nxt) and (GE_PROD.match(s) or not re.search(r"\d|%", s)) and len(s) < 70:
            pm = GE_PROD.match(s)
            producer = _tidy((pm.group(1) or pm.group(2)) if pm else s)
        elif len(s) < 40 and not re.search(r"\d|%|\.$", s) and not re.search(r"% vol", nxt) \
                and GE_WINE.match(lines[i + 2] if i + 2 < len(lines) else ""):
            zone = s
    return rows


# ==========================================================================
# 1481 Il Frantoio - Hotel Fontebella (Assisi), PDF: 'WINE  PRODUCER |
# REGION  € 64,00' then a grapes line; the glasses come first (until the
# second 'BOLLICINE | SPARKLING WINE'), beers / water / spirits at the end.
# In the vintage collection the region column holds the year.
# ==========================================================================
FB_ROW = re.compile(r"^(?:(.+?)\s{2,})?(.+?)\s*\|\s*(.+?)\s{2,}€\s?(\d[\d.,]*)\s*$")


def _fb_price(p: str) -> float:
    m = re.fullmatch(r"(\d+)[.,](\d{1,2})", p)
    if m:
        return float(f"{m.group(1)}.{m.group(2)}")
    return float(p.replace(".", "").replace(",", "."))


def b21_fontebella_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _pdf_lines(raw, layout=True)
    starts = [i for i, x in enumerate(lines) if x.strip().startswith("BOLLICINE | SPARKLING WINE")]
    if not starts:
        return []
    rows: list[WineRow] = []
    section, zone, last_wine = "", "", ""
    for raw_line in lines[starts[0]:]:
        s = raw_line.strip()
        if s.startswith(("BIRRE IN BOTTIGLIA", "ACQUE", "DISTILLATI")):
            break
        m = FB_ROW.match(s)
        if not m or "BOX" in s:
            if "|" in s and s.isupper() and "€" not in s:
                section, zone = s.split("|")[0].strip().title(), ""
            elif s.isupper() and len(s) < 30 and not s.startswith("*"):
                zone = s.title()
            continue
        wine, producer, reg = _tidy(m.group(1) or ""), _tidy(m.group(2)), m.group(3).strip()
        if not wine or not wine.isupper():       # another vintage of the wine above
            if not rows:
                continue
            wine = last_wine
        last_wine = wine
        year = reg if re.fullmatch(YEAR, reg) else None
        fmt = None
        if MAGNUM_RX.search(wine):
            fmt = 1500
        elif re.search(r"(?i)jeroboam|3 litri", wine):
            fmt = 3000
        fm = re.search(r"(?i)\bcl\.?\s?(\d{2})(?:,(\d))?\b", wine)
        if fm:
            fmt = int(fm.group(1)) * 10 + (int(fm.group(2)) if fm.group(2) else 0)
        yr = re.search(rf"(?<!\d){YEAR}(?!\d)", wine)
        year = year or (yr.group(0) if yr else "-")
        name = re.sub(rf"(?i)(?<!\d){YEAR}(?!\d)|\bmagnum\b|\bjeroboam\b|\(3 litri\)|\bcl\.?\s?\d{{2}}(?:,\d)?\b|\*|\bBIO\b",
                      " ", wine)
        price = _fb_price(m.group(4))
        rows.append(_mk(venue_id, f"{section} - {zone}" if zone else section, _tidy(name).title(),
                        producer.title(), s, price, year=year, fmt=fmt,
                        region=None if year and re.fullmatch(YEAR, reg) else reg.title()))
    return rows


# ==========================================================================
# 1496 Arturo Mare (Grottammare), PDF of centred blocks: 'Wine' (1-2 lines)
# / 'grapes' / 's.a.' or vintage / 'Producer' / 'Region' / '€38' (or
# '0,375 L €18', '1 L €30'); producer and vintage swap places in the
# Champagne part. Uppercase headings. The extra magnum / half-bottle
# offers ('Disponibile in formato ...') are left out; rows de-duplicated.
# ==========================================================================
AM_PRICE = re.compile(r"^(?:(\d+(?:,\d+)?)\s?L\s*)?€\s?(\d{1,4})(?:\s*\((\d+(?:,\d+)?)\s?L\))?$")
AM_HEAD = re.compile(r"^[A-Z’' ,]+$")
AM_VINT = re.compile(rf"^(?:s\.a\.|{YEAR})$")


def b21_arturo_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [x.strip() for x in _pdf_lines(raw, layout=True)]
    blocks, cur = [], []
    for x in lines + [""]:
        if x:
            cur.append(x)
        elif cur:
            blocks.append(cur)
            cur = []
    rows: list[WineRow] = []
    seen = set()
    section = ""
    for b in blocks:
        head = []
        while b and AM_HEAD.match(b[0]) and len(b[0]) > 3 and b[0] != "DOCG":
            head.append(b.pop(0))
        if head:
            section = " ".join(head).title()
            if section.startswith("Arturo Mare"):
                section = ""
        b = [x for x in b if not x.startswith("Disponibile") and not (x.startswith("€") and b.index(x) > 0
                                                                       and b[b.index(x) - 1].startswith("Disponibile"))]
        if len(b) < 5 or not section:
            continue
        pm = AM_PRICE.match(b[-1])
        if not pm:
            continue
        body = b[:-1]
        region = body.pop()
        vi = next((i for i in range(len(body) - 1, 0, -1) if AM_VINT.match(body[i])), None)
        if vi is None:
            continue
        vint = body.pop(vi)
        producer = body.pop()
        gi = next((i for i, x in enumerate(body) if i and (re.search(r"\d+\s?%|Corvina", x))), len(body) - 1)
        name = _tidy(" ".join(body[:gi]))
        grapes = _tidy(" ".join(body[gi:])) or None
        if not name:
            continue
        fmt = None
        vol = pm.group(1) or pm.group(3)
        if vol:
            fmt = int(round(float(vol.replace(",", ".")) * 1000))
        year = vint if vint != "s.a." else "-"
        key = (name, producer, year, fmt)
        if key in seen:
            continue
        seen.add(key)
        rows.append(_mk(venue_id, section, name, producer, " | ".join(b), float(pm.group(2)), year=year,
                        fmt=fmt, grapes=grapes, region=region))
    return rows


# ==========================================================================
# 1499 Osteria Il Gufetto (Gradara), PDF: 'Producer - Region' / 'Wine - Label
# DOC  € 24,00  [€ 6,00 glass]' / grapes / alcohol. Only the bottle price
# (first) is read. A few rows print the price on the producer line and the
# wine on the next one.
# ==========================================================================
GU_PRICE = re.compile(r"\s*(?:(DOCG|DOC|IGT|IGP|VDT)\s+)?€\s?(\d{1,4}),(\d{2})(?:\s+€.*)?$")
GU_PROD = re.compile(r"^(.+?)\s*[-–]\s*([A-Z][\w ]+)$")


def b21_gufetto_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [x.strip() for x in _pdf_lines(raw, layout=True)]
    rows: list[WineRow] = []
    section, producer, region, pending = "", None, None, None
    for s in lines:
        if s in ("VINI ROSSI", "VINI BIANCHI", "BOLLICINE"):
            section = s.title()
            continue
        if not section or not s or s.startswith(("Vitign", "Gradazione", "gradazione", "Bottiglia")):
            continue
        if s.startswith("Osteria il Gufetto"):
            break
        pm = GU_PRICE.search(s)
        head = s[:pm.start()] if pm else s
        g = GU_PROD.match(head)
        if pm and not head:
            continue
        if pm and g and "–" in head and not pm.group(1) and section == "Bollicine" and head.endswith("Veneto"):
            producer, region = _tidy(g.group(1)), g.group(2).strip()
            pending = pm
            continue
        if pm:
            text = _tidy(head)
            m = pm
        elif pending is not None:
            text, m = _tidy(s), pending
        else:
            if g:
                producer, region = _tidy(g.group(1)), _tidy(g.group(2))
            continue
        pending = None
        name = _tidy(re.sub(r"\s+[-–]\s+", " ", text))
        if m.group(1):
            name = f"{name} {m.group(1)}"
        yr = re.search(r"’(\d{2})\b", name)
        rows.append(_mk(venue_id, section, re.sub(r"’\d{2}\b", "", name).strip(), producer, s,
                        float(f"{m.group(2)}.{m.group(3)}"), year=f"20{yr.group(1)}" if yr else "-", region=region))
        producer = None
    return rows


# ==========================================================================
# 1480 Gnammeria da Giò (Perugia): 'Wine' / 'Producer | Region - grapes' (or
# just 'Producer') / '€15,00'; Rossi and Bianchi. 'Passiti e distillati'
# (sold by the glass) is left out.
# ==========================================================================
def b21_gnammeria_html(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    try:
        a = lines.index("Rossi", lines.index("Passiti e distillati") + 1)
        b = lines.index("Passiti e distillati", a)
    except ValueError:
        return []
    lines = lines[a:b]
    rows: list[WineRow] = []
    section = ""
    for i, s in enumerate(lines):
        if s in ("Rossi", "Bianchi"):
            section = s
            continue
        m = re.fullmatch(r"€\s?(\d{1,4}),(\d{2})", s)
        if not m or i < 2:
            continue
        wine, info = lines[i - 2], lines[i - 1]
        producer, _, rest = info.partition("|")
        region, _, grapes = rest.partition(" - ")
        rows.append(_mk(venue_id, section, _tidy(wine), _tidy(producer), f"{wine} | {info} | {s}",
                        float(f"{m.group(1)}.{m.group(2)}"), region=_tidy(region) or None,
                        grapes=_tidy(grapes).rstrip(".") or None))
    return rows


# ==========================================================================
# 1521 SEEN by Olivier (Roma), PDF: letter-spaced text in two columns per
# page, so it is read with pdfplumber (installed by the workflow), one half
# page at a time. 'WINE | PRODUCER 2019 130' / 'GRAPES'; uppercase zone
# headings, section headings like 'Red wines | Vini rossi'. The first half
# page is the glass list ('Wine by the glass') and is left out.
# ==========================================================================
SE_ROW = re.compile(r"^(.+?)\s*\|\s*(.+?)\s+(NV|\d{4})\s+(\d{1,2}\.\d{3}|\d{2,4})$")
SE_SECTION = re.compile(r"^(?:Champagne|Sparkling wine|[A-Z][a-zè]+ wines \| .+)$")


def _seen_halves(raw: bytes) -> list[list[str]]:
    import io
    try:
        import pdfplumber
    except ImportError:                                  # pragma: no cover
        return []
    out = []
    with pdfplumber.open(io.BytesIO(raw)) as pdf:
        for p in pdf.pages:
            w = p.width
            for bb in ((0, 0, w / 2, p.height), (w / 2, 0, w, p.height)):
                t = p.crop(bb).extract_text(x_tolerance=2) or ""
                out.append([clean_space(x) for x in t.split("\n") if x.strip()])
    return out


def b21_seen_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    section, zone = "", ""
    for half in _seen_halves(raw):
        if half and GLASS_RX.search(half[0]) or (half and half[0].startswith("Wine by the glass")):
            continue
        after_wine = False
        for i, s in enumerate(half):
            m = SE_ROW.match(s)
            if m:
                after_wine = True
                wine = _tidy(m.group(1))
                fm = re.search(r"\((\d+(?:,\d)?)\s?CL\)", wine)
                fmt = int(round(float(fm.group(1).replace(",", ".")) * 10)) if fm else None
                if fm:
                    wine = _tidy(wine[:fm.start()] + wine[fm.end():])
                if MAGNUM_RX.search(wine) or zone == "Magnum":
                    fmt = 1500
                rows.append(_mk(venue_id, f"{section} - {zone}" if zone else section, wine.title(),
                                _tidy(m.group(2)).title(), s, float(m.group(4).replace(".", "")),
                                year="-" if m.group(3) == "NV" else m.group(3), fmt=fmt))
                continue
            if SE_SECTION.match(s):
                section, zone = s.split("|")[0].strip(), ""
            elif s == "EUR":
                pass
            elif after_wine:
                after_wine = False
                if rows and rows[-1].grapes is None:
                    rows[-1].grapes = s.title()
            elif s.isupper() and i + 1 < len(half) and SE_ROW.match(half[i + 1]):
                zone = s.split("|")[-1].strip().title()
    return rows


# ==========================================================================
# 1489 Enoteca Properzio (Spello), Shopify (fetcher 'shopify'): titles are
# 'Wine Producer 2022 0.75 lt.', the vendor is the producer (sometimes
# shortened) or the shop itself. Only 0.75 l bottles: large formats, half
# bottles and gift boxes are left out (Paolo's note).
# ==========================================================================
PR_FMT = re.compile(r"\s*(\d+(?:[.,]\d+)?)\s*lt\.?\s*$", re.I)
PR_SKIP = re.compile(r"(?i)\b(?:confezion\w*|cassett\w*|cofanett\w*|box|kit|degustazion\w*|gift|carta regalo|"
                     r"grappa|whisk[ey]+|gin|rum|vodka|amaro|liquore|cognac|birra|olio|aceto)\b|\bx\s?\d\b|\d\s?x\b")


PR_SMALL = {"di", "del", "della", "dei", "degli", "delle", "de", "la", "le", "il", "lo", "d'", "&", "e"}


def _vendor_tail(title: str, vendor: str) -> tuple[str, str | None]:
    """Strip from the end of the title the words that belong to the vendor ('Rosso di Montalcino Poggio di
    Sotto' / 'Poggio di Sotto'). The producer is the vendor; None when no vendor word ends the title."""
    vt = {t.lower().strip("’'") for t in re.findall(r"[\w’'&-]+", vendor)}
    toks = title.split()
    i = len(toks)
    while i > 1 and (toks[i - 1].lower().strip("’'.") in vt):
        i -= 1
    first = vendor.split()[0].lower() if vendor.split() else ""
    while i < len(toks) and toks[i].lower() in PR_SMALL and toks[i].lower() != first:   # not on 'di'
        i += 1
    if i == len(toks) or not any(t.lower() not in PR_SMALL for t in toks[i:]):
        return title, None
    return " ".join(toks[:i]), vendor


def b21_properzio_shopify(venue_id: str, raw: bytes) -> list[WineRow]:
    rows: list[WineRow] = []
    seen = set()
    for p in json.loads(raw).get("products", []):
        title = clean_space(p.get("title") or "")
        fm = PR_FMT.search(title)
        if not fm or PR_SKIP.search(title):
            continue
        litres = float(fm.group(1).replace(",", "."))
        if abs(litres - 0.75) > 0.01:
            continue
        title = title[:fm.start()]
        yr = re.search(rf"\b{YEAR}\b", title)
        name = _tidy(re.sub(rf"\s*\b{YEAR}\b", " ", title))
        vendor = clean_space(p.get("vendor") or "")
        producer = None
        name = re.sub(r"(?i)\s+per enoteca properzio\b", "", name)
        shop = not vendor or re.search(r"(?i)properzio", vendor)
        if shop:
            name, producer = _guess_split(name)
        else:
            vendor = vendor.title() if vendor.islower() or vendor.isupper() else vendor
            name2, producer = _vendor_tail(name, vendor)
            if producer and len(re.findall(r"\w{3,}", name2)) > 1 or name2.lower() not in ("chateau", "château"):
                name = name2 if producer else name
            producer = vendor
        if producer is None:
            continue
        price = None
        for v in p.get("variants") or []:
            price = _price(str(v.get("price") or "")) or price
        key = (name.lower(), producer.lower(), yr.group(0) if yr else "-")
        if key in seen:
            continue
        seen.add(key)
        rows.append(_mk(venue_id, "Vini", name, producer, f"{p.get('title')} | {vendor}", price,
                        year=yr.group(0) if yr else "-", guessed=True))
    return rows


# ==========================================================================
# 1506 Galli Enoteca (Senigallia), PrestaShop (fetcher 'prestashop'): the
# generic importer, then only 0.75 l bottles (no magnums / half bottles /
# boxes, Paolo's note) and the brand cleaned ('Produttore - Barolo (CN)').
# ==========================================================================
GL_SKIP = re.compile(r"(?i)\b(?:confezion\w*|cassett\w*|cofanett\w*|box|kit|selezione \d|\d\s?bottiglie|"
                     r"astucci\w*|magnum|jeroboam|mathusalem|mezza|bag in box)\b|\bx\s?\d\b|\d\s?x\s?\d")


def b21_galli_presta(venue_id: str, raw: bytes) -> list[WineRow]:
    from .shops import prestashop
    rows = []
    for r in prestashop(venue_id, raw):
        if r.format_ml != 750 or GL_SKIP.search(r.raw.split(" | ")[0]):
            continue
        r.wine = _tidy(re.sub(rf"\s*\b{YEAR}\b", " ", r.wine)) or r.wine
        if r.producer:
            r.producer = _tidy(re.split(r"\s+[-–]\s+", r.producer)[0])
            if r.producer.isupper() or r.producer.islower():
                r.producer = r.producer.title()
            w2, ok = _vendor_tail(r.wine, r.producer)
            if ok and re.search(r"\w{3,}", w2):
                r.wine = w2
        rows.append(r)
    return rows


# ==========================================================================
# 1478 Luce (Perugia), PDF: 'Wine 2022 - Producer      44' / 'Town (PG) -
# grapes'. The drinks, beers and glass list come first (bottles start at
# 'RIFERMENTATI IN BOTTIGLIA'), spirits at the end ('AMARI & LIQUORI'); the
# sweet wines after them have glass + bottle columns: the bottle price is
# the last one, rows with only a glass price are left out.
# ==========================================================================
LU_ROW = re.compile(r"^(?P<w>.+?)\s+[-–]\s+(?P<p>[^-–]*?)\s{2,}(?:(?P<g>\d{1,3})\s{2,})?(?P<b>\d{1,4}|—)(?:\s{2,}\S.*)?$")
LU_MAIN = re.compile(r"^(?:VINI .+|RIFERMENTATI .+|METODO CLASSICO .+|CHAMPAGNE.*)$")


def b21_luce_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [x.strip() for x in _pdf_lines(raw, layout=True)]
    try:
        a = next(i for i, x in enumerate(lines) if x.startswith("RIFERMENTATI IN BOTTIGLIA"))
    except StopIteration:
        return []
    rows: list[WineRow] = []
    main, zone, skip, sweet = "", "", False, False
    for i in range(a, len(lines)):
        s = lines[i]
        if not s:
            continue
        if s.startswith(("AMARI & LIQUORI", "SPIRITS")):
            skip = True
            continue
        if s.startswith("VINI DOLCI"):
            skip, sweet, main, zone = False, True, "Vini dolci e ossidativi", ""
            continue
        if skip:
            continue
        m = LU_ROW.match(s)
        if not m:
            if LU_MAIN.match(s) and s.isupper():
                main, zone = re.split(r"\s*(?:/{1,2}|\\{1,2})\s*", s)[0].capitalize(), ""
            elif s.isupper() and 3 < len(s) < 40 and not re.search(r"\d|WINE|PET NAT", s) and s != "ORANGE":
                zone = s.title()
            continue
        wine, producer, glass, bottle = m.group("w"), _tidy(m.group("p")), m.group("g"), m.group("b")
        if sweet and not glass and bottle != "—" and int(bottle) < 30:
            continue                                        # glass price only
        if not producer and i + 1 < len(lines):
            producer = _tidy(lines[i + 1])
        fmt = None
        if re.search(r"(?i)\bmagnum\b", wine + " " + producer):
            fmt = 1500
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        mf = re.search(r"(\d{3})\s?ml\b", nxt)
        if mf:
            fmt = int(mf.group(1))
        producer = _tidy(re.sub(r"(?i)\bmagnum\b(?:\s*1,5\s?l)?|\*|\[[^]]*\]", " ", producer))
        yr = re.search(rf"\b{YEAR}\b", wine)
        name = _tidy(re.sub(rf"(?i)\b{YEAR}\b|\bmagnum\b(?:\s*1,5\s?l)?|\*|\[[^]]*\]|\bB-(?=\d)", " ", wine))
        price = None if bottle == "—" else float(bottle)
        rows.append(_mk(venue_id, f"{main} - {zone}" if zone else main, name, producer, s, price,
                        year=yr.group(0) if yr else "-", fmt=fmt))
    return rows


REGION_IMPORTERS = {
    "b21_luce_pdf": b21_luce_pdf,
    "b21_galli_presta": b21_galli_presta,
    "b21_properzio_shopify": b21_properzio_shopify,
    "b21_seen_pdf": b21_seen_pdf,
    "b21_gnammeria_html": b21_gnammeria_html,
    "b21_gufetto_pdf": b21_gufetto_pdf,
    "b21_arturo_pdf": b21_arturo_pdf,
    "b21_fontebella_pdf": b21_fontebella_pdf,
    "b21_gensola_html": b21_gensola_html,
    "b21_gassa_html": b21_gassa_html,
    "b21_ragg_html": b21_ragg_html,
    "b21_stappiamo_html": b21_stappiamo_html,
    "b21_polo_pages": b21_polo_pages,
    "b21_mascalzone_html": b21_mascalzone_html,
    "b21_vicoletto_html": b21_vicoletto_html,
    "b21_emme_html": b21_emme_html,
    "b21_almare_html": b21_almare_html,
    "b21_laghetto_html": b21_laghetto_html,
    "b21_foco_html": b21_foco_html,
    "b21_giardino_html": b21_giardino_html,
    "b21_vera_html": b21_vera_html,
    "b21_foodboard_html": b21_foodboard_html,
    "b21_civico_html": b21_civico_html,
    "b21_b24_pdf": b21_b24_pdf,
    "b21_nino_pdf": b21_nino_pdf,
    "b21_ginestra_pdf": b21_ginestra_pdf,
    "b21_scudiero_pdf": b21_scudiero_pdf,
    "b21_attico_pdf": b21_attico_pdf,
    "b21_emilia_pdf": b21_emilia_pdf,
    "b21_sanpietro_pdf": b21_sanpietro_pdf,
    "b21_jacopone_pdf": b21_jacopone_pdf,
    "b21_radici_pdf": b21_radici_pdf,
    "b21_santacecilia_pdf": b21_santacecilia_pdf,
}

REGION_FETCHERS = {"b21_pages": pages_fetch}      # "url1 | url2" -> one JSON blob (shops.pages_fetch)
