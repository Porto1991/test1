"""Importers for batch 13 of Paolo's list (n. 836-878: Trentino and South Tyrol
hotels, mountain huts, restaurants and wine shops). Sources are in
sources_b13.json (ids ``n<n>_<slug>``); every name here starts with ``b13_``.

Most venues publish a PDF printed from their own layout: each has a small
importer built on the shared helpers below (price at the end of the line,
section headers in Italian / German / English, year and format from the name).
Paolo's per-venue exclusions (glasses, half bottles, magnums, spirits, beer...)
are applied with ``_keep_formats`` and the skip sections; pipeline.keep_row
removes the rest.

Platforms:
- EnoWeb (importers.enoweb), with a size filter for the venues where Paolo
  asked to drop half bottles / large formats;
- Vinoteqa: the public page /<lang>/public/carte/<id> is a Nuxt app that asks
  https://app.vinoteqa.com/query (GraphQL, no login) for getWineList(userId:
  "u_<id>"). ``b13_vinoteqa_fetch`` sends that one POST (robots.txt checked).
"""
from __future__ import annotations

import json
import re

import time

import requests

from .fetch import UA, TIMEOUT, allowed_by_robots
from .importers import IMPORTERS, pdf_to_text
from .model import WineRow
from .shops import Blocked, _is_not_wine, _get, _soup, _split_urls, _with_param, _format, _section_from_words, _row, PAUSE, pages_fetch
from .textutil import clean_space, find_vintage

YEAR_RX = re.compile(r"(?<![\d,.])(19[4-9]\d|20[0-3]\d)(?![\d,.])")
PRICE_TAIL = re.compile(
    r"(?:€|EUR|Euro)?\s*(\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d{1,5}(?:[.,]\d{1,2})?)\s*(?:€|EUR|Euro|,-)?\s*$", re.I)

# --------------------------------------------------------------------------
# Shared helpers
# --------------------------------------------------------------------------
SECTIONS = [  # (regex on a header line, section name); first match wins
    (re.compile(r"champagne|champagner", re.I), "Champagne"),
    (re.compile(r"spumant|sekt\b|schaumw|sparkling|bollicin|franciacorta|trento\s*doc|trentodoc|perlw|frizzant|"
                r"prosecco|cr[ée]mant|metodo classico|pet.?nat|bubbles", re.I), "Bollicine"),
    (re.compile(r"ros[éèe]s?\b|rosati|rosato|ros[éèe]w|kretzer", re.I), "Rosati"),
    (re.compile(r"orange|macerat|maischeg", re.I), "Orange"),
    (re.compile(r"dessert|dolci\b|dolce\b|s[üu]ßw|süss|suess|sweet|passit|vin santo|edelsüß|liquoros|fortif|"
                r"port\b|porto\b|madeira|sherry|marsala", re.I), "Dolci"),
    (re.compile(r"bianc|wei(?:ß|ss)w|weisswein|weißwein|white|\bweiss\b|\bweiß\b|blanc", re.I), "Bianchi"),
    (re.compile(r"ross[io]|rotw|rotwein|\bred\b|\brot\b|rouge", re.I), "Rossi"),
]
SKIP_SEC = re.compile(r"calic|bicchier|\bglas\b|glass|offen|ausschank|coravin|grapp|destill|distill|schnaps|brand\b|"
                      r"spirit|birr|bier|beer|analcol|alkoholfrei|alcohol.?free|wasser|acqua|water|bibit|softdrink|"
                      r"aperitiv|cocktail|liqu|vermouth|amar[oi]\b|spirituos|digestiv|edelbr|sfus|caraff|karaf", re.I)


def section_of(line: str) -> str | None:
    for rx, name in SECTIONS:
        if rx.search(line):
            return name
    return None


def fmt_of(s: str, default: int = 750) -> int:
    t = s.lower()
    m = re.search(r"(?<![\d,.])(\d{1,2}(?:[.,]\d{1,3})?)\s*(?:lt\.?|l\b|liter|litri|ltr)", t)
    if m:
        v = float(m.group(1).replace(",", "."))
        if 0.05 <= v <= 30:
            return int(round(v * 1000))
    m = re.search(r"\((0[,.]\d{2,3})\)", t)
    if m:
        return int(round(float(m.group(1).replace(",", ".")) * 1000))
    m = re.search(r"(?<![\d,.])(\d{2,4})\s*ml\b", t)
    if m:
        return int(m.group(1))
    m = re.search(r"(?<![\d,.])(\d{2,3})\s*cl\b", t)
    if m:
        return int(m.group(1)) * 10
    if re.search(r"double magnum|doppelmagnum|doppio magnum", t):
        return 3000
    if re.search(r"jeroboam", t):
        return 3000
    if re.search(r"\bmagnum\b", t):
        return 1500
    if re.search(r"\bmezz[ae]\b|\bhalbe\b|\bhalf\b", t):
        return 375
    return default


def price_of(s: str) -> float | None:
    s = re.sub(r"[€\s]|EUR|&euro;|\xa0", "", s or "")
    if re.fullmatch(r"\d{1,3}\.\d{3},\d{1,2}|\d+,\d{3}\.\d{1,2}", s):
        s = s.replace(".", "").replace(",", ".") if "," in s[-3:] else s.replace(",", "")
        return float(s)
    if not s:
        return None
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?", s):
        a, _, b = s.partition(",")
        return float(a.replace(".", "") + "." + (b or "0"))
    return float(s.replace(",", "."))


FMT_WORDS = re.compile(r"(?i)\b(?:double\s+magnum|doppel\s*magnum|magnum|jeroboam|\d{1,2}(?:[.,]\d{1,3})?\s*(?:lt\.?|l\b|liter|ltr)|"
                       r"\d{2,4}\s*ml\b|\d{2,3}\s*cl\b)")


def tidy(s: str | None) -> str:
    s = clean_space(s or "")
    return clean_space(re.sub(r"^[\s,;:–—\-|·•*/]+|[\s,;:–—\-|·•*/]+$", "", s))


def clean_name(s: str) -> str:
    s = YEAR_RX.sub(" ", s)
    s = FMT_WORDS.sub(" ", s)
    s = re.sub(r"\s*\|\s*", " ", s)
    s = re.sub(r"\(\s*\)", " ", s)
    s = re.sub(r"(?:^|\s)/\d{2,4}\b|\b\d{2}/\d{2}\b", " ", s)
    return tidy(s)


def mkrow(venue_id: str, section: str, wine: str, producer: str | None, price: float | None, raw: str,
          vintage_src: str | None = None, fmt: int | None = None, region: str | None = None,
          grapes: str | None = None) -> WineRow:
    vs = vintage_src if vintage_src is not None else wine
    f = fmt if fmt is not None else fmt_of(wine + " " + (raw or ""))
    producer = tidy(producer) or None
    flags = []
    if not producer:
        flags.append("producer_missing")
    if price is None:
        flags.append("price_missing")
    return WineRow(venue_id=venue_id, section=section or "?", wine=clean_name(wine), producer=producer,
                   vintage=find_vintage(vs), format_ml=f, price_bottle=price, region=region, grapes=grapes,
                   raw=clean_space(raw)[:400], flags=flags)


def keep_formats(rows: list[WineRow], lo: int = 700, hi: int = 1000) -> list[WineRow]:
    """Paolo's 'escludere mezze bottiglie e magnum': bottles of lo..hi ml only."""
    return [r for r in rows if lo <= r.format_ml <= hi and r.wine and not _is_not_wine(r.wine)]


def split_cols(line: str) -> list[str]:
    return [c.strip() for c in re.split(r"\s{2,}|\t+", line.strip()) if c.strip()]


class Sections:
    """Tracks the current section and whether it is one to skip."""

    def __init__(self, start: str = "?"):
        self.name = start
        self.skip = False

    def feed(self, line: str, allow_skip: bool = True) -> bool:
        """Returns True when the line is a header that changed the state."""
        if allow_skip and SKIP_SEC.search(line):
            self.skip = True
            return True
        s = section_of(line)
        if s:
            self.name, self.skip = s, False
            return True
        return False


# --------------------------------------------------------------------------
# EnoWeb with a size filter (n. 843 Ütia de Bioch: no halves, no large formats)
# --------------------------------------------------------------------------
def b13_enoweb_750(venue_id: str, raw: bytes) -> list[WineRow]:
    return keep_formats(IMPORTERS["enoweb"](venue_id, raw), 700, 1000)


def b13_enoweb_nosmall(venue_id: str, raw: bytes) -> list[WineRow]:
    """No glass-sized entries (< 375 ml); halves and magnums kept."""
    return [r for r in IMPORTERS["enoweb"](venue_id, raw) if r.format_ml >= 375]


# --------------------------------------------------------------------------
# Vinoteqa (n. 853, 861, 862)
# --------------------------------------------------------------------------
VINOTEQA_API = "https://app.vinoteqa.com/query"
VINOTEQA_Q = ("query GetWinelist($userId: ID!) { getWineList(userId: $userId) { title { it de en } "
              "wines { data { type name winery country } size vintage price visible } "
              "children { title { it de en } wines { data { type name winery country } size vintage price visible } "
              "children { title { it de en } wines { data { type name winery country } size vintage price visible } "
              "children { title { it de en } wines { data { type name winery country } size vintage price visible } "
              "} } } } }")
VQ_SIZE = {"BOTTLE": 750, "MAGNUM": 1500, "HALF_BOTTLE": 375, "HALF_LITER": 500, "JEROBOAM": 3000,
           "DOUBLE_MAGNUM": 3000, "LITER": 1000, "QUARTER": 250, "IMPERIAL": 6000, "METHUSALEM": 6000,
           "REHOBOAM": 4500, "SALMANAZAR": 9000}
VQ_TYPE = {"RED": "Rossi", "WHITE": "Bianchi", "ROSE": "Rosati", "SPARKLING": "Bollicine",
           "ROSE_SPARKLING": "Bollicine", "DESSERT": "Dolci", "FORTIFIED": "Dolci", "ORANGE": "Orange"}


def b13_vinoteqa_fetch(list_url: str) -> bytes:
    m = re.search(r"/public/carte/([0-9a-z]{26})", list_url)
    if not m:
        raise ValueError(f"no Vinoteqa id in {list_url}")
    if not allowed_by_robots(list_url) or not allowed_by_robots(VINOTEQA_API):
        raise Blocked(f"robots.txt disallows {list_url}")
    r = requests.post(VINOTEQA_API, json={"operationName": "GetWinelist", "query": VINOTEQA_Q,
                                          "variables": {"userId": "u_" + m.group(1)}},
                      headers={"User-Agent": UA, "Content-Type": "application/json"}, timeout=TIMEOUT)
    if r.status_code in (401, 403, 429):
        raise Blocked(f"HTTP {r.status_code} for {VINOTEQA_API}")
    r.raise_for_status()
    return r.content


def b13_vinoteqa(venue_id: str, raw: bytes) -> list[WineRow]:
    data = json.loads(raw)
    rows: list[WineRow] = []

    def walk(node: dict, path: list[str]) -> None:
        t = clean_space(((node.get("title") or {}).get("it")) or ((node.get("title") or {}).get("de")) or "")
        p = path + ([t] if t else [])
        if any(SKIP_SEC.search(x) for x in p):
            return
        for w in node.get("wines") or []:
            if w.get("visible") is False:
                continue
            d = w.get("data") or {}
            name = clean_space(d.get("name") or "")
            if not name:
                continue
            ml = VQ_SIZE.get(w.get("size") or "BOTTLE", 750)
            price = (w.get("price") or 0) / 100 or None
            vint = w.get("vintage") or None
            rows.append(WineRow(
                venue_id=venue_id, section=VQ_TYPE.get(d.get("type") or "", " / ".join(p) or "?"),
                wine=name, producer=clean_space(d.get("winery") or "") or None,
                vintage=int(vint) if vint and 1900 < int(vint) < 2100 else None, format_ml=ml,
                price_bottle=price, region=" / ".join(p) or None,
                raw=f'{name} | {d.get("winery")} | {vint} | {w.get("size")} | {w.get("price")}',
                flags=[] if price else ["price_missing"]))
        for c in node.get("children") or []:
            walk(c, p)

    for n in (data.get("data") or {}).get("getWineList") or []:
        walk(n, [])
    return [r for r in rows if r.format_ml >= 375 and not _is_not_wine(r.wine)]


# --------------------------------------------------------------------------
# Generic line loop for PDFs with the price at the end of the line
# --------------------------------------------------------------------------
def tail_price(line: str, two: bool = False):
    """(rest, price, second_price) when the line ends with a price, else None."""
    t = line.rstrip()
    t = re.sub(r"\s*(?:€|EUR|Euro)\s*$", "", t, flags=re.I) if not two else t
    m2 = re.search(r"(?:€\s*)?(\d{1,4}(?:[.,]\d{2})?)\s*(?:€)?\s+(?:€\s*)?(\d{1,4}(?:[.,]\d{2})?)\s*(?:€|EUR)?\s*$", t) if two else None
    if m2:
        return t[:m2.start()], price_of(m2.group(1)), price_of(m2.group(2))
    m = re.search(r"(?:(?<=\s)|(?<=€)|^)(?:€|EUR|Euro)?\s*(\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d{1,5}(?:[.,]\d{1,2})?)\s*(?:€|EUR|Euro|,-)?\s*$", t, re.I)
    if not m:
        return None
    gap = t[:m.start(1)]
    rest = re.sub(r"(?:€|EUR|Euro)?\s*$", "", gap, flags=re.I)
    if not rest.strip():
        return "", price_of(m.group(1)), None
    # the price must stand apart from the text (two spaces, a tab or a € sign)
    if not re.search(r"(\s{2,}|\t|€\s*|EUR\s*)$", gap) and not re.search(r"(?:€|EUR)", line[m.start(1):], re.I):
        return None
    return rest, price_of(m.group(1)), None


HEADER_MAX = 70


def run_lines(venue_id: str, text: str, cells_fn, start: str = "?", header_rx: re.Pattern | None = None,
              skip_rx: re.Pattern | None = SKIP_SEC, two: bool = False, min_price: float = 12.0) -> list[WineRow]:
    """cells_fn(rest_of_line, cells) -> (wine, producer, vintage_src) or None."""
    sec = Sections(start)
    rows: list[WineRow] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        tp = tail_price(line, two)
        if tp is None or not tp[0].strip():
            h = line.strip()
            if len(h) <= HEADER_MAX and (header_rx is None or header_rx.search(h)):
                if skip_rx is not None and skip_rx.search(h):
                    sec.skip = True
                else:
                    s = section_of(h)
                    if s:
                        sec.name, sec.skip = s, False
            continue
        rest, price, p2 = tp
        if sec.skip or price is None or price < min_price:
            continue
        got = cells_fn(rest, split_cols(rest))
        if not got:
            continue
        wine, producer, vsrc = got
        if not wine or len(wine) < 2:
            continue
        r = mkrow(venue_id, sec.name, wine, producer, price, line, vintage_src=vsrc)
        if p2 is not None:
            r.flags.append(f"takeaway:{p2}")
        rows.append(r)
    return rows


def split_year(s: str):
    """'Name 2019 Producer' -> (name, '2019', producer) at the last year; else None."""
    ms = list(YEAR_RX.finditer(s))
    if not ms:
        return None
    m = ms[-1]
    return s[:m.start()], m.group(1), s[m.end():]


# n. 838 nif: alpine taste -------------------------------------------------
NIF_START = re.compile(r"^([A-ZÀ-ÖØ-Ý0-9][A-ZÀ-ÖØ-Ý0-9 .’'&\-]{2,}),\s+(.+)$")


def b13_nif(venue_id: str, raw: bytes) -> list[WineRow]:
    """'PRODUCER, WINE (grapes) - notes ....  52,00  41,00' (in sala / take-away),
    entries wrapped over several lines; 'ND' = not available (skipped)."""
    text = pdf_to_text(raw)
    sec = Sections("Bollicine")
    rows: list[WineRow] = []
    cur = None

    def flush():
        nonlocal cur
        if cur and cur["prices"]:
            p1, p2 = cur["prices"]
            name = re.split(r"\s+-\s+|\(|\bvendemmia\b|\bsbocc", cur["name"])[0]
            r = mkrow(venue_id, cur["sec"], name.title() if name.isupper() else name, cur["prod"].title(), p1,
                      cur["raw"], vintage_src=cur["name"])
            if p2:
                r.flags.append(f"takeaway:{p2}")
            rows.append(r)
        cur = None

    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        pm = re.search(r"(\d{1,4},\d{2})\s+(\d{1,4},\d{2})\s*$", s)
        nd = re.search(r"\bND\s*$", s)
        body = s[:pm.start()].strip() if pm else (s[:nd.start()].strip() if nd else s)
        m = NIF_START.match(body)
        if m and not re.match(r"^(DOSAGGIO|EXTRA BRUT|BRUT):", body):
            flush()
            cur = {"prod": m.group(1), "name": m.group(2), "prices": None, "raw": s, "sec": sec.name}
        elif not pm and not nd and len(body) < 50 and body.isupper():
            flush()
            if re.search(r"BIRR|CALIC|BICCHIER|ANALCOL", body):
                sec.skip = True
            else:
                sx = section_of(body) or ("Rossi" if "PINOT NERO" in body else None)
                if sx:
                    sec.name, sec.skip = sx, False
            continue
        if cur is not None:
            if sec.skip:
                cur = None
                continue
            if pm and cur["prices"] is None:
                cur["prices"] = (price_of(pm.group(1)), price_of(pm.group(2)))
                cur["raw"] += " " + s
            elif nd and cur["prices"] is None:
                cur = None
    flush()
    return keep_formats(rows, 700, 1000)


# n. 840 Villa Orso Grigio: 'NAME | year | producer | place |  price' -------
GRAPEY = re.compile(r"(?i)chardonnay|pinot|trento doc|merlot|cabernet|traminer|sauvignon|lagrein|teroldego")


def b13_orsogrigio(venue_id: str, raw: bytes) -> list[WineRow]:
    text = pdf_to_text(raw)
    lines, buf = [], ""
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        if buf:
            s = buf + " " + s
            buf = ""
        if "|" in s and not re.search(r"\|\s*\d{2,4}\s*$", s):
            buf = s
            continue
        lines.append(s)
    sec = Sections("Bollicine")
    rows = []
    for s in lines:
        m = re.search(r"\|\s*(\d{2,4})\s*$", s)
        if not m:
            if len(s) < 70:
                sec.feed(s)
            continue
        cells = [c.strip() for c in s[:m.start()].split("|") if c.strip()]
        if not cells:
            continue
        name, rest = cells[0], cells[1:]
        vs = ""
        if rest and re.fullmatch(r"(?:s\.a\.|\d{4}(?:/\d{2,4})?)", rest[0], re.I):
            vs = rest.pop(0)
        prod = None
        if rest:
            prod = rest[0]
            if GRAPEY.search(prod):
                prod = rest[1] if len(rest) > 2 else None
        vint = vs if re.fullmatch(r"\d{4}", vs) else ""
        rows.append(mkrow(venue_id, sec.name, name.title() if name.isupper() else name, prod,
                          price_of(m.group(1)), s, vintage_src=vint))
    return rows


# n. 841 Baita Sofie (Seceda): 'code  name  [producer]  [year]  price €' ---
SECEDA_NOT_PROD = re.compile(r"(?i)^(?:\d+(?:[.,]\d+)?\s*(?:lt\.?|l)?|blanc de \w+|napa valley|oregon|bordeaux|bourgogne|"
                             r"sonoma|toscana|piemonte|barolo|chianti|riserva)$")


def b13_seceda(venue_id: str, raw: bytes) -> list[WineRow]:
    def cells(rest, c):
        if not c or not re.fullmatch(r"\d{3,4}", c[0]):
            return None
        c = c[1:]
        if not c:
            return None
        name, prod, vs = c[0], None, ""
        for x in c[1:]:
            if YEAR_RX.fullmatch(x):
                vs = x
            elif SECEDA_NOT_PROD.match(x) or FMT_WORDS.fullmatch(x) or re.fullmatch(r"\d+(?:[.,]\d+)?\s*(?:lt\.?|l)?", x):
                name += " " + x if FMT_WORDS.search(x) or "lt" in x.lower() or re.match(r"0[,.]\d", x) else ""
            else:
                prod = x
        return name, prod, vs
    text = pdf_to_text(raw)
    text = re.sub(r"(?m)^(\s*)Alto Adige\s*$", r"\1Vini Bianchi Alto Adige", text, count=1)   # whites have no header
    skip = re.compile(r"(?i)magnum|" + SKIP_SEC.pattern)
    rows = run_lines(venue_id, text, cells, start="Bollicine", skip_rx=skip)
    for r in rows:
        if r.format_ml == 750 and re.search(r"0[,.]375", r.raw):
            r.format_ml = 375
    return keep_formats(rows, 700, 1000)


# n. 845 Hotel Steinrösl: 'L  Name Year Producer   [1,5 Lt]   63,00' -------
def learn_suffix_split(items: list[str]):
    """Learn producers from 'Name YEAR Producer' lines, then split lines without
    a year at the longest learnt (or known) producer suffix."""
    from .producers import _n, _table
    learnt = {}
    for s in items:
        sp = split_year(s)
        if sp and tidy(sp[2]):
            learnt[_n(tidy(sp[2]))] = tidy(sp[2])
    known = dict(_table())
    known.update(learnt)

    def split(s: str):
        sp = split_year(s)
        if sp and tidy(sp[2]):
            return tidy(sp[0]), tidy(sp[2]), sp[1]
        toks = s.split()
        for i in range(1, len(toks)):
            k = _n(" ".join(toks[i:]))
            if k in known and (k in learnt or len(k) >= 6):
                return " ".join(toks[:i]), " ".join(toks[i:]), ""
        return s, None, ""
    return split


def b13_steinrosl(venue_id: str, raw: bytes) -> list[WineRow]:
    text = pdf_to_text(raw)
    items = []
    for line in text.splitlines():
        tp = tail_price(line)
        if tp and re.match(r"^\s*[A-Z]\s+\S", tp[0]):
            items.append(re.sub(r"\s{2,}.*$", "", tp[0].strip()[2:]))
    split = learn_suffix_split(items)
    hdr = re.compile(r"(?i)^(?:spumanti|vini \w+|vini da dessert|portogallo|vermouth|porto)$")

    def cells(rest, c):
        if not c or not re.match(r"^[A-Z]\s+\S", c[0]):
            return None
        main = c[0][2:].strip()
        extra = " ".join(c[1:])
        name, prod, vs = split(main)
        if re.search(r"(?i)\b(port|porto|tawny|vermouth|ruby|madeira|sherry)\b", main):
            return None
        return (name + (" " + extra if extra else "")), prod, vs or main
    rows = run_lines(venue_id, text, cells, start="Bollicine", header_rx=hdr)
    return keep_formats(rows, 700, 1000)


# n. 846 Hotel Armentarola: 'Name   [year] Producer   € 100' ---------------
def b13_armentarola(venue_id: str, raw: bytes) -> list[WineRow]:
    text = pdf_to_text(raw)
    text = re.split(r"(?m)^\s*Altre bevande\s*$", text)[0]      # then: magnums, large formats, waters
    hdr = re.compile(r"(?i)^(?:spumanti|champagne|vini \w+|vini da dessert|magnum|altri formati|mezze.*|acque.*|altre bevande)$")
    skip = re.compile(r"(?i)magnum|altri formati|mezz|acque|bevande|bibite")

    def cells(rest, c):
        if len(c) >= 2:
            last = c[-1]
            m = re.match(r"^(\d{4})\s*(.*)$", last)
            if m:
                return " ".join(c[:-1]), m.group(2), m.group(1)
            m = re.search(r"(\d{4})$", c[-2])
            if m and len(c) == 2 and re.search(r"\S\d{4}$", c[-2]):
                return c[-2][:m.start()], last, m.group(1)
            return " ".join(c[:-1]), last, " ".join(c[:-1])
        sp = split_year(rest)
        if sp:
            return sp[0], sp[2], sp[1]
        return None
    rows = run_lines(venue_id, text, cells, start="Bollicine", header_rx=hdr, skip_rx=skip)
    return keep_formats(rows, 700, 1000)


# n. 847 Bëgnodüs (Diana Dolomites): 'Wine   Producer   2023 [- 2024]   € 31,00'
def b13_diana(venue_id: str, raw: bytes) -> list[WineRow]:
    text = re.split(r"(?m)^.*Vini al calice", pdf_to_text(raw))[0]     # then: glasses, beer, soft drinks

    def cells(rest, c):
        if len(c) < 2:
            return None
        if re.fullmatch(r"\d{4}(?:\s*-\s*\d{4})?|s\.?a\.?|n\.?v\.?", c[-1], re.I):
            yr = c[-1]
            c = c[:-1]
        else:
            yr = ""
        if len(c) < 2:
            return None
        return " ".join(c[:-1]), c[-1], yr[:4] if re.fullmatch(r"\d{4}", yr[:4] or "") and "-" not in yr else ""
    hdr = re.compile(r"(?i)vini |wines|weine|bier|beer|birr|calic|glas|bibite|soft|water|acqua|spumant|champagne|sekt")
    return run_lines(venue_id, text, cells, start="Bianchi", header_rx=hdr)



def _titlecase(s: str) -> str:
    return s.title() if s.isupper() and len(s) > 3 else s


# n. 844 Burjè 1968: no prices, 'Wine [year]      Producer' ------------------
BURJE_HDR = re.compile(r"^\s*(?:VINI [A-ZÉ ]+|PROSECCO & SPUMANTI|CHAMPAGNE|ROSÉ WINES|SWEET WINES)\b")


def b13_burje(venue_id: str, raw: bytes) -> list[WineRow]:
    from .producers import guess
    text = pdf_to_text(raw)
    sec = Sections("Bollicine")
    rows = []
    for line in text.splitlines():
        if not line.strip():
            continue
        if BURJE_HDR.match(line):
            sec.feed(line.strip())
            continue
        c = split_cols(line)
        if len(c) == 2 and not c[0].isupper() and not re.search(r"\d+\s*$", c[1]):
            name, prod = c
        elif len(c) == 1 and sec.name == "Champagne" and not c[0].isupper() and len(c[0].split()) >= 2 \
                and not re.search(r"(?i)segue", c[0]):
            name, prod = c[0], guess(c[0])
        else:
            continue
        if re.search(r"(?i)\bmagnum\b|\bjeroboam\b|1,5|\bD-\s*Magnum", name):
            continue                       # Paolo: no magnums
        vs = name
        if re.search(r"\d{4}\s*(?:e|-|/)\s*\d{2,4}", name):
            vs = ""                        # several vintages on one line
        rows.append(mkrow(venue_id, sec.name, name, prod, None, line, vintage_src=vs))
    return keep_formats(rows, 700, 1000)


# n. 849 b.local: 'NAME YEAR Denomination' / 'grapes   Producer – Place, Region   41 EUR'
def b13_blocal(venue_id: str, raw: bytes) -> list[WineRow]:
    text = pdf_to_text(raw)
    sec = Sections("Bollicine")
    rows = []
    prev = ""
    for line in text.splitlines():
        s = line.strip()
        if not s or re.fullmatch(r"\d{1,3}", s):
            continue
        m = re.search(r"(\d{1,4})\s*EUR\s*$", s)
        if not m:
            if s.isupper() and len(line) - len(line.lstrip()) < 12 and "/" in s or re.match(r"^(?:SCHAUMWEIN|ROSÉ|WEISS|ROT|SÜSS|DESSERT|MAGNUM|PET NAT|ORANGE)", s):
                if re.search(r"MAGNUM|GROSS|HALB|0,375|IDROMELE|MET\b|MEAD", s):
                    sec.skip = True
                else:
                    sx = section_of(s)
                    if sx:
                        sec.name, sec.skip = sx, False
            else:
                prev = s
            continue
        c = split_cols(s[:m.start()])
        if sec.skip or len(c) < 2 or not prev:
            prev = ""
            continue
        prod = re.split(r"\s*[–-]\s*", c[-1])[0]
        name = prev
        toks = []
        for t in name.split():
            if t.upper() != t and not YEAR_RX.fullmatch(t):
                break
            toks.append(t)
        short = re.sub(r"\s+(?:DOCG?|IGT|DOP|AOC)$", "", " ".join(toks)) or name
        rows.append(mkrow(venue_id, sec.name, _titlecase(clean_name(short)),
                          prod, price_of(m.group(1)), name + " | " + s, vintage_src=name,
                          grapes=c[0] if len(c) > 2 else c[0]))
        prev = ""
    return keep_formats(rows, 700, 1000)



# n. 851 Berghotel Sesto: second half of the PDF, by colour --------------------
BERG_HDR = re.compile(r"^(?:WEI(?:ß|SS)WEINE|ROS[ÈE]WEINE|ROTWEINE|ORANGE WINE|PIWI (?:weiß|rot)|CUV[ÈE]E (?:weiß|rot)|MAGNUM|"
                      r"GRO(?:ß|SS)FORMATE|SCHAUMWEINE|DESSERTWEINE|KOMETEN|TOP of|RIESLING weltweit|ANDERE REGIONEN)")


def b13_berghotel(venue_id: str, raw: bytes) -> list[WineRow]:
    text = pdf_to_text(raw)
    i = text.find("ÜBERSICHTSKARTE")
    text = text[i:] if i > 0 else text
    text = text.replace("RIESLING weltweit", "RIESLING weltweit (WEIßWEINE)")

    def cells(rest, c):
        if len(c) < 2:
            return None
        m = re.match(r"^\s*\d{3,4}\s+(.+)$", c[0])
        if not m:
            return None
        name = re.sub(r"\(.*?\)|\bBIO\b(?:\s*\|\s*BIOLAND)?|\bDEMETER\b", " ", m.group(1))
        return name, c[-1], m.group(1)
    skip = re.compile(r"MAGNUM|GRO(?:ß|SS)FORMATE")
    rows = run_lines(venue_id, text, cells, start="Bianchi", header_rx=BERG_HDR, skip_rx=skip)
    return keep_formats(rows, 700, 1000)


# n. 857 Vinzenz: no prices, 'code  [year]  Wine  Producer  0,750 LT' ----------
def b13_vinzenz(venue_id: str, raw: bytes) -> list[WineRow]:
    text = pdf_to_text(raw)
    sec = Sections("Bollicine")
    rows = []
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        m = re.match(r"^(\d{3,4})\s+(?:(\d{4})\s+)?(.+?)\s{2,}(.+?)\s{2,}(\d[,.]\d{3})\s*LT\s*$", s)
        if not m:
            if re.match(r"(?i)^die\s+\w+", s) and len(s) < 70:
                if SKIP_SEC.search(s):
                    sec.skip = True
                else:
                    sec.feed(s)
            continue
        if sec.skip:
            continue
        ml = int(round(float(m.group(5).replace(",", ".")) * 1000))
        rows.append(mkrow(venue_id, sec.name, m.group(3), m.group(4), None, s, vintage_src=m.group(2) or "", fmt=ml))
    return keep_formats(rows, 700, 1600)    # Paolo: no half bottles (magnums kept)



# n. 859 Summit / Tenne Lodges Ratschings: 'Wine 2021 | grapes | dosage  0,75  58,00'
# then 'Producer, Place' on the next line -------------------------------------
def b13_ratschings(venue_id: str, raw: bytes) -> list[WineRow]:
    text = pdf_to_text(raw)
    sec = Sections("Bollicine")
    rows: list[WineRow] = []
    pend = None
    for line in text.splitlines():
        s = line.strip()
        if not s or re.fullmatch(r"\d{1,3}", s):
            continue
        m = re.search(r"\b0,75\s+(\d{1,4},\d{2})\s*$", s)
        if pend is not None:
            c = split_cols(s)
            if c and not m and not re.search(r"\d,\d{2}\s*$", c[0]):
                prod = re.sub(r"^(?:Champagne)\s+", "", c[0].split(",")[0])
                pend.producer = tidy(prod) or None
                if pend.producer:
                    pend.flags = [f for f in pend.flags if f != "producer_missing"]
            pend = None
        if m:
            if sec.skip:
                continue
            body = split_cols(s[:m.start()])[0]
            parts = [p.strip() for p in body.split("|")]
            if re.match(r"(?i)(?:kellerei|weingut|cantina|tenuta)\b", parts[0]) or "," in parts[0]:
                continue                   # a producer line carrying the 0,75 price of a glass offer
            pend = mkrow(venue_id, sec.name, parts[0], None, price_of(m.group(1)), s,
                         grapes=parts[1] if len(parts) > 1 else None, fmt=750)
            rows.append(pend)
            continue
        if re.search(r"(?i)(?:wein|bollicine|vino|grandi bottiglie|piccole bottiglie|alkoholfrei|analcolic)", s) and "·" in s \
                and len(s) < 70 and not re.search(r"DOC|IGT|AOC", s):
            if re.search(r"(?i)gro(?:ß|ss)flaschen|kleinflaschen|alkoholfrei|analcol", s):
                sec.skip = True
            else:
                sec.feed(s, allow_skip=False)
    return rows



def _dequote(s: str) -> str:
    s = re.sub(r"\b(?:DOCG|DOC|IGT|IGP|AOC|DOP|AC)\b", " ", s)
    return tidy(re.sub(r"[„“”\"«»]", "", s))


# n. 856 Hotel Sonnenberg: 'Wine DOC | 2024     39,00' + 'Producer | Place' ---
def b13_sonnenberg(venue_id: str, raw: bytes) -> list[WineRow]:
    text = pdf_to_text(raw)
    i = text.find("OFFENE WEINE")
    j = text.find("GRÜNER VELTLINER", i)
    if 0 < i < j:
        text = text[:i] + "\nWEISSWEINE\n" + text[j:]
    text = text.split("WELLBEING MOUNTAIN WATER")[0]
    sec = Sections("Bollicine")
    rows: list[WineRow] = []
    pend, prev_name = None, None
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        mp = re.search(r"(?:0,75\s*lt\.?\s+)?(\d{1,4},\d{2})\s*$", s)
        if mp and re.search(r"(?:1,5|3,0|0,375|0,5)\s*lt", s):
            mp = None if not re.search(r"0,75\s*lt", s) else mp
            if pend is None and mp is None:
                prev_name = re.sub(r"\s*(?:0,375|0,5|1,5|3,0)\s*lt\.?.*$", "", s)
                continue
        body = s[:mp.start()].strip() if mp else s
        if pend is not None and not mp:
            if body and not body.isupper():
                body = re.sub(r"\s*(?:0,75|0,375|0,5|1,5|3,0)\s*lt\.?.*$", "", body)
                pend.producer = tidy(body.split("|")[0]) or None
                pend.flags = [f for f in pend.flags if not (f == "producer_missing" and pend.producer)]
            pend = None
            prev_name = None
            continue
        if pend is not None and mp and body and not re.search(r"\|\s*(?:19|20)\d\d|DOC|IGT|AOC", body):
            # producer line that carries the price of another size
            pend.producer = tidy(re.sub(r"\s*(?:0,75|1,5|3,0)\s*lt\.?$", "", body).split("|")[0]) or None
            pend = None
            continue
        if mp:
            name = body or prev_name
            prod_here = None
            if body and prev_name and "|" in body and not re.search(r"\|\s*(?:19|20)\d\d|DOC|IGT|AOC", body):
                name, prod_here = prev_name, tidy(re.sub(r"\s*0,75\s*lt\.?$", "", body).split("|")[0])
            prev_name = None
            if not name or sec.skip:
                pend = None
                continue
            name = re.sub(r"\s*0,75\s*lt\.?$", "", name)
            parts = [p.strip() for p in name.split("|")]
            vint = next((p for p in parts[1:] if YEAR_RX.search(p)), "")
            wine = _dequote(re.sub(r"\bHAUSWEIN\b", "", parts[0]))
            pend = mkrow(venue_id, sec.name, wine, prod_here, price_of(mp.group(1)), s, vintage_src=vint, fmt=750)
            rows.append(pend)
            if prod_here:
                pend = None
            continue
        if s.isupper() and len(s) < 60:
            if re.search(r"BIER|BEER|WASSER|WATER|SFUS|OFFEN", s):
                sec.skip = True
            else:
                sx = section_of(s)
                if sx:
                    sec.name, sec.skip = sx, False
                elif re.match(r"SEKT", s):
                    sec.name, sec.skip = "Bollicine", False
            prev_name = None
            continue
        prev_name = s if ("|" in s or re.search(r"\bDOC|IGT|AOC\b", s)) else None
    return [r for r in rows if r.price_bottle and r.price_bottle >= 15]


# n. 864 Hotel Burggräflerhof: 'Wine 13% Vol.   Producer   € 35,00' -------------
def b13_burggraefler(venue_id: str, raw: bytes) -> list[WineRow]:
    text = pdf_to_text(raw)

    def cells(rest, c):
        if len(c) < 2 or any(re.search(r"(?i)\bbic\.|\blt\.|¼|½", x) for x in c):
            return None
        name = re.sub(r"(?i)\d{1,2}(?:[.,]\d)?\s*%\s*vol\.?|%\s*vol\.?", " ", c[0])
        prod = c[1]
        return _dequote(name), prod, c[0]
    hdr = re.compile(r"^(?:VINI|SPUMANTI|CHAMPAGNE|DISTILLAT|GRAPP|BIRR|VINO DESSERT|DESSERT)")
    return run_lines(venue_id, text, cells, start="Bianchi", header_rx=hdr)



CAT2SEC = {"r": "Rossi", "w": "Bianchi", "s": "Bollicine", "p": "Rosati", "d": "Dolci", "o": "Orange"}
REGIONS = re.compile(r"(?i)^(?:alto adige|südtirol|trentino|veneto|friuli|piemont[e]?|toscana|umbri[ae]n?|liguri[ae]?|sicilia|"
                     r"sardegna|lombardia|marche|lazio|campania|puglia|abruzzo|calabria|basilicata|molise|emilia|"
                     r"germania|deutschland|francia|frankreich|austria|österreich|spagna|spanien|usa|australia|australien|"
                     r"italia|italien|borgogna|bordeaux|rodano|loire|jura|savoie|alsace|alsazia|champagne|mosella|"
                     r"rheingau|palatinato|pomerol|saint|pauillac|napa|cile|chile|argentina|sud ?africa|nuova zelanda|"
                     r"portogallo|slovenia|svizzera|schweiz|i vini|natural|rarus|esigenti|al bicchiere|a bicchiere)")


GRAPE_W = re.compile(r"(?i)wei(?:ß|ss)burgunder|grauburgunder|rul[äa]nder|sauvignon(?! sauv)|chardonnay|gew[üu]rztraminer|kerner|"
                     r"sylvaner|silvaner|veltliner|m[üu]ller|riesling|muskateller|terlaner|solaris|bronner|souvignier|"
                     r"pinot (?:bianco|grigio|blanc|gris)|blatterle|fraueler|manzoni")
GRAPE_R = re.compile(r"(?i)blauburgunder|vernatsch|lagrein|merlot|cabernet|zweigelt|magdalener|kalterer|schiava|"
                     r"pinot (?:nero|noir)|teroldego|marzemino|syrah|nebbiolo|sangiovese")


def fix_colour(rows: list[WineRow]) -> list[WineRow]:
    """A white grape in a red section (or the reverse) because the PDF lost a header."""
    for r in rows:
        if r.section == "Rossi" and GRAPE_W.search(r.wine) and not GRAPE_R.search(r.wine):
            r.section = "Bianchi"
        elif r.section == "Bianchi" and GRAPE_R.search(r.wine) and not GRAPE_W.search(r.wine) \
                and not re.search(r"(?i)ros[éèe]|kretzer|blanc de|bianco", r.wine):
            r.section = "Rossi"
    return rows


def smart_section(h: str) -> str | None:
    from .winecat import wine_cat
    x = section_of(h)
    if x:
        return x
    if GRAPE_R.search(h):
        return "Rossi"
    if GRAPE_W.search(h):
        return "Bianchi"
    return CAT2SEC.get(wine_cat("", h.lower()))


# n. 865 Quellenhof See Lodge: 'NAME   PRODUCER   [year]   € 85,00', producer
# block headers above some groups ('TENUTA SAN GUIDO') -------------------------
def b13_quellenhof(venue_id: str, raw: bytes) -> list[WineRow]:
    text = pdf_to_text(raw)
    sec = Sections("Bollicine")
    block = None
    rows = []
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        tp = tail_price(s)
        if tp is None or not tp[0].strip():
            if s.isupper() and len(s) < 55 and not re.search(r"BICCHIERE|QUARTO", s) or re.fullmatch(r"AL? BICCHIERE", s):
                if re.search(r"(?i)grapp|distill|birr|acqua|analcol|succo|^al? bicchiere$", s):
                    sec.skip = True
                    continue
                sx = smart_section(s.rstrip(":"))
                if sx:
                    sec.name, sec.skip = sx, False
                    block = None
                elif not REGIONS.match(s) and not re.fullmatch(r"[\d .]+", s):
                    block = s.rstrip(":")
            continue
        rest, price, _ = tp
        if sec.skip or not price or price < 15 or re.search(r"BICCHIERE|QUARTO", s):
            continue
        c = split_cols(rest)
        if not c:
            continue
        name, prod, vs = c[0], None, ""
        for x in c[1:]:
            if YEAR_RX.search(x) and len(x) <= 22:
                vs = x
                name += " " + YEAR_RX.sub("", x)          # 'MAGNUM' etc. stay with the name for the size
            elif prod is None:
                prod = x
        if prod and re.fullmatch(r"(?i)imperial(?: magnum)?|„?ice“? demi sec(?: magnum)?|mciii", prod):
            name, prod = name + " " + prod, c[0]
        if prod is None:
            prod = block
        if prod:
            prod = re.sub(r"(?i)\s+(?:mag\.|magnum|dopp\. magnum)$", "", prod)
        r = mkrow(venue_id, sec.name, _titlecase(name), _titlecase(prod) if prod else None, price, s,
                  vintage_src=vs or s)
        rows.append(r)
    return keep_formats(rows, 700, 1000)



def next_line_producer(venue_id: str, text: str, price_rx: re.Pattern, start: str = "Bollicine",
                       header_fn=None, name_fn=None, prod_fn=None, require_bar: bool = False) -> list[WineRow]:
    """Wine and price on one line, 'Producer | Region' on the next one."""
    sec = Sections(start)
    rows: list[WineRow] = []
    pend, wait = None, 0
    for line in text.splitlines():
        s = line.strip()
        if not s or re.fullmatch(r"(?:Seite|Pagina)?\s*\d{1,3}", s):
            continue
        m = price_rx.search(s)
        if pend is not None and not m and require_bar and not re.search(r"[|│]", s) and wait < 2:
            wait += 1                      # a grapes / notes line between the wine and its producer
            continue
        if pend is not None and not m:
            prod = (prod_fn or (lambda x: re.split(r"\s*[|│]\s*", x)[0]))(s)
            pend.producer = tidy(prod) or None
            if pend.producer:
                pend.flags = [f for f in pend.flags if f != "producer_missing"]
            pend = None
            continue
        if pend is not None and m and require_bar and re.search(r"[|│]", s[:m.start()]):
            # 'Producer | Region   R  2008  129,00 €': producer of the wine above + another vintage of it
            body = s[:m.start()]
            pend.producer = tidy(re.split(r"\s*[|│]\s*", body)[0]) or None
            pend.flags = [f for f in pend.flags if f != "producer_missing"]
            ys = YEAR_RX.findall(body)
            rows.append(mkrow(venue_id, sec.name, pend.wine, pend.producer, price_of(m.group(1)), s,
                              vintage_src=ys[-1] if ys else ""))
            pend = None
            continue
        pend = None
        if m:
            if sec.skip:
                continue
            got = (name_fn or (lambda b: (b, b)))(s[:m.start()].strip())
            if not got:
                continue
            name, vs = got
            pend, wait = mkrow(venue_id, sec.name, name, None, price_of(m.group(1)), s, vintage_src=vs), 0
            rows.append(pend)
            continue
        if header_fn:
            header_fn(s, sec)
    return rows


# n. 867 Hotel Sonnbichl: 'Wine   2022   34,00 €' + 'Producer | Südtirol' --------
def b13_sonnbichl(venue_id: str, raw: bytes) -> list[WineRow]:
    text = pdf_to_text(raw)
    i = text.find("CORAVIN")
    j = text.find("Prosecco - Sekt - Franciacorta - Champagne", i)
    if 0 < i < j:
        text = text[j:]

    def hdr(s, sec):
        if len(s) < 60 and not "|" in s and not "│" in s:
            if re.search(r"(?i)alkoholfrei|distill|grappa|bier", s):
                sec.skip = True
            elif re.fullmatch(r"(?i)(?:prosecco.*champagne|weissweine|roséwein|rotweine|süßweine|dessertweine|orange.*)", s):
                sec.feed(s, allow_skip=False)

    def name(b):
        c = split_cols(b)
        if not c or len(c) > 4:
            return None
        yrs = [x for x in c[1:] if YEAR_RX.fullmatch(x)]
        nm = " ".join(x for x in c if not YEAR_RX.fullmatch(x) and x not in ("R", "B", "BIO"))
        return nm, yrs[0] if yrs else ""
    rows = next_line_producer(venue_id, text, re.compile(r"(?<![\d,])(\d{1,4},\d{2})\s*€\s*$"), header_fn=hdr,
                              name_fn=name, require_bar=True)
    return fix_colour(keep_formats(rows, 700, 1000))


# n. 869 Schenna Resort: own wines 'Wine  2025  Flasche – Bottiglia  33,00 €' with
# glass / take-away lines below; then 'Wine  2023/25  Producer  34,00 €' ----------
def b13_schenna(venue_id: str, raw: bytes) -> list[WineRow]:
    text = pdf_to_text(raw)

    def cells(rest, c):
        if any(re.fullmatch(r"(?i)1/[248]|0,375|0,5|take away|auf anfrage", x) for x in c):
            return None
        if any(re.search(r"(?i)flasche", x) for x in c):
            ys = [x for x in c if re.match(r"\d{4}", x)]
            return c[0], "Weingut Pföstl", ys[0][:4] if ys else ""
        if re.search(r"(?:^|\s)0,(?:375|5|50)(?:\s|$)", rest):
            return None                                   # half bottles / 0,5 l
        m = re.search(r"(?<!\d)(\d{4})((?:/\d{2,4})*)(?!\d)", rest)
        if not m:
            return (c[-2], c[-1], "") if len(c) >= 2 else None
        name, prod = rest[:m.start()], rest[m.end():]
        if not tidy(name) or not tidy(prod):
            return None
        name = split_cols(name)[-1] if len(split_cols(name)) > 1 else name   # drop a region in front
        return name, re.split(r"\s+–\s+", tidy(prod))[0], m.group(1) if not m.group(2) else ""
    skip = re.compile(r"(?i)magnum|\b\d+(?:[,.]\d)?\s*l\b|methusalem|balthazar|jeroboam|salmanazar|nebukadnezar|"
                      r"doppelmagnum|halbe|0,375|" + SKIP_SEC.pattern)
    hdr = re.compile(r"(?i)^(?:[A-ZÄÖÜ ]+ – [A-Z ]+|weißweine|weissweine|rotweine|roséweine|schaumweine|süßweine|dessertweine|"
                     r"magnum.*|\d+(?:[,.]\d)?\s*l|methusalem.*|balthazar.*|jeroboam.*|.*halbe flaschen.*|.*0,375.*)$")
    rows = run_lines(venue_id, text, cells, start="Bianchi", header_rx=hdr, skip_rx=skip)
    return keep_formats(rows, 700, 1000)



# n. 871 Hidalgo: '[x] [0,375 lt.] Wine "Name", Producer, Place   2019   54,00' -----
HIDALGO_HDR = re.compile(r"^(?:Vini \w+.*|VINI \w+.*|Champagnes|Grandes Cuvées|Vini Spumanti.*)$")


def b13_hidalgo(venue_id: str, raw: bytes) -> list[WineRow]:
    text = pdf_to_text(raw)
    parts = text.split("Selezione di vini pregiati")
    text = parts[-1] if len(parts) >= 3 else text          # glasses and open wines come first
    sec = Sections("Bollicine")
    grape = ""
    rows = []
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        tp = tail_price(s)
        if tp is None or not tp[0].strip():
            h = s.rstrip("€ ").strip()
            if HIDALGO_HDR.match(h):
                sec.feed(h)
                grape = ""
            elif len(h) < 70 and not re.search(r"[\"„“,]", h) and not REGIONS.match(h):
                grape = re.split(r"\s+[–-]\s+|\s*[+]\s*", h)[0]
            continue
        rest, price, _ = tp
        if sec.skip or price < 15:
            continue
        body = re.sub(r"^\s*(?:x\s+)?", "", rest)
        body = re.sub(r"^\d{2,4}\s+", "", body)
        fmt = fmt_of(body)
        body = re.sub(r"\d,\d{1,3}\s*lt\.?", " ", body)
        ys = YEAR_RX.findall(body)
        body = tidy(YEAR_RX.sub(" ", body))
        if "," not in body:
            continue
        name, prod = body.split(",", 1)
        prod = prod.split(",")[0]
        name = tidy(re.sub(r"(?i)\bbiolog\.|\bbiodyn(?:amisch|\.)?|\brarität\b", " ", name))
        if grape and not section_of(grape) and not re.search(r"[-+–.]", grape) \
                and grape.split()[0].lower() not in name.lower() and re.match(r"^(?:[\"„“]|Riserva\b)", name):
            name = grape + " " + name
        rows.append(mkrow(venue_id, sec.name, _dequote(name), prod, price, s, vintage_src=ys[-1] if ys else "",
                          fmt=fmt))
    return keep_formats(rows, 700, 1000)



# n. 872 Hotel Marlena: 'Wine „NAME“, RIS. Producer   2022/2023   € 22,00   € 37,00'
# (Vinothek = shop / take-away price, Weinkarte = restaurant price) ----------------
def _name_producer_comma(body: str):
    b = re.sub(r"\([^)]*\)", " ", body)
    b = re.sub(r"\bBIO\b", " ", b)
    segs = [tidy(x) for x in b.split(",") if tidy(x)]
    if len(segs) >= 2:
        prod = re.sub(r"^(?:RIS\.?|Ris\.?)\s*", "", segs[-1])
        name = " ".join(segs[:-1])
        if not prod or prod.isupper() and len(prod.split()) <= 2 and re.match(r"„|\"", segs[-1]):
            return name, None
        m = re.match(r"^(.*?(?:RIS\.?|Ris\.?|[“”\"]))\s+(.+)$", prod)
        if m and not re.search(r"[“”\"]", m.group(2)):
            name, prod = name + " " + m.group(1), m.group(2)
        return name, prod
    m = re.match(r"^(.*[“”\"](?:\s*(?:RIS\.?|Ris\.?))?)\s+(.+)$", b)
    if m:
        return m.group(1), m.group(2)
    return b, None


def b13_marlena(venue_id: str, raw: bytes) -> list[WineRow]:
    text = pdf_to_text(raw)
    i, j = text.find("OFFENE WEINE"), text.find("SÜDTIROLER WEISSWEINE")
    if 0 < i < j:
        text = text[:i] + text[j:]
    sec = Sections("Bianchi")
    rows: list[WineRow] = []
    prev, need_prod = "", None
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        m = re.search(r"(\d{4}(?:/\d{4})?)?\s*€\s*(\d{1,4},\d{2})\s+€\s*(\d{1,4},\d{2})\s*$", s)
        if not m:
            if need_prod is not None and not s.isupper():
                need_prod.producer = tidy(s) or None
                need_prod.flags = [f for f in need_prod.flags if f != "producer_missing"]
                need_prod = None
                continue
            need_prod = None
            if re.search(r"(?i)weine|vini|champagner|schaumw|spumant|dessert|sekt", s) and (s.isupper() or "–" in s) \
                    and len(s) < 130:
                if re.search(r"(?i)distill|grapp|offene|calici|kleinen|piccole|0,375", s):
                    sec.skip = True
                else:
                    sec.feed(s, allow_skip=False)
                prev = ""
            else:
                prev = s
            continue
        body = s[:m.start()].strip()
        wrapped = not body
        if wrapped:
            body = prev
        prev = ""
        if sec.skip or not body:
            continue
        name, prod = _name_producer_comma(body)
        if sec.name == "Champagne" and prod and prod.isupper() and "," in body:
            first, rest_ = body.split(",", 1)
            name, prod = rest_, first
        if prod and re.fullmatch(r"(?i)(?:extra\s+)?(?:brut|dry|sec|demi.?sec)(?:\s+(?:nature|rosé|ros[eè]))?|pas dos[ée]|dosage z[ée]ro|"
                                 r"dosaggio zero|blanc de blancs|ros[ée]", prod):
            name, prod = name + " " + prod, None
        name = re.sub(r"\b(?:RIS|Ris)\.?(?=\s|$)", " ", name)
        name = " ".join(w.title() if w.isupper() and len(w) > 2 else w for w in _dequote(name).split())
        prod = " ".join(w.title() if w.isupper() and len(w) > 2 else w for w in (prod or "").split()) or None
        r = mkrow(venue_id, sec.name, name, prod,
                  price_of(m.group(3)), s, vintage_src=m.group(1) if m.group(1) and "/" not in m.group(1) else "")
        shop = price_of(m.group(2))
        if shop and shop != r.price_bottle:
            r.flags.append(f"takeaway:{shop}")
        rows.append(r)
        need_prod = r if wrapped and not prod else None
    return keep_formats(rows, 700, 1000)



# n. 873 La Fucina (Schwarzschmied): 'Wine (grapes) | Producer    2023 | 49' ----------
def b13_schwarzschmied(venue_id: str, raw: bytes) -> list[WineRow]:
    text = pdf_to_text(raw)
    sec = Sections("Bollicine")
    rows = []
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        m = re.match(r"^(.+?)\s*\|\s*(.+?)\s+((?:19|20)\d\d)?\s*\|\s*(\d{1,4})\s*$", s)
        if not m:
            s = s.split("|")[0].strip()
            if s.isupper() and len(s) < 40:
                if re.search(r"WATER|GLASS|NON ALCOHOLIC|ALCOHOL.?FREE|BEER|SPIRIT", s):
                    sec.skip = True
                elif re.fullmatch(r"(?:GERMANY|SPAIN|AUSTRALIA|CHILE|SOUTH AFRICA|UNITED STATES|INTERNATIONAL WINES)", s):
                    pass
                else:
                    sec.feed(s, allow_skip=False)
            elif s == "Nature":
                sec.name, sec.skip = "Bianchi", False        # natural / PIWI wines, mostly white
            continue
        if sec.skip:
            continue
        name = re.sub(r"\([^)]*\)", " ", m.group(1))
        rows.append(mkrow(venue_id, sec.name, name, m.group(2).split("|")[0].split(",")[0], price_of(m.group(4)), s,
                          vintage_src=m.group(3) or ""))
    return keep_formats(rows, 700, 1000)


# n. 874 Hanswirt: 'Wine „Name“ 2023' / 'PRODUCER' / '43 EURO' ---------------------
def b13_hanswirt(venue_id: str, raw: bytes) -> list[WineRow]:
    text = pdf_to_text(raw)
    sec = Sections("Bollicine")
    rows = []
    prev: list[str] = []
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        m = re.search(r"(?:(\d[,.]\d{1,3})\s*LT\s+)?(\d{1,4}(?:,\d{1,2})?)\s*EURO\s*$", s)
        if m:
            if "GLAS" in s.upper() or sec.skip or len(prev) < 2:
                prev = []
                continue
            name, prod = prev[-2], prev[-1]
            prev = []
            if not prod.isupper() or (m.group(1) and m.group(1) != "0,75"):
                continue                           # half bottles (0,375 LT) / not a wine block
            if re.search(r"(?i)magnum|\b1,5\b|0,375", name):
                continue
            rows.append(mkrow(venue_id, smart_section(name) or sec.name, _dequote(name), _titlecase(prod), price_of(m.group(2)),
                              name + " | " + prod + " | " + s))
            continue
        if "–" in s and s.isupper() and len(s) < 60:
            if re.search(r"BIER|BIRR|ALKOHOLFREI|ANALCOL|WASSER|ACQUA|GRAPP|DESTILL|DISTILL", s):
                sec.skip = True
            else:
                x = section_of(s)
                if x:
                    sec.name, sec.skip = x, False
            prev = []
            continue
        if re.search(r"(?i)in offenausschank|a bicchiere", s):
            sec.skip = True
        prev.append(s)
        prev = prev[-2:]
    return keep_formats(rows, 700, 1000)



# n. 875 Hotel Sonnenhof: grape header, then 'Cru   2023   Producer, Place   30' ------
def b13_sonnenhof(venue_id: str, raw: bytes) -> list[WineRow]:
    text = pdf_to_text(raw)
    sec = Sections("Bollicine")
    grape = ""
    rows = []
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        c = split_cols(s)
        m = re.fullmatch(r"\d{2,4}", c[-1]) if len(c) >= 2 else None
        if not m:
            if len(s) < 50 and len(c) == 1:
                if re.fullmatch(r"(?i)sekt.*|wei(?:ß|ss)wein|ros[ée]wein|rotwein|dessertwein", s):
                    sec.feed(s, allow_skip=False)
                    grape = ""
                elif re.fullmatch(r"(?i)alkoholfrei|bier|spirituosen|destillate", s):
                    sec.skip = True
                elif not REGIONS.match(s) and not re.match(r"(?i)südtirol|lombardei|toskana|sizilien|piemont|"
                                                            r"frankreich|österreich|deutschland|veneto|trentino", s):
                    grape = re.sub(r"^(?:Lieblich:\s*)", "", s)
            continue
        if sec.skip:
            continue
        cells = c[:-1]
        yr = next((x for x in cells if re.fullmatch(r"\d{4}", x)), "")
        cells = [x for x in cells if x != yr and not re.fullmatch(r"0,\d+\s*l", x)]
        if len(cells) < 2:
            continue
        name, prod = cells[0], cells[-1].split(",")[0]
        if re.search(r"(?i)cidre|cider|apfel", name):
            continue
        if grape and not re.search(r"[-–,]", grape) and grape.split()[0].lower()[:5] not in name.lower():
            name = grape + " " + name
        rows.append(mkrow(venue_id, sec.name, name, prod, price_of(c[-1]), s, vintage_src=yr))
    return keep_formats(rows, 700, 1000)



# n. 878 Goldene Rose Karthaus: 'Wine 2024   [BIO]   40' + 'Producer | Place' ----------
def b13_goldenerose(venue_id: str, raw: bytes) -> list[WineRow]:
    text = pdf_to_text(raw)
    i = text.find("Vini spumanti")                 # the glasses ('Vini selezionati al calice') come first
    text = text[i:] if i > 0 else text

    def hdr(s, sec):
        if re.fullmatch(r"(?i)vini (?:spumanti|bianchi|rossi|rosati|dolci|da dessert)|champagne|"
                        r"(?:vini )?dolci.*|vini da meditazione|rosé", s):
            sec.feed(s, allow_skip=False)
        elif re.match(r"(?i)distillat|grappa|birr|analcol", s):
            sec.skip = True

    def name(b):
        c = split_cols(b)
        if not c:
            return None
        n = c[0]
        if re.search(r"(?i)magnum|\b1,5\s*l|0,375|0,5\s*l", n):
            return None
        return re.sub(r"\s*\|\s*$", "", n), n
    rows = next_line_producer(venue_id, text, re.compile(r"(?<![\d,.])(\d{2,4})\s*$"), header_fn=hdr, name_fn=name,
                              require_bar=True)
    return fix_colour(keep_formats(rows, 700, 1000))



# ---- HTML shops ----------------------------------------------------------------------
def b13_paged_fetch(list_url: str, param: str, item_rx: str, key_rx: str, extra: dict | None = None,
                    max_pages: int = 30) -> bytes:
    """Page through each ' | '-separated category (param=1,2,...) until a page brings no new item."""
    s = requests.Session()
    out, seen, first = [], set(), True
    for cat in _split_urls(list_url):
        for page in range(1, max_pages + 1):
            if not first:
                time.sleep(PAUSE)
            first = False
            r = _get(_with_param(cat, **{param: page}, **(extra or {})), s)
            r.raise_for_status()
            html = r.text
            items = re.split(item_rx, html)[1:]
            new = []
            for it in items:
                k = re.search(key_rx, it)
                k = k.group(1) if k else it[:200]
                if k not in seen:
                    seen.add(k)
                    new.append(it)
            if not new:
                break
            out.append(f'<section data-cat="{cat}">' + "".join(f"<div class=b13item>{it}</div>" for it in new)
                       + "</section>")
    return ("<html><body>" + "".join(out) + "</body></html>").encode()


def b13_rabanser_fetch(list_url: str) -> bytes:
    return b13_paged_fetch(list_url, "pg", r'<div class="product row">', r'/(\d+)" title=')


def b13_rabanser(venue_id: str, raw: bytes) -> list[WineRow]:
    """Rabanser & Co.: 'Name <span manufacturer>Producer</span>', price, tags (type, year, region, grapes)."""
    rows = []
    for it in _soup(raw).select("div.b13item"):
        a = it.select_one("a.productdetail")
        if not a:
            continue
        m = a.select_one(".manufacturer")
        prod = clean_space(m.get_text()) if m else None
        if m:
            m.extract()
        name = clean_space(a.get_text())
        pe = it.select_one(".price")
        price = price_of(pe.get_text()) if pe else None
        teaser = it.select_one(".teaser")
        tt = clean_space(teaser.get_text(" ")) if teaser else ""
        tags = [clean_space(x.get_text()) for x in it.select(".label")]
        yr = next((t for t in tags if re.fullmatch(r"(?:19|20)\d\d", t)), "")
        if _is_not_wine(name, tt):
            continue
        sec = _section_from_words(" ".join(t for t in tags if t.lower().startswith(("vino", "spumante",
                                                                                      "champagne", "frizzante"))),
                                  name)
        r = _row(venue_id, sec, name, prod, f"{name} | {prod} | {tt} | {price}", price=price,
                 vintage_src=yr or name, fmt_src=tt.split("%")[0] + " " + name)
        if it.select_one(".prodotto_disponibile_dal"):
            r.flags.append("out_of_stock")
        rows.append(r)
    return keep_formats(rows, 700, 1000)


def b13_shopware5_fetch(list_url: str) -> bytes:
    """Shopware 5 listing: 96 products a page (?n=96&p=N)."""
    return b13_paged_fetch(list_url, "p", r'<div class="product--box box', r'data-ordernumber="([^"]+)"',
                           extra={"n": 96})


def b13_shopware5(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    for blk in _soup(raw).select("section[data-cat]"):
        cat = blk.get("data-cat") or ""
        for it in blk.select("div.b13item"):
            t = it.select_one("a.product--title")
            if not t:
                continue
            name = clean_space(t.get("title") or t.get_text())
            m = it.select_one("a.product--manufacturer.desktop-only") or it.select_one("a.product--manufacturer")
            prod = clean_space(m.get_text()) if m else None
            if prod:
                prod = re.sub(r"^(?:Tenuta|Cantina|Weingut|Kellerei)\s+(?=\S+\s*$)", "", prod) or prod
            pe = it.select_one(".price--default")
            price = price_of(pe.get_text()) if pe else None
            u = it.select_one(".price--unit")
            unit = clean_space(u.get_text(" ")) if u else ""
            img = it.select_one("img[alt]")
            alt = img.get("alt") if img else ""
            if _is_not_wine(name, cat):
                continue
            sec = _section_from_words(cat.rstrip("/").split("/")[-1].replace("-", " "), name)
            rows.append(_row(venue_id, sec, name, prod, f"{name} | {prod} | {unit} | {price}", price=price,
                             fmt_src=unit.split("(")[0] or alt))
    return keep_formats(rows, 700, 1000)


def b13_bernardi(venue_id: str, raw: bytes) -> list[WineRow]:
    """Karl Bernardi (PrestaShop, titles cut with '...'): title, price, description fields."""
    rows = []
    for blk in _soup(raw).select("section[data-cat]"):
        cat = blk.get("data-cat") or ""
        for a in blk.select("article.product-miniature"):
            t = a.select_one(".product-title")
            if not t:
                continue
            title = re.sub(r"\.{2,}$|…$", "", clean_space(t.get_text())).strip()
            d = a.select_one(".product-desc")
            desc = clean_space(re.sub(r"<br\s*/?>", " | ", d.get_text())) if d else ""
            fmt = re.search(r"Format:\s*([\d,.]+\s*l)", desc)
            typ = re.search(r"Typologie:\s*([^|]+)", desc)
            pe = a.select_one(".price")
            price = price_of(pe.get_text()) if pe else None
            if _is_not_wine(title, cat):
                continue
            sec = _section_from_words((typ.group(1) if typ else "") + " " + cat, title)
            sec = {"Vini": smart_section(title) or "Vini"}.get(sec, sec)
            rows.append(_row(venue_id, sec, title, None, f"{title} | {desc[:200]} | {price}", price=price,
                             fmt_src=(fmt.group(1) if fmt else title)))
    return keep_formats(rows, 700, 1000)



# n. 836 Castel Toblino: 'Wine   Producer' (no prices); French and Champagne columns reversed --
def b13_toblino(venue_id: str, raw: bytes) -> list[WineRow]:
    from .producers import _n, _table
    known = _table()
    text = pdf_to_text(raw)
    sec = Sections("Bollicine")
    small = pending_small = False
    rev = False
    rows = []
    for line in text.splitlines():
        st = line.strip()
        if not st:
            continue
        c = split_cols(st)
        if len(c) == 1:
            if re.search(r"(?i)piccole bottiglie", st):
                pending_small = True
                continue
            if re.search(r"(?i)spumant|champagne|vini (?:bianc|ross|rosat)|meditazione|sweet", st):
                sec.feed(st, allow_skip=False)
                small, pending_small = pending_small, False
                rev = bool(re.search(r"(?i)champagne|francesi", st)) or (rev and re.search(r"(?i)/", st)
                                                                          and not re.search(r"(?i)alto|trent", st))
            elif re.search(r"(?i)alto adige|trentino|lombardia|veneto|friuli|toscana|piemonte|sicilia|umbria", st):
                rev = False
            continue
        if small or len(c) != 2 or len(st) > 90:
            continue
        a, b = c
        if rev or (_n(a) in known and _n(b) not in known):
            a, b = b, a
        rows.append(mkrow(venue_id, sec.name, a, b, None, st, vintage_src=a))
    return rows



# n. 837 Casa del Vino della Vallagarina: members' bottles, <h3>Wine</h3> ... <a linkprod>Producer</a>
def b13_casadelvino(venue_id: str, raw: bytes) -> list[WineRow]:
    from .shops import _pages
    rows = []
    for url, html in _pages(raw):
        sec = {"spumanti": "Bollicine", "bianchi": "Bianchi", "rossi": "Rossi"}.get(
            next((k for k in ("spumanti", "bianchi", "rossi") if k in url), ""), "")
        for b in _soup(html).select("div.bottiglie"):
            h, a = b.select_one("h3"), b.select_one("a.linkprod")
            if not h:
                continue
            name = clean_space(h.get_text(" "))
            if name.isupper():
                name = _titlecase(name)
            if _is_not_wine(name) or re.search(r"(?i)grappa|distillat|acquavite|liquore", name):
                continue
            sect = sec or smart_section(name) or "Vini"
            if re.search(r"(?i)ros[ée]|rosato|kretzer", name) and sect != "Bollicine":
                sect = "Rosati"
            if re.search(r"(?i)passito|vino santo|vendemmia tardiva", name):
                sect = "Dolci"
            prod = clean_space(a.get_text()) if a else None
            rows.append(mkrow(venue_id, sect, name, prod, None, f"{name} | {prod}", fmt=750))
    return rows



# n. 876 Karner Wein Plus: catalogue 'code  Wine  [year] Producer  0.75 l  12,10 €' -----------
B13_KARNER_ROW = re.compile(r"^\s*\d{2,6}\s+(.+?)\s{2,}(?:((?:19|20)\d\d)\s+)?(\S.*?)\s{2,}(\d+(?:\.\d+)?)\s*l\s+"
                            r"([\d.,]+)\s*€\s*$")


def b13_karner(venue_id: str, raw: bytes) -> list[WineRow]:
    text = pdf_to_text(raw)
    top, colour, rows = "", "", []
    for line in text.splitlines():
        st = line.strip()
        if re.fullmatch(r"VINI|VINI DA DESSERT|SPUMANTI|DISTILLATI RAFFINATI|ANALCOLICI|SPUMANTI ANALCOLICI|SIDRO|"
                        r"OLI E ACETI|BICCHIERI E ACCESSORI", st) and len(line) - len(line.lstrip()) > 15:
            top = st
            continue
        if re.fullmatch(r"Bianco|Rosso|Rosé|Rosato|Orange", st):
            colour = st
            continue
        if top not in ("VINI", "VINI DA DESSERT", "SPUMANTI"):
            continue
        m = B13_KARNER_ROW.match(line)
        if not m:
            continue
        name, yr, prod, litres, price = m.groups()
        if "." in prod and re.search(r"\.{5,}", line):
            continue
        sec = ("Dolci" if top == "VINI DA DESSERT" else "Bollicine" if top == "SPUMANTI" else
               {"Bianco": "Bianchi", "Rosso": "Rossi", "Rosé": "Rosati", "Rosato": "Rosati",
                "Orange": "Orange"}.get(colour, "Vini"))
        r = mkrow(venue_id, sec, name, prod, price_of(price), st, vintage_src=yr or "",
                  fmt=int(round(float(litres) * 1000)))
        rows.append(r)
    return keep_formats(rows, 700, 1000)



def b13_bbox_lines(raw: bytes, gap: float = 2.6) -> list[str]:
    """Rebuild lines from pdftotext -bbox word boxes, joining letter-spaced capitals
    ('B R U T  R I S E R VA' -> 'BRUT RISERVA'): glyphs closer than `gap` points belong together."""
    import html as htmllib
    import subprocess
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(raw)
        f.flush()
        out = subprocess.run(["pdftotext", "-bbox", f.name, "-"], capture_output=True, check=False)
    h = out.stdout.decode("utf-8", errors="replace")
    lines = []
    for page in h.split("<page ")[1:]:
        cur, y0, x_end = "", None, 0.0
        for x0, y, x1, w in re.findall(r'<word xMin="([\d.]+)" yMin="([\d.]+)" xMax="([\d.]+)" yMax="[\d.]+">([^<]*)'
                                       r'</word>', page):
            x0, y, x1, w = float(x0), float(y), float(x1), htmllib.unescape(w)
            if y0 is None or abs(y - y0) > 3:
                if cur:
                    lines.append(cur)
                cur, y0 = w, y
            else:
                cur += ("" if x0 - x_end < gap else " ") + w
            x_end = x1
        if cur:
            lines.append(cur)
    return lines


# n. 870 Hotel Lagrein: 'WINE, PRODUCER [flags]' / grapes / '€ 50,00 I Magnum € 91,00' ----------
def b13_lagrein(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = b13_bbox_lines(raw)
    sec = Sections("Bollicine")
    rows, head = [], None
    for st in lines:
        st = st.strip()
        if re.match(r"(?:Schaumweine|Wei(?:ß|ss)weine?|Ros[ée]weine?|Rotweine?|S(?:üß|üss)weine?|Dessertweine?)\b", st):
            sec.feed(re.sub(r"\s.*", "", st), allow_skip=False)
            head = None
            continue
        if re.match(r"(?i)offene weine|weine im glas|glasweine|spirituosen|destillate|grappa", st):
            sec.skip = True
            continue
        m = re.match(r"€\s*([\d.,]+)", st)
        if m and head:
            if not sec.skip:
                name, _, prod = head.rpartition(",")
                if not name:
                    name, prod = prod, ""
                name = _titlecase(name.strip())
                rows.append(mkrow(venue_id, sec.name, name, _titlecase(prod.strip()) or None,
                                  price_of(m.group(1)), head + " | " + st, fmt=750))
            head = None
            continue
        if st.isupper() and len(st) < 90 and re.search(r"[A-ZÄÖÜ]{3}", st):
            st = re.sub(r"(?:\s+[OSB])+$", "", st)
            if not re.fullmatch(r"[OSB ]+", st):
                head = st
    return rows



# n. 850 Saalerwirt: 'Wine   Producer' / [cru] / 'DOC 20' / notes ... '€ 35,00' -------------------
def b13_saalerwirt(venue_id: str, raw: bytes) -> list[WineRow]:
    text = pdf_to_text(raw)
    i = text.find("Schaumweine")           # the open wines (Glaslweis, 0,5 lt) come first
    text = text[i:] if i > 0 else text
    sec = Sections("Bollicine")
    rows, cur = [], None
    for line in text.splitlines():
        st = line.strip()
        if not st:
            continue
        c = split_cols(st)
        m = re.search(r"€\s*([\d.,]+)\s*$", st)
        if len(c) == 1 and not m and len(st) < 25 and re.fullmatch(
                r"(?i)schaumweine|wei(?:ß|ss)(?:weine)?|weine|ros[ée](?:weine)?|rot(?:weine)?|"
                r"(?:süß|dessert)weine?|zum dessert|orange", st):
            if st.lower() != "weine":
                sec.feed({"weiß": "Weißweine", "rot": "Rotweine", "rosé": "Roséweine"}.get(st.lower(), st),
                         allow_skip=False)
            continue
        if len(c) == 2 and not c[1].startswith("€") and not m and re.search(r"[A-Za-z]", c[1]) \
                and not re.search(r"%|,", c[0]):
            cur = {"name": c[0], "prod": c[1], "open": True, "raw": st}
            continue
        if cur is None:
            continue
        if m:
            if not sec.skip:
                rows.append(mkrow(venue_id, sec.name, cur["name"], cur["prod"], price_of(m.group(1)),
                                  cur["raw"] + " | " + st, fmt=750))
            cur = None
            continue
        first = c[0]
        if re.match(r"(?:DOC|DOCG|IGT|IGP|DOP|AOC|\d{2,4})\b", first):
            cur["open"] = False
        elif cur["open"] and len(first) < 30 and not re.search(r"[,%]|^(?:Klassische|Cuvée aus|\d)", first) \
                and first[:1].isupper():
            cur["name"] += " " + first
            cur["open"] = False
    return rows


REGION_IMPORTERS = {
    "b13_enoweb_750": b13_enoweb_750,
    "b13_enoweb_nosmall": b13_enoweb_nosmall,
    "b13_vinoteqa": b13_vinoteqa,
    "b13_nif": b13_nif,
    "b13_orsogrigio": b13_orsogrigio,
    "b13_seceda": b13_seceda,
    "b13_steinrosl": b13_steinrosl,
    "b13_armentarola": b13_armentarola,
    "b13_diana": b13_diana,
    "b13_burje": b13_burje,
    "b13_blocal": b13_blocal,
    "b13_berghotel": b13_berghotel,
    "b13_vinzenz": b13_vinzenz,
    "b13_ratschings": b13_ratschings,
    "b13_sonnenberg": b13_sonnenberg,
    "b13_burggraefler": b13_burggraefler,
    "b13_quellenhof": b13_quellenhof,
    "b13_sonnbichl": b13_sonnbichl,
    "b13_schenna": b13_schenna,
    "b13_hidalgo": b13_hidalgo,
    "b13_marlena": b13_marlena,
    "b13_schwarzschmied": b13_schwarzschmied,
    "b13_hanswirt": b13_hanswirt,
    "b13_sonnenhof": b13_sonnenhof,
    "b13_goldenerose": b13_goldenerose,
    "b13_rabanser": b13_rabanser,
    "b13_shopware5": b13_shopware5,
    "b13_bernardi": b13_bernardi,
    "b13_toblino": b13_toblino,
    "b13_casadelvino": b13_casadelvino,
    "b13_karner": b13_karner,
    "b13_lagrein": b13_lagrein,
    "b13_saalerwirt": b13_saalerwirt,
}
REGION_FETCHERS = {
    "b13_vinoteqa_fetch": b13_vinoteqa_fetch,
    "b13_rabanser_fetch": b13_rabanser_fetch,
    "b13_shopware5_fetch": b13_shopware5_fetch,
    "b13_pages_fetch": pages_fetch,
}
