"""Importers for batch 22 of Paolo's new venues (Rome, Lazio, Viterbo).

Sources are in sources_b22.json (ids ``n<census>_<slug>``); every importer
and fetcher here is registered under a ``b22_`` name. Importers have the usual
signature ``fn(venue_id, raw) -> list[WineRow]``; multi-PDF and multi-page
sources reuse the generic ``pdf_list`` / ``paged`` fetchers (robots.txt
checked, polite pauses). Paolo's per-venue notes (skip glasses, beer,
spirits, food, gift boxes, large formats in shops) are applied in each
importer; pipeline.keep_row removes the rest.
"""
from __future__ import annotations

import json
import re

from .model import WineRow
from .region_centro_sud import _pages, _pdf_lines, _tail_producer
from .region_extra import _grapes_paren, _price
from .roma import ProducerSplitter
from .shops import _pdf_text, _row, _section_from_words, _soup
from .textutil import clean_space, find_vintage

YEAR = r"(?:19[4-9]\d|20[0-3]\d)"
YEAR_RX = re.compile(rf"(?<!\d){YEAR}(?!\d)")
NV_RX = re.compile(r"(?i)(?<!\w)(?:s\.\s?a\.?|n\.\s?v\.?|sa|nv)(?!\w)")
GLASS_RX = re.compile(r"(?i)calic[ei]|al bicchiere|by the glass|\bglass\b|mescita|coravin")
SKIP_RX = re.compile(r"(?i)birr[ae]|\bbeers?\b|sidr[oi]|ciders?|cocktail|distillat|spirits?\b|liquor|amar[io]\b|"
                     r"grapp|whisk|\brum\b|\bgin\b|vodka|cognac|armagnac|analcol|alcohol.?free|non.?alcol|soft drink|"
                     r"\bacqua\b|caff[eè]|\bt[eè]\b|bevande|aperitiv|vermouth|sake\b|sak[eè]\b")
PRICE_TAIL = re.compile(r"^(?P<body>.*?\S)\s{2,}(?:€\s*)?(?P<price>\d{1,3}(?:[.\s]\d{3})*(?:[.,]\s?\d{2})?|\d{4,5}(?:[.,]\d{2})?)"
                        r"\s*(?:€|euro)?\s*$", re.I)


def _tidy(s: str | None) -> str:
    return clean_space(re.sub(r"^[\s,;:–—\-|·•*._]+|[\s,;:–—\-|·•*_]+$", "", s or ""))


def _upper(s: str) -> bool:
    letters = [c for c in s if c.isalpha()]
    return len(letters) >= 3 and sum(c.isupper() for c in letters) >= 0.85 * len(letters)


def _cap(s: str | None) -> str | None:
    """Upper-case names -> Title Case (keep short particles lower)."""
    if not s:
        return s
    if not _upper(s):
        return s
    out = []
    for i, w in enumerate(s.split()):
        lw = w.lower()
        if i and lw in ("di", "del", "della", "dei", "delle", "de", "da", "e", "et", "la", "le", "du", "des", "d’", "d'"):
            out.append(lw)
        else:
            out.append(re.sub(r"(^|[’'\-(“\"«])(\w)", lambda m: m.group(1) + m.group(2).upper(), lw))
    return " ".join(out)


def _sec(*texts: str | None) -> str:
    """Section name from list headings ('Vini Rossi', 'BOLLICINE', 'Red wines'...)."""
    t = " ".join(x for x in texts if x)
    s = _section_from_words(t)
    return "" if s == "Vini" else s


TYPE_HEAD = [
    (re.compile(r"(?i)champagne"), "Champagne"),
    (re.compile(r"(?i)bollicin|\bbolle\b|rifermentat|spumant|sparkling|metodo classico|franciacorta|frizzant|mousseux|"
                r"bulles|cr[ée]mant"),
     "Bollicine"),
    (re.compile(r"(?i)rosat|\bros[ée]s?\b|rosè"), "Rosati"),
    (re.compile(r"(?i)\bdolc[ei]|dessert|passit|sweet|liquoros|vins? doux"), "Dolci"),
    (re.compile(r"(?i)\borange\b|macerat"), "Orange"),
    (re.compile(r"(?i)\bbianch[ie]|\bwhites?\b|\bblancs?\b"), "Bianchi"),
    (re.compile(r"(?i)\bross[ie]\b|\breds?\b|\brouges?\b"), "Rossi"),
]


def _sec_head(s: str) -> str:
    """Wine type of a heading line, '' when it names none (regions, producers)."""
    for rx, name in TYPE_HEAD:
        if rx.search(s or ""):
            return name
    return ""


def _mk(vid: str, section: str, wine: str, producer: str | None, raw: str, price: float | None,
        vintage: int | str | None = None, fmt: int | None = None, grapes: str | None = None,
        region: str | None = None) -> WineRow | None:
    """One row. `vintage`: an int from its own column, 'nv' for none, None = read it from the name."""
    w = wine or ""
    fmt = fmt or (1500 if re.search(r"(?i)\bmagnum\b|\b1[,.]5\s*(?:l|lt|litri)\b", w + " " + (raw or "")) else None)
    if re.search(r"(?i)\b0[,.]375\b|\b37[,.]5\s*cl\b|\bhalf bottle|mezza bottiglia", w):
        fmt = 375
    vin = None
    if isinstance(vintage, int):
        vin = vintage
    elif vintage is None:
        y = YEAR_RX.search(w)                       # 4-digit years only: '’61' is a cuvée name
        vin = int(y.group()) if y else None
    w = YEAR_RX.sub(" ", w) if vin or vintage == "nv" else w
    if vintage == "nv":
        w = NV_RX.sub(" ", w)
    w = re.sub(r"(?i)\bmagnum\b|\b1[,.]5\s*(?:l|lt|litri)\b\.?|\b0[,.]75\s*(?:l|lt)\b\.?", " ", w)
    w = re.sub(r"\(\s*\)|\s\.$", " ", w)
    w = _tidy(w)
    if not w or len(w) < 2:
        return None
    prod = _tidy(producer) or None
    r = _row(vid, section or "", w, prod, raw, price=price, vintage_src="", fmt_src=w, region=region,
             grapes=_tidy(grapes) or None, fmt=fmt)
    r.vintage = vin
    return r


def _dedupe(rows: list[WineRow | None]) -> list[WineRow]:
    out, seen = [], set()
    for r in rows:
        if r is None:
            continue
        k = (r.wine.lower(), (r.producer or "").lower(), r.vintage, r.format_ml, r.price_bottle)
        if k in seen:
            continue
        seen.add(k)
        out.append(r)
    return out


# ==========================================================================
# n1523 Maccheroni: three HTML pages (fetcher 'paged') with a schema.org Menu
# in JSON-LD: MenuSection = region, MenuItem 'Producer – Wine', description
# = grapes, offers.price.
# ==========================================================================
def b22_maccheroni(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    for page in _pages(raw):
        url = page.get("url", "")
        section = ("Rossi" if "red" in url else "Bianchi" if "white" in url else "")
        soup = _soup(page["html"].encode())
        for sc in soup.select('script[type="application/ld+json"]'):
            try:
                data = json.loads(sc.string or sc.get_text())
            except ValueError:
                continue
            for node in (data.get("@graph", [data]) if isinstance(data, dict) else data):
                if not isinstance(node, dict) or node.get("@type") != "Menu":
                    continue
                for ms in node.get("hasMenuSection") or []:
                    region = ms.get("name") or ""
                    for it in ms.get("hasMenuItem") or []:
                        name = clean_space(it.get("name") or "")
                        prod, sep, wine = name.partition(" – ")
                        if not sep:
                            prod, wine = None, name
                        sec = section or _sec(region, wine) or ("Bollicine" if "sparkling" in url else "")
                        if "sparkling" in url and not re.search(r"(?i)\bros[ée]|rosato|cerasuolo", wine + region):
                            sec = "Bollicine"
                        elif "sparkling" in url:
                            sec = "Rosati" if not re.search(r"(?i)brut|spumante|champagne|metodo", wine) else "Bollicine"
                        price = (it.get("offers") or {}).get("price")
                        rows.append(_mk(venue_id, sec, wine, prod, f"{name} | {price} | {region}",
                                        float(price) if price else None, grapes=it.get("description"),
                                        region=region))
    return _dedupe(rows)


# ==========================================================================
# n1525 Santo Palato: '[REGION]   Wine 2023   45' then 'Producer (grapes)'.
# Upper-case lines are sections (Italian + English); beers and ciders are
# skipped; the closing 'Lista delle magnums' is 1.5 l.
# ==========================================================================
def b22_santopalato_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _pdf_lines(raw)
    rows, section, magnum, skip = [], "", False, False
    i = 0
    while i < len(lines):
        ln = lines[i]
        s = ln.strip()
        i += 1
        if not s:
            continue
        m = re.match(r"^(?:(?P<left>[A-ZÀ-Ü’'/\- ]{3,}?)\s{2,})?(?P<wine>\S.*?)\s{2,}(?P<price>\d{2,4})$", s)
        if not m:
            if _upper(s) and not re.search(r"\d", s) and len(s) < 60:
                if re.search(r"(?i)magnum", s):
                    magnum = True
                elif re.search(r"(?i)vini|wines?\b|bollicin|spumant|birre|beers", s) and (_sec_head(s) or SKIP_RX.search(s)):
                    section, skip = s, bool(SKIP_RX.search(s))
            continue
        left = m.group("left") or ""
        if left and re.search(r"(?i)vin[oi]\b|wines?\b", left):
            section = left
        if skip or SKIP_RX.search(section):
            continue
        nxt = ""
        while i < len(lines) and not lines[i].strip():
            i += 1
        if i < len(lines) and not re.search(r"\s{2,}\d{2,4}$", lines[i].strip()):
            nxt = lines[i].strip()
            i += 1
        prod, grapes = _grapes_paren(nxt) if nxt else ("", None)
        wine = m.group("wine")
        rows.append(_mk(venue_id, _sec_head(section), wine, prod, f"{s} | {nxt}", float(m.group("price")),
                        vintage="nv" if NV_RX.search(wine) else None, fmt=1500 if magnum else None, grapes=grapes,
                        region=_cap(left) if left and not re.search(r"(?i)vin[oi]\b|wines?\b", left) else None))
    return _dedupe(rows)


# ==========================================================================
# n1527 Casa Coppelle: 'WINE NAME   [13%] 2020|S.A.  [1,5 Lt]  290,00 €', then
# grapes [abv], then '[Appellation –] Producer'. Further vintages of the same
# wine sit alone on the following lines ('13% 2014   6.900,00 €'). The half
# bottles page (centred), the dessert page (glass and bottle mixed) and the
# glass list are skipped.
# ==========================================================================
COPP_ITEM = re.compile(r"^(?P<wine>[^a-z].*?)?\s{2,}(?:(?P<abv>\d{1,2}(?:,\d)?\s?%)\s*)?(?P<year>" + YEAR + r"|S\.?\s?A\.?)"
                       r"\s+(?:(?P<fmt>\d[,.]\d)\s*Lt\s+)?(?P<price>[\d.]+,\s?\d{2})\s*€\s*$")


def b22_coppelle_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [l.rstrip() for l in _pdf_lines(raw)]
    rows, section, cur, stop = [], "", None, False
    for i, ln in enumerate(lines):
        s = ln.strip()
        if not s:
            continue
        if re.search(r"(?i)VINI DA DESSERT|mezze bottiglie", s):
            stop = "DESSERT" in s.upper()
            section = "skip" if "mezze" in s.lower() else section
            continue
        if stop:
            continue
        if _upper(s) and not re.search(r"\d", s) and re.search(r"(?i)vini|wines?|bollicin|champagne|spumant", s):
            section = s
            continue
        m = COPP_ITEM.match(ln if not ln.startswith(" " * 5) or not m_alone(ln) else ln)
        if not m:
            continue
        if section == "skip":
            continue
        fmt = int(float(m.group("fmt").replace(",", ".")) * 1000) if m.group("fmt") else None
        yr = m.group("year")
        vint = int(yr) if yr[0].isdigit() else "nv"
        price = _price(m.group("price").replace(" ", ""))
        wine = (m.group("wine") or "").strip()
        if wine and ln[:1] != " ":
            j = i + 1
            if j < len(lines) and _upper(lines[j]) and not re.search(r"\d", lines[j]):
                wine += " " + lines[j].strip()            # wrapped name ('“LE MACIOCHE”')
                j += 1
            grapes = lines[j].strip() if j < len(lines) else ""
            prod = lines[j + 1].strip() if j + 1 < len(lines) else ""
            if COPP_ITEM.match(lines[j + 1] if j + 1 < len(lines) else "") or not prod:
                prod = ""
            prod = re.split(r"\s[–-]\s?|\s?[–-]\s", prod)[-1] if re.search(r"(?i)\b(?:doc|docg|igt|igp|aoc|dop)\b|\s[–-]\s?", prod) else prod
            grapes = re.sub(r"\s*\d{1,2}(?:,\d)?\s?%", "", grapes)
            cur = (_cap(wine), _tidy(prod), grapes)
        elif not wine and cur:
            pass
        else:
            continue
        if cur is None:
            continue
        rows.append(_mk(venue_id, _sec_head(section), cur[0], cur[1], f"{cur[0]} | {s} | {cur[1]}", price, vintage=vint,
                        fmt=fmt, grapes=cur[2]))
    return _dedupe(rows)


def m_alone(ln: str) -> bool:
    return bool(re.match(r"^\s+(?:\d{1,2}(?:,\d)?\s?%\s*)?(?:" + YEAR + r"|S\.A\.)\s", ln))


# ==========================================================================
# Column tables (pdftotext -layout): the column starts of each page are the
# most frequent field starts of its priced lines; each word goes to the
# column whose start is the closest one at or before it (2 chars of slack),
# so 'Cuvée Prestige Extra Brut Ca’ Del Bosco' (one space) still splits.
# ==========================================================================
PRICE_END = re.compile(r"\s(?:€\s*)?(?P<price>\d{1,3}(?:\.\d{3})+(?:,\s?\d{2})?|\d{1,5}(?:[,.]\s?\d{2})?)\s*(?:€|euro)?\s*$",
                       re.I)
EURO_END = re.compile(r"\s€\s*(?P<price>\d{1,3}(?:\.\d{3})*(?:,\d{2})?|\d{4,5})\s*$")
FIELD_RX = re.compile(r"\S+(?: \S+)*")


def _pages_text(raw: bytes) -> list[list[str]]:
    from .region_centro_sud import _pdf_raws
    pages = []
    for pdf in _pdf_raws(raw):
        for pg in _pdf_text(pdf).split("\f"):
            pages.append([l.rstrip() for l in pg.splitlines()])
    return pages


def _col_starts(lines: list[str], min_share: float = 0.25, rx: re.Pattern = PRICE_END) -> list[int]:
    from collections import Counter
    cnt, n = Counter(), 0
    for ln in lines:
        m = rx.search(ln)
        if not m:
            continue
        body = ln[:m.start()]
        starts = [f.start() for f in FIELD_RX.finditer(body)]
        if len(starts) < 2:
            continue
        n += 1
        for st in starts[1:]:
            cnt[st] += 1
    cols: list[int] = []
    for st, k in sorted(cnt.items(), key=lambda x: -x[1]):
        if k < max(2, min_share * n):
            break
        if all(abs(st - c) > 3 for c in cols):
            cols.append(st)
    return sorted(cols)


def _split_cols(body: str, cols: list[int]) -> list[str]:
    """Words of `body` grouped by the column starts (column 0 = text before cols[0])."""
    out = [""] * (len(cols) + 1)
    for m in re.finditer(r"\S+", body):
        k = 0
        for j, c in enumerate(cols):
            if m.start() >= c - 2:
                k = j + 1
        out[k] = (out[k] + " " + m.group()).strip()
    return out


def _heading(s: str) -> bool:
    return _upper(s) and not PRICE_END.search(s) and len(s) < 70


# ==========================================================================
# n1530 Caffè Martini: columns 'Wine | Producer | Grapes | [Magnum] price €',
# continuation lines (rest of the name, of the producer or of the grapes)
# under the item. The glass and Coravin pages (dot leaders) come first and
# are skipped up to 'BOLLICINE / SPARKLING'.
# ==========================================================================
def _col_table(venue_id: str, raw: bytes, start_rx: re.Pattern | None = None, title: bool = False,
               stop_rx: re.Pattern | None = None) -> list[WineRow]:
    """Tables 'Wine | Producer | Grapes | [size] price' read by column positions (see _col_starts).
    Lines without a price under an item continue its cells. Dot-leader lines (glass lists) are ignored."""
    items, section, started, fmt_sec = [], "", start_rx is None, None
    for lines in _pages_text(raw):
        cols = _col_starts([l for l in lines if ". . ." not in l and "....." not in l])
        last = None
        for ln in lines:
            st = ln.strip()
            if not st or re.fullmatch(r"\d{1,3}", st):
                continue
            if stop_rx and stop_rx.search(st):
                return _col_rows(venue_id, items, title)
            if ". . ." in ln or "....." in ln:
                last = None
                continue
            if _heading(st):
                if start_rx and start_rx.search(st):
                    started = True
                if started and _sec_head(st):
                    section = _sec_head(st)
                    fmt_sec = _big_format(st) or (1500 if re.search(r"1[,.]5\s*l", st, re.I) else None)
                if re.search(r"(?i)mondo|world", st) and not _sec_head(st):
                    section = ""
                if re.search(r"(?i)super tuscan", st):
                    section = "Rossi"
                if re.search(r"(?i)magnum", st):
                    fmt_sec = 1500
                last = None
                continue
            if not started:
                continue
            m = PRICE_END.search(ln)
            if m and len(cols) >= 2:
                f = _split_cols(ln[:m.start()], cols)
                last = {"f": f, "price": m.group("price"), "section": section, "raw": st, "fmt": fmt_sec}
                items.append(last)
            elif last and cols:
                f = _split_cols(ln, cols)
                for k, v in enumerate(f):
                    if v and k < len(last["f"]):
                        last["f"][k] = (last["f"][k] + " " + v).strip()
                last["raw"] += " | " + st
    return _col_rows(venue_id, items, title)


def _col_rows(venue_id: str, items: list[dict], title: bool) -> list[WineRow]:
    rows = []
    for it in items:
        f = it["f"] + ["", "", ""]
        wine, prod, grapes = f[0], f[1], f[2]
        extra = " ".join(f[3:])
        if not wine or not prod:
            continue
        if title:
            wine = re.sub(r"(^|[\s“\"(])([a-zà-ü])", lambda m: m.group(1) + m.group(2).upper(), wine)
            prod = re.sub(r"(^|[\s“\"(\-])([a-zà-ü])", lambda m: m.group(1) + m.group(2).upper(), prod)
        fmt = _big_format(extra + " " + wine) or it["fmt"]
        sec = it["section"] or _sec(wine + " " + grapes)
        rows.append(_mk(venue_id, sec, wine, prod, it["raw"], _price(it["price"].replace(" ", "")), fmt=fmt,
                        grapes=grapes))
    return _dedupe(rows)


# ==========================================================================
# n1530 Caffè Martini: columns 'Wine | Producer | Grapes | [Magnum] price €',
# continuation lines under the item. The glass and Coravin pages (dot
# leaders) come first and are skipped up to 'BOLLICINE / SPARKLING'.
# ==========================================================================
def b22_martini_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    return _col_table(venue_id, raw, start_rx=re.compile(r"(?i)^BOLLICINE\s*/\s*SPARKLING"))


# ==========================================================================
# n1548 Crab: same kind of table 'Wine | Producer | Grapes | price €' (the
# font prints small capitals as lower case: words are capitalised again).
# Half bottles (dot leaders) are skipped; 'LE MAGNUM' items are 1.5 l.
# ==========================================================================
def b22_crab_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = _col_table(venue_id, raw, title=True, start_rx=re.compile(r"ORANGE WINE"),
                      stop_rx=re.compile(r"(?i)al calice|by the glass|AL CORAVIN"))
    return [r for r in rows if r.format_ml != 375]

# ==========================================================================
# n1534 Terrazza Borghese (The Tribune): columns 'Wine | Producer | abv | € price'
# with grapes below. Some items are printed on three lines (producer above,
# name, then abv and price alone). 'Coravin corner' and 'Vini al calice' are
# skipped up to the bottle list (VINI SPUMANTI).
# ==========================================================================
def b22_tribune_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, section, mode = [], "", "intro"
    grape_rx = re.compile(r"\d+\s?%|^(?:[A-Z][a-zà-ü']+(?: [A-Za-zà-ü']+)?,\s)+")
    for lines in _pages_text(raw):
        cols = _col_starts(lines, rx=EURO_END)
        pend: list[list[str]] = []
        prev_item = False
        for ln in lines:
            st = ln.strip()
            if not st or re.fullmatch(r"\d{1,3}|_+", st):
                continue
            if re.match(r"GRAPP", st):
                mode = "stop"
            if _heading(st) and re.search(r"(?i)vini|champagne|coravin|calice|grapp", st):
                if re.search(r"(?i)indice|index", st):
                    pass
                elif re.search(r"(?i)coravin|calice|glass", st):
                    mode = "glass"
                elif re.search(r"(?i)grapp", st):
                    mode = "stop"
                elif mode in ("glass", "intro") and re.search(r"(?i)spumanti", st) or mode == "list":
                    mode = "list"
                    section = _sec_head(st) or section
                pend, prev_item = [], False
                continue
            if re.match(r"^(?:Italia|Francia|Spagna|Germania|Austria|Portogallo|Usa|Cile|Argentina|Nuova Zelanda|"
                        r"Australia|Sud Africa|Slovenia|Grecia|Libano)\b", st):
                pend, prev_item = [], False
                continue
            if mode != "list" or not cols or st.startswith("Glass"):
                continue
            m = EURO_END.search(ln)
            f = _split_cols(ln[:m.start()] if m else ln, cols) + ["", ""]
            if m:
                wine, prod = f[0], f[1]
                if wine and grape_rx.search(wine) and pend and pend[-1][0]:
                    wine = pend[-1][0]                  # name above, grapes + producer + price below
                elif wine and grape_rx.search(wine) and rows and prev_item and not pend:
                    yr = YEAR_RX.search(ln)             # a further vintage of the wine above
                    wine = YEAR_RX.sub(" ", rows[-1][0]) + (" " + yr.group() if yr else "")
                    prod = prod or rows[-1][1]
                for pf in reversed(pend):
                    if not wine and pf[0] and not grape_rx.search(pf[0]):
                        wine = pf[0]
                    if not prod and pf[1]:
                        prod = pf[1]
                rows.append([wine, prod, st, _price(m.group("price")), section])
                pend, prev_item = [], True
            elif rows and not rows[-1][0] and f[0] and not f[1]:
                rows[-1][0] = f[0]                      # producer + price above, name below
                prev_item = False
            else:
                if prev_item and f[1] and (not f[0] or grape_rx.search(f[0])):
                    rows[-1][1] = (rows[-1][1] + " " + f[1]).strip()       # producer wrapped onto the next line
                    prev_item = False
                    continue
                pend.append(f)
                prev_item = False
    out = []
    for wine, prod, raw_s, price, section in rows:
        if not wine or not prod:
            continue
        out.append(_mk(venue_id, section or _sec(wine), wine, prod, raw_s, price))
    return _dedupe(out)

# ==========================================================================
# n1543 Giano (W Rome): 'PRODUCER' then '[Region] 2021|N.V.   Wine • Grapes   75'.
# Upper-case lines followed by an item are producers, the others are type
# or region headings. The glass and Coravin pages come first (the list
# starts at the first 'CHAMPAGNE' after 'CORAVIN SELECTION'); the cocktails
# at the end are skipped.
# ==========================================================================
GIANO_ITEM = re.compile(r"^(?P<left>(?:[A-Z][^\d]*?\s)?(?:" + YEAR + r"|N\.V\.))\s{2,}(?P<wine>\S.*?)\s{2,}"
                        r"(?P<price>\d{2,5})$")


def b22_giano_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [l.rstrip() for l in _pdf_lines(raw) if l.strip()]
    rows, section, mode, coravin, prod = [], "", "glass", False, None
    for i, ln in enumerate(lines):
        st = ln.strip()
        if re.search(r"COCKTAILS?|MOCKTAILS?", st):
            break
        if _upper(st) and not re.search(r"\d", st) and not ln.startswith(" " * 30):
            if "CORAVIN" in st:
                coravin = True
                continue
            nxt = lines[i + 1] if i + 1 < len(lines) else ""
            if GIANO_ITEM.match(nxt):
                prod = _cap(st)
                continue
            if mode == "glass" and coravin and st == "CHAMPAGNE":
                mode = "list"
            section = _sec_head(st) or section
            if re.search(r"(?i)resto del mondo", st):
                section = ""
            continue
        m = GIANO_ITEM.match(ln)
        if not m or mode != "list":
            continue
        wine, _, grapes = m.group("wine").partition("•")
        left = m.group("left")
        yr = YEAR_RX.search(left)
        region = _tidy(YEAR_RX.sub(" ", left).replace("N.V.", "")) or None
        rows.append(_mk(venue_id, section or _sec(wine + " " + grapes), wine, prod, st, float(m.group("price")),
                        vintage=int(yr.group()) if yr else "nv", grapes=grapes, region=region))
    return _dedupe(rows)


# ==========================================================================
# n1642 Aqua Vescine: 'Wine 2022 - Producer   Grapes   Region   38 €'; long
# grapes wrap above and below, so the price can sit one line off the name.
# Centred headings ('Bollicine Italia', 'Bianchi', 'Rossi'); spirits at the
# end ('Distillati') are skipped.
# ==========================================================================
def b22_aquavescine_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [l.rstrip() for l in _pdf_lines(raw)]
    rows, section, used = [], "", set()
    euro = re.compile(r"\s(?P<price>\d{1,4})\s*€\s*$")

    def name_at(j):
        if 0 <= j < len(lines) and j not in used:
            m = re.match(r"^(\S.*?)(?:\s{2,}|$)", lines[j])
            if m and re.search(r"\s[-–]\s?|\s?[-–]\s|\d{4}-\s", m.group(1)):
                return m.group(1)
        return None

    for i, ln in enumerate(lines):
        st = ln.strip()
        if re.match(r"^\s{20,}[A-Z][a-z]", ln) and not euro.search(ln) and len(st) < 30:
            if re.match(r"(?i)distillat|whisk|cognac|brandy|grapp|rum|gin\b", st):
                break
            section = _sec_head(st) or section
            continue
        m = euro.search(ln)
        if not m:
            continue
        for j in (i, i - 1, i + 1, i - 2):
            name = name_at(j)
            if name:
                used.add(j)
                break
        else:
            continue
        wine, prod = re.split(r"\s*[-–]\s+|\s+[-–]\s*|(?<=\d)-\s", name, maxsplit=1)[0], None
        parts = re.split(r"\s*[-–]\s+|\s+[-–]\s*|(?<=\d{4})-\s*", name)
        if len(parts) >= 2:
            wine, prod = " - ".join(parts[:-1]), parts[-1]
        prod = re.sub(r"(?i)\s+bio$", "", prod or "")
        if float(m.group("price")) < 15:            # dessert wines by the glass
            continue
        rows.append(_mk(venue_id, section, wine, prod, name + " | " + st, float(m.group("price"))))
    return _dedupe(rows)


# ==========================================================================
# n1647 La Palazzina: 'Producer “Label” Appellation 2023   30€' (the name may
# wrap), then '(grapes)', then the region. Champagne: 'PRODUCER' header,
# then 'Wine   90€'. Centred lines are headings. Without a quoted label the
# producer is split off by roma.ProducerSplitter (learnt from the list).
# ==========================================================================
def b22_palazzina_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [l.rstrip() for l in _pdf_lines(raw)]
    euro = re.compile(r"^(?P<body>\S.*?)\s+(?P<price>\d{1,4})\s?€\s*$")
    items, section, header = [], "", None
    for i, ln in enumerate(lines):
        st = ln.strip()
        if not st:
            continue
        m = euro.match(ln)
        if m:
            items.append({"body": m.group("body"), "price": float(m.group("price")), "section": section,
                          "header": header, "extra": []})
            header = None
            continue
        if re.match(r"^\s{15,}\S", ln) and len(st) < 40:
            if re.search(r"(?i)calic|bicchier", st):
                section = "skip"
            else:
                section = _sec_head(st) or (section if section != "skip" else "")
            header = None
            continue
        if _upper(st) and not re.search(r"\d", st) and i + 1 < len(lines) and euro.match(lines[i + 1]):
            header = _cap(st)
            continue
        if items:
            items[-1]["extra"].append(st)
    split = ProducerSplitter([it["body"] for it in items if not it["header"]])
    rows = []
    for it in items:
        if it["section"] == "skip":
            continue
        extra = [x for x in it["extra"] if not x.startswith("(") and not re.fullmatch(r"M = .*", x)]
        grapes = next((x.strip("()") for x in it["extra"] if x.startswith("(")), None)
        cont = extra[:-1] if extra and not it["extra"][-1].startswith("(") else extra
        cont = [x for x in cont if not it["extra"] or x != it["extra"][-1]]
        body = clean_space(it["body"] + " " + " ".join(cont))
        body = re.sub(r"\s+M$", "", body)                   # 'M = Macerato' marker
        if it["header"]:
            wine, prod = body, it["header"]
        else:
            q = re.search(r"[“”\"«]", body)
            if q and q.start() > 0:
                prod, wine = body[:q.start()], body[q.start():]
            else:
                wine, prod, _ = split.split(body)
        rows.append(_mk(venue_id, it["section"] or _sec(body), wine, prod, body + f" | {it['price']}", it["price"],
                        grapes=grapes))
    return _dedupe(rows)


BIG_FORMATS = [(r"magnum", 1500), (r"double magnum|jeroboam", 3000), (r"rehoboam", 4500),
               (r"mathusalem|methuselah|imperiale", 6000), (r"salmanazar", 9000), (r"balthazar", 12000),
               (r"nabuchodonosor", 15000), (r"mezza|half|0[,.]375|37[,.]5", 375)]


def _big_format(s: str) -> int | None:
    for rx, ml in BIG_FORMATS:
        if re.search(r"(?i)\b(?:" + rx + r")\b", s or ""):
            return ml
    return None


# ==========================================================================
# n1687 Jerò: 'PRODUCER' header, then 'Wine   450' items with the grapes or
# the bottle size (Magnum, Jeroboam...) on the next line. Upper-case lines
# not followed by an item are regions; mixed-case lines are type headings.
# ==========================================================================
def b22_jero_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [l.strip() for l in _pdf_lines(raw) if l.strip()]
    item = re.compile(r"^(?P<wine>\S.*?)\s{2,}(?P<price>\d{2,5})$")
    rows, section, prod, started = [], "", None, False
    for i, st in enumerate(lines):
        if st.startswith("ROMA ·"):
            started = True
            continue
        if re.search(r"(?i)al calice|by the glass", st):
            break                                       # glass of the week + sangria at the end
        if not started:
            continue
        m = item.match(st)
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        if not m:
            if _upper(st) and not re.search(r"\d", st):
                if item.match(nxt):
                    prod = _cap(st)
                continue
            if not item.match(st) and re.match(r"(?i)(vini |rossi |champagne|franciacorta|bollicine)", st):
                section = _sec_head(st) or section
                if re.search(r"(?i)dal mondo", st) and not _sec_head(st):
                    section = ""
            continue
        fmt = _big_format(nxt) if not item.match(nxt) else None
        grapes = nxt if not fmt and not item.match(nxt) and not _upper(nxt) else None
        rows.append(_mk(venue_id, section, m.group("wine"), prod, f"{st} | {nxt}", float(m.group("price")), fmt=fmt,
                        grapes=grapes))
    return _dedupe(rows)


# ==========================================================================
# n1549 The Appuntamento (drinks + wine list PDF): after '– WINE LIST –',
# 'WINE NAME 2022   .65' (price after a dot), then PRODUCER, grapes, region.
# A long name starts on the line above. Mixed-case lines are type headings.
# ==========================================================================
def b22_appuntamento_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [l.strip() for l in _pdf_lines(raw) if l.strip()]
    item = re.compile(r"^(?P<wine>\S.*?)\s+\.(?P<price>\d{2,4})$")
    rows, section, started, prefix, last, stage = [], "", False, "", None, 0
    for st in lines:
        if "WINE LIST" in st:
            started = True
            continue
        if not started or re.fullmatch(r"\d{1,3}", st):
            continue
        m = item.match(st)
        if m:
            last = {"wine": clean_space(prefix + " " + m.group("wine")), "price": float(m.group("price")),
                    "section": section, "prod": None, "grapes": None, "raw": st}
            rows.append(last)
            prefix, stage = "", 1
            continue
        if re.match(r"^[A-Z ]+\s+\d{2}$", st):           # index lines 'BIANCHI   06'
            continue
        if _upper(st):
            if last is not None and stage in (1, 2):
                if last["prod"]:
                    last["wine"] += " " + last["prod"].upper()     # the name wrapped after the price
                last["prod"], stage = st, 2
            else:
                prefix = (prefix + " " + st).strip()
            continue
        if last is not None and stage == 2:
            last["prod"] = _cap(last["prod"])
            last["grapes"], stage = st, 3
            continue
        if stage == 3:
            stage = 4                                    # region line
            continue
        if len(st) < 30:
            section = _sec_head(st) or section
            prefix, last, stage = "", None, 0
    out = [_mk(venue_id, r["section"] or _sec(r["wine"]), _cap(r["wine"]), _cap(r["prod"]), r["raw"], r["price"],
               grapes=r["grapes"]) for r in rows]
    return _dedupe(out)


# ==========================================================================
# n1542 Il Marchese: centred upper-case lines 'WINE [2021] [(GRAPES)] - PRODUCER
# (REGION)   price' (two vintages: '2013/2015   480/450'). The glass list
# comes first (up to the 'BOLLICINE' heading); a name may wrap on the line
# above its price.
# ==========================================================================
def b22_marchese_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [l.strip() for l in _pdf_lines(raw) if l.strip()]
    item = re.compile(r"^(?P<body>\S.*?)\s{2,}(?P<price>\d{2,4}(?:/\d{2,4})?)$")
    rows, section, started, pend = [], "", False, ""
    for st in lines:
        m = item.match(st)
        if not m:
            if _upper(st) and (_sec_head(st) or st.startswith("I GRANDI")) and len(st) < 40:
                if st.startswith("BOLLICINE"):
                    started = True
                section = _sec_head(st)
                pend = ""
            elif _upper(st) and started:
                pend = st                                 # name wrapped above the price line
            continue
        if not started:
            continue
        body = clean_space(pend + " " + m.group("body"))
        pend = ""
        region = None
        rm = re.search(r"\(([A-Z’' ]+)\)\s*-?$", body)
        if rm and not re.search(r",", rm.group(1)):
            region, body = rm.group(1).title(), body[:rm.start()]
        body, grapes = _grapes_paren(body)
        years = re.findall(YEAR, body)
        body = clean_space(re.sub(r"(?<!\d)" + YEAR + r"(?:/" + YEAR + r")?(?!\d)", " ", body))
        parts = re.split(r"\s*[-–]\s*(?=[A-Z][^-–]*$)", body.strip(" -"))
        wine, prod = (parts[0], parts[-1]) if len(parts) > 1 else (body, None)
        prices = m.group("price").split("/")
        for k, pr in enumerate(prices):
            vy = years[k] if k < len(years) else (years[0] if years else None)
            rows.append(_mk(venue_id, section, _cap(wine), _cap(prod), st, float(pr),
                            vintage=int(vy) if vy else "nv", grapes=_cap(grapes) if grapes else None,
                            region=region))
    return _dedupe(rows)


# ==========================================================================
# n1544 Trattoria Vecchia Roma: '-Appellation 2023 (Place) – ‘Label’ – Az.
# Producer' (wrapping on 1-2 lines), then grapes, ageing and 'Vol.13%', and
# the price alone on the next line. Centred lines are type headings.
# ==========================================================================
def b22_vecchiaroma_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [l.rstrip() for l in _pdf_lines(raw)]
    rows, section, name, state = [], "", [], 0
    detail = re.compile(r"\d+\s?%|^(?:Affinamento|Maturazione|Sboccatura|Metodo|Vino frizzante|Vinificazione)|Vol\.", re.I)
    for ln in lines:
        st = ln.strip()
        if not st:
            continue
        if re.fullmatch(r"\d{2,4}", st) and name:
            body = clean_space(" ".join(name))
            name, state = [], 0
            body = re.sub(r"^\s*-\s*", "", body)
            prod = None
            m = re.search(r"[–-]\s*Az\.\s*(.+)$", body)
            if m:
                prod, body = m.group(1), body[:m.start()]
            body = re.sub(r"\([^()]*\)", " ", body)
            if not prod:
                q = list(re.finditer(r"[‘'“\"][^’'”\"]+[’'”\"]", body))
                if q and _tidy(body[q[-1].end():]):
                    prod, body = body[q[-1].end():], body[:q[-1].end()]
            prod = re.sub(r"\([^()]*\)?", " ", prod or "")
            wine = re.sub(r"\s[–-]\s?|\s?[–-]\s", " ", body)
            rows.append(_mk(venue_id, section, wine, prod, body + " | " + st, float(st)))
            continue
        if re.match(r"^\s{12,}\S", ln) and not detail.search(st) and len(st) < 45:
            section = _sec_head(st) or section
            name, state = [], 0
            continue
        if state == 1 and re.match(r"^-\s?Az\.", st):
            name.append(st)
            continue
        if state == 1 and re.fullmatch(r"[A-Z][a-zà-ü’' ]+(?:,\s?[A-Z][a-zà-ü’' ]+)+", st):
            state = 2                                    # grapes without percentages
            continue
        if st.startswith("-") or (state == 0 and re.search(r"\d{4}|DOC|IGT|IGP|DOP", st) and not detail.search(st)):
            name, state = [st], 1
            continue
        if state == 1:
            if detail.search(st):
                state = 2
            else:
                name.append(st)
    return _dedupe(rows)


def _two_columns(lines: list[str], lo: int = 40, hi: int = 90) -> list[str]:
    """Lines of a two-column page: the left column first, then the right one. The split is the most
    frequent start of a text run after 3+ spaces between `lo` and `hi`."""
    from collections import Counter
    cnt = Counter()
    for ln in lines:
        for m in re.finditer(r"\s{3,}(?=\S)", ln):
            if lo <= m.end() <= hi:
                cnt[m.end()] += 1
    if not cnt:
        return lines
    c = cnt.most_common(1)[0][0]
    left, right = [], []
    for ln in lines:
        cut = c
        while cut > 0 and cut < len(ln) and ln[cut - 1] != " ":
            cut -= 1                                     # do not cut a word
        if ln[:cut].strip() and len(ln) > c and not re.search(r"\s{2,}", ln[max(0, cut - 3):cut + 1]):
            cut = c                                      # a centred heading crosses the split
        left.append(ln[:cut].rstrip())
        right.append(ln[cut:].rstrip())
    return left + right


# ==========================================================================
# n1546 Piperno: two columns per page; 'Wine [DOC] - Producer   45' (the
# producer may wrap), grapes, sometimes a tasting note. Centred headings
# ('Vini bianchi', 'Vini rossi'); 'VINI AL CALICE' is skipped (Paolo).
# ==========================================================================
def b22_piperno_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    item = re.compile(r"^(?P<body>\S.*?)\s{2,}(?P<price>\d{2,4})$")
    tail_wrap = re.compile(r"(?:[-,]|\b(?:Az\.|di|del|della|dei|de|Tenuta|Tenimenti|Abbazia|Castello|Cantina|"
                           r"Marchesi|Fattoria))$")
    rows, section = [], ""
    for page in _pages_text(raw):
        head = next((l.strip() for l in page if re.match(r"^\s{25,}(?:Vini|Bollicine|Champagne)", l)), None)
        if head:
            section = _sec_head(head)
        sub, glass, last, wrap = section, False, None, False
        for ln in _two_columns(page):
            st = ln.strip()
            if not st or "PIPERNO" in st or st.startswith("Prezzi"):
                continue
            if re.match(r"^(?:Vini|Bollicine)\b", st) and len(st) < 30 and not item.match(st):
                continue
            if _upper(st) and (not re.search(r"\d", st) or "DISTILLATI" in st):
                glass = bool(GLASS_RX.search(st) or SKIP_RX.search(st) or re.search(r"DESSERT|DISTILLATI", st))
                sub = _sec_head(st) or section
                last = None
                continue
            m = item.match(st)
            if m:
                last = {"body": m.group("body"), "price": float(m.group("price")), "grapes": None,
                        "section": sub, "glass": glass}
                rows.append(last)
                wrap = bool(tail_wrap.search(last["body"]))
                continue
            if last is None:
                continue
            if wrap and not re.search(r"\d|%", st) and len(st) < 40:
                last["body"] += " " + st
                wrap = False
                continue
            if last["grapes"] is None:
                last["grapes"] = st
            wrap = False
    out = []
    for r in rows:
        if r["glass"]:
            continue
        body = clean_space(r["body"].replace(" -", " - ").replace("- ", " - "))
        wine, sep, prod = body.rpartition(" - ")
        if not sep:
            wine, prod = body, None
        prod = re.sub(r"^Az\.\s*", "", prod or "") or None
        out.append(_mk(venue_id, r["section"], wine, prod, body + f" | {r['price']}", r["price"], grapes=r["grapes"]))
    return _dedupe(out)


STYLE_WORDS = {"brut", "extra", "dry", "nature", "pas", "dosé", "dose", "dosage", "zero", "zéro", "rosé", "rose", "rosè",
               "rosato", "bianco", "rosso", "satén", "saten", "millesimato", "riserva", "superiore", "classico",
               "frizzante", "spumante", "sur", "lie", "secco", "dolce", "metodo", "grigio", "blanc", "noir", "rouge",
               "de", "di", "del", "noirs", "blancs", "cuvèe", "cuvée", "reserve", "réserve"}
HOUSE_START = {"castel", "castello", "villa", "podere", "poderi", "tenuta", "tenute", "cantina", "cantine", "fattoria",
               "domaine", "château", "chateau", "maison", "az.", "azienda", "cascina", "masseria", "feudo", "feudi"}
DENOM_RX = re.compile(r"\b(?:DOCG|DOC|IGT|IGP|AOC|AOP|DOP|VdF|Vin de France)\b")


def _producer_after_label(body: str) -> tuple[str, str | None]:
    """'Appellation “Label” style Producer' / 'Appellation DOC grape Producer' -> (wine, producer)."""
    from .roma import _is_wine_word
    q = list(re.finditer(r"[“”\"][^“”\"]{1,60}[“”\"]", body))
    cut = q[-1].end() if q else (list(DENOM_RX.finditer(body))[-1].end() if DENOM_RX.search(body) else 0)
    toks = body[cut:].split()
    k = 0
    while k < len(toks) - 1 and toks[k].lower() not in HOUSE_START and \
            (toks[k].lower() in STYLE_WORDS or _is_wine_word(toks[k])):
        k += 1
    if not toks or (k >= len(toks)) or cut == 0:
        return body, None
    prod = " ".join(toks[k:])
    wine = clean_space(body[:cut] + " " + " ".join(toks[:k]))
    return wine, prod


# ==========================================================================
# n1531 Seu Pizza Illuminati (menu PDF, wine pages): 'Appellation “Label”
# style Producer (12,5%) € 43   REGION' + grapes line. The producer is the
# text after the label (or after DOC/IGT), less style and grape words.
# Food before 'CARTA DEI VINI' and the dessert/spirits/drinks pages after
# 'VINI DOLCI E DISTILLATI' are skipped (Paolo).
# ==========================================================================
def b22_seu_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [l.rstrip() for l in _pdf_lines(raw)]
    item = re.compile(r"^(?P<body>\S.*?)\s*\((?P<abv>\d{1,2}(?:[,.]\d)?\s?%)\)\s*€\s?(?P<price>\d{2,4})\b")
    rows, section, started = [], "", False
    for ln in lines:
        st = ln.strip()
        if not st:
            continue
        if not started:
            started = bool(re.search(r"GLI CHAMPAGNE", st))
            if started:
                section = "Champagne"
            continue
        if re.search(r"DISTILLATI|HAPPY ENDING", st):
            break
        m = item.match(st)
        if not m:
            head = re.split(r"\s{3,}", st)[0]
            if _upper(head) and not re.search(r"\d", head):
                section = _sec_head(head) or section
            continue
        body = m.group("body").strip("“” ")
        wine, prod = _producer_after_label(m.group("body"))
        rows.append(_mk(venue_id, section, wine, prod, st, float(m.group("price"))))
    return _dedupe(rows)


def _txt(el) -> str:
    return clean_space(el.get_text(" ")) if el is not None else ""


# ==========================================================================
# n1533 Bottega Tredici: .mmar26-item cards 'Wine — Producer' + place note,
# grapes, price; .mmar26-section-title headings (Frizzanti, Uve Bianche...).
# ==========================================================================
def b22_bottegatredici(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows, section = [], ""
    for el in soup.select(".mmar26-section-title, .mmar26-item"):
        if "mmar26-section-title" in (el.get("class") or []):
            t = _txt(el)
            section = "skip" if GLASS_RX.search(t) or SKIP_RX.search(t) else \
                ("Bollicine" if re.search(r"(?i)frizzant|bolle|spumant|metodo", t) else _sec_head(t) or
                 ("Bianchi" if re.search(r"(?i)uve bianche", t) else "Rossi" if re.search(r"(?i)uve rosse|uve nere", t)
                  else section))
            continue
        if section == "skip":
            continue
        name_el = el.select_one(".mmar26-item-name")
        note = name_el.select_one(".mmar26-item-name-note") if name_el else None
        place = _txt(note)
        if note:
            note.extract()
        name = _txt(name_el)
        wine, sep, prod = name.partition(" — ")
        grapes = _txt(el.select_one(".mmar26-item-name-en"))
        price = _price(_txt(el.select_one(".mmar26-item-price")))
        if price is not None and price < 12:              # dessert wines by the glass
            continue
        rows.append(_mk(venue_id, section, wine, prod if sep else None, f"{name} | {place} | {grapes} | {price}", price,
                        grapes=grapes, region=place or None))
    return _dedupe(rows)


# ==========================================================================
# n1538 Il Gabbiano: tabs .wine-section (bianchi, rosati, rossi, bollicine;
# 'calice' and 'piccoli' 37.5 cl skipped), .wine-item name / producer /
# vintage / price.
# ==========================================================================
def b22_gabbiano(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for sec in soup.select(".wine-section"):
        sid = (sec.get("id") or "").replace("section-", "")
        if sid in ("calice", "piccoli"):
            continue
        for it in sec.select(".wine-item"):
            wine = _txt(it.select_one(".wine-item-name"))
            prod = _txt(it.select_one(".wine-item-producer"))
            yr = _txt(it.select_one(".wine-item-vintage"))
            price = _price(_txt(it.select_one(".wine-item-price")))
            grapes = None
            for blk in it.select(".wine-detail-block"):
                if _txt(blk.select_one(".wine-detail-label")).lower() == "vitigno":
                    grapes = _txt(blk.select_one(".wine-detail-value"))
            wine = re.sub(r"^(.+?) – (.+)$", r"\2 \1", wine) if prod and wine.count(" – ") == 1 else wine
            rows.append(_mk(venue_id, _sec_head(sid), wine, prod, f"{wine} | {prod} | {yr} | {price}", price,
                            vintage=int(yr) if re.fullmatch(YEAR, yr) else "nv", grapes=grapes))
    return _dedupe(rows)


# ==========================================================================
# n1539 Da Massi: sections #menu-bianchi/-rose/-bollicine/-rossi with
# 'Wine' + 'Region · Producer' + price; the glass/carafe section is skipped.
# ==========================================================================
def b22_damassi(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for sec in soup.select("section.vkdm-menu-section"):
        title = _txt(sec.select_one("h2"))
        if GLASS_RX.search(title) or "calice" in (sec.get("id") or ""):
            continue
        for it in sec.select(".vkdm-menu-item"):
            wine = _txt(it.select_one(".vkdm-menu-item__name"))
            sub = _txt(it.select_one("small"))
            region, _, prod = sub.rpartition(" · ")
            price = _price(_txt(it.select_one(".vkdm-menu-item__price")))
            wine, grapes = _grapes_paren(wine)
            rows.append(_mk(venue_id, _sec_head(title), wine, prod or None, f"{wine} | {sub} | {price}", price,
                            grapes=grapes, region=region or None))
    return _dedupe(rows)


def _html_lines(raw: bytes) -> list[str]:
    soup = _soup(raw)
    for t in soup(["script", "style", "noscript"]):
        t.decompose()
    return [clean_space(l) for l in soup.get_text("\n").splitlines() if clean_space(l)]


# ==========================================================================
# n1536 Vladimiro: text blocks 'Wine —' / 'PRODUCER (Place) • DOC • 13%' /
# [grapes • ageing] / '€ 30,00'. Upper-case headings VINI BIANCHI, VINI
# ROSSI, BOLLICINE... (the rest of the 500-label cellar is in images).
# ==========================================================================
def b22_vladimiro(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    rows, section, cur = [], "", None
    for st in lines:
        if st.endswith("—") or st.endswith("–"):
            cur = {"wine": st.rstrip("—– "), "prod": None, "grapes": None}
            continue
        if cur is not None:
            pm = re.fullmatch(r"€\s*([\d.]+,\d{2})", st)
            if pm:
                price = _price(pm.group(1))
                rows.append(_mk(venue_id, section, cur["wine"], cur["prod"],
                                f"{cur['wine']} | {cur['prod']} | {st}", price, grapes=cur["grapes"]))
                cur = None
                continue
            if cur["prod"] is None and "•" in st:
                m = re.match(r"^(?P<p>[^()•]+?)\s*(?:\((?P<place>[^)]*)\))?\s*•", st)
                cur["prod"] = _cap(m.group("p")) if m else None
                continue
            if cur["grapes"] is None:
                cur["grapes"] = st.split("•")[0].strip()
            continue
        if _upper(st) and len(st) < 40:
            if re.search(r"MEZZE BOTTIGLIE|CALICE", st):
                break                                   # half bottles and glasses close the list
            section = _sec_head(st) or section
    return _dedupe(rows)


# ==========================================================================
# n1535 Modo: 'WINE NAME Producer – REGION' (upper-case name, mixed-case
# producer), grapes, a tasting note, '€ 48' (or '€ 39/ €10 calice': the
# bottle price is kept). Only 'Vini in Bottiglia' is read (Paolo: no calici).
# ==========================================================================
def b22_modo(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    rows, section, started, buf = [], "", False, []
    for st in lines:
        if re.match(r"(?i)vini in bottiglia", st):
            started, buf = True, []
            continue
        if not started:
            continue
        if re.match(r"(?i)i nostri contatti", st):
            break
        pm = re.match(r"^€\s*(\d{1,4}(?:[.,]\d{1,2})?)", st)
        if pm:
            if buf:
                head = buf[0]
                region = None
                rm = re.search(r"\s[–—-]\s*([A-ZÀ-Ü' ]{3,})$", head)
                if rm:
                    region, head = rm.group(1).title(), head[:rm.start()]
                toks = head.split()
                k = 0
                while k < len(toks) and re.fullmatch(r"[A-ZÀ-Ü0-9.’'&-]+", toks[k]):
                    k += 1
                wine, rest = " ".join(toks[:k]), toks[k:]
                j = len(rest)                            # trailing upper/style words belong to the name
                while j > 0 and (re.fullmatch(r"[A-ZÀ-Ü0-9.’'&-]+", rest[j - 1]) or rest[j - 1].lower() in STYLE_WORDS):
                    j -= 1
                prod, tail = " ".join(rest[:j]), " ".join(rest[j:])
                wine = re.sub(r"\bD\.O\.C\.?G?\.?|\bD\.O\.P\.?|\bDOCG?\b", " ", _cap(wine) + " " + (_cap(tail) or ""))
                rows.append(_mk(venue_id, section, wine, re.sub(r"^di\s+", "", prod) or None,
                                f"{buf[0]} | {st}", _price(pm.group(1)), region=region))
            buf = []
            continue
        if len(st) < 25 and (_sec_head(st) or re.match(r"(?i)bollicine|vini", st)):
            section, buf = _sec_head(st) or section, []
            continue
        buf.append(st)
    return _dedupe(rows)

def _decode_mixed(raw: bytes) -> bytes:
    """UTF-8 page with stray Mac Roman bytes: invalid sequences are read as Mac Roman."""
    import codecs

    def handler(err):
        return err.object[err.start:err.end].decode("mac_roman"), err.end
    codecs.register_error("b22_macroman", handler)
    return raw.decode("utf-8", errors="b22_macroman").encode("utf-8")


# ==========================================================================
# n1540 Royal Art Café: 'Wine' / '(Producer • grapes • Region • 13% Vol.)' /
# '€' / '25' / ',00' under 'VINI ... / ... WINES' headings. The glass
# lists ('La mescita', 'Bicch. 10cl'), dessert wines by the glass, spirits
# and beers are skipped (Paolo). The page mixes UTF-8 and Mac Roman bytes.
# ==========================================================================
def b22_royalart(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(_decode_mixed(raw))
    rows, section, ok, i = [], "", False, 0
    while i < len(lines):
        st = lines[i]
        if re.search(r"(?i)\bbicch\.|mescita|by the glass|\b\d+\s?cl\b|amari|liquori|birr|cocktail|distillat", st) \
                and not st.startswith("("):
            ok = False
        elif re.match(r"^VINI\b", st) and _upper(st):
            ok, section = True, _sec_head(st)
        elif ok and re.match(r"^(?:Bianchi|Rossi|Rosati|Bollicine)\s*/", st):
            section = _sec_head(st)
        if ok and i + 4 < len(lines) and lines[i + 1].startswith("(") and lines[i + 2] == "€" and \
                re.fullmatch(r"\d{1,4}", lines[i + 3]):
            inner = re.sub(r"\)\s*\w*$", "", lines[i + 1]).lstrip("( ")
            parts = [p.strip() for p in re.split(r"[•–]", inner)]
            prod = parts[0] if parts else None
            grapes = parts[1] if len(parts) > 3 else None
            rows.append(_mk(venue_id, section, st, prod, f"{st} | {lines[i + 1]} | {lines[i + 3]}",
                            float(lines[i + 3]), grapes=grapes))
            i += 4
            continue
        i += 1
    return _dedupe(rows)


# ==========================================================================
# n1541 Sporting Beach (Ostia): 'Producer' (only before its first wine),
# 'Wine', then 'Appellation - grapes 13% Vol. €31,00[/16,00 ml.375]'.
# 'Cal. €7,00' glass prices and half-bottle-only lines are skipped.
# ==========================================================================
def b22_sporting(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    price_rx = re.compile(r"€\s?(\d{1,4}(?:[.,]\d{2})?)")
    is_price = [bool(price_rx.search(l)) for l in lines]
    rows, section, prod, started = [], "", None, False
    for i, st in enumerate(lines):
        if _upper(st.split("(")[0]) and len(st) < 60 and not is_price[i]:
            if re.search(r"(?i)calic|distillat|amari|birr|cocktail|caff", st):
                started = False
                continue
            if re.search(r"(?i)dolci|passit|grapp|whisk", st):
                break
            sec = _sec_head(st)
            if sec or re.search(r"SPUMANTI|CHAMPAGNE", st):
                started, section, prod = True, sec or "Bollicine", None
            continue
        if not started or not is_price[i] or i < 1:
            continue
        k = i - 1
        yr_line = None
        if re.fullmatch(YEAR, lines[k]) and k >= 1:
            yr_line, k = lines[k], k - 1                 # 'Annamaria Clementi' / '2015' / detail
        wine = lines[k]
        if wine.startswith("Cal") or is_price[k]:
            continue
        m = price_rx.search(st)
        if re.search(r"ml\.?\s?375|0[,.]375", st[m.end():m.end() + 12]):
            continue                                    # half bottle only
        if k >= 1 and not is_price[k - 1] and not (_upper(lines[k - 1]) and len(lines[k - 1]) < 60) \
                and not lines[k - 1].startswith("Cal"):
            prod = lines[k - 1]
        detail = (yr_line or "") + " " + st[:m.start()]
        if (_price(m.group(1)) or 0) < 12:
            continue                                    # dessert wines and grappas by the glass
        yr = YEAR_RX.search(detail)
        rows.append(_mk(venue_id, section, wine.rstrip("*"), prod, f"{prod} | {wine} | {st}", _price(m.group(1)),
                        vintage=int(yr.group()) if yr else "nv"))
    return _dedupe(rows)


# ==========================================================================
# n1644 Tarbert (Frascati): 'Wine' / 'Producer' / ['€5' glass] / '€20'
# under BOLLICINE / VINI BIANCHI / VINI ROSATI / VINI ROSSI; region lines
# (Alto Adige, Sicilia...) sit between wines. The bottle price is the last.
# ==========================================================================
def b22_tarbert(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    prx = re.compile(r"^€\s?(\d{1,5}(?:[.,]\d{2})?)$")
    rows, section, i = [], None, 0
    while i < len(lines):
        st = lines[i]
        if _upper(st) and len(st) < 30 and not prx.match(st):
            if section is not None and not _sec_head(st):
                break
            section = _sec_head(st) or section
            i += 1
            continue
        if section is not None and prx.match(st):
            j = i
            while j + 1 < len(lines) and prx.match(lines[j + 1]):
                j += 1
            if i >= 2 and not prx.match(lines[i - 1]) and not prx.match(lines[i - 2]) \
                    and not (_upper(lines[i - 2]) and len(lines[i - 2]) < 30):
                wine, prod = lines[i - 2], lines[i - 1]
                rows.append(_mk(venue_id, section, wine, prod, f"{wine} | {prod} | {lines[j]}",
                                _price(prx.match(lines[j]).group(1))))
            i = j + 1
            continue
        i += 1
    return _dedupe(rows)


# ==========================================================================
# n1649 Eugenio (Velletri): blocks 'Wine' / 'Producer' / ['13%'] / [year] /
# 'Region' / '€ 16,00', followed by an optional '(grapes)' note that can
# wrap. Headings: 'Le Bollicine', 'Bianchi Leggeri', 'Rossi Strutturati'...
# ==========================================================================
def b22_eugenio(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    prx = re.compile(r"^€\s?(\d{1,4}(?:[.,]\d{2})?)$")
    hrx = re.compile(r"(?i)^(?:le |i |vini )?(bollicine|bianchi|rossi|rosati|dolci|passiti)\b.{0,25}$")
    rows, section, block, started, paren = [], "", [], False, False
    for st in lines:
        if not started:
            started = bool(re.match(r"(?i)le bollicine$", st))
            if started:
                section = "Bollicine"
            continue
        if paren or st.startswith("("):
            paren = ")" not in st
            if len(block) == 1:
                block = []                              # 'Terre di Leone' / '(grapes)': a note on the last wine
            continue
        m = prx.match(st)
        if not m:
            if hrx.match(st) and not block:
                section = _sec_head(st) or section
                continue
            block.append(st)
            continue
        for k in range(len(block) - 1, -1, -1):           # a heading glued to the block
            if hrx.match(block[k]) and len(block) - k > 2:
                section = _sec_head(block[k]) or section
                block = block[k + 1:]
                break
        if len(block) >= 2:
            wine, prod = block[0], re.sub(r"\s*[\d.,]+\s?%$", "", block[1])
            yr = next((b for b in block[2:] if re.fullmatch(YEAR, b)), None)
            region = block[-1] if len(block) > 2 and not re.fullmatch(YEAR + r"|[\d.,]+\s?%", block[-1]) else None
            wine, grapes = _grapes_paren(wine)
            sec = "Rosati" if re.search(r"(?i)\brosato\b", wine) else section
            rows.append(_mk(venue_id, sec, wine, prod, " | ".join(block + [st]), _price(m.group(1)),
                            vintage=int(yr) if yr else "nv", grapes=grapes, region=region))
        block = []
        if re.search(r"(?i)distillat|grapp|amari", section or ""):
            break
    return _dedupe(rows)


# ==========================================================================
# n1643 La Villetta (Formia, Wix menu page): 'AZ. PRODUCER' then wines as
# '"Name" appellation' / 'Uva ...' / '22 €' under 'Champagne', 'Vini
# Bianchi (Lazio)', 'Vini Rosè', 'Vini Rossi(Toscana)'... Region lines
# (Francia, Lombardia) are skipped; half bottles close the list.
# ==========================================================================
def b22_villetta(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    prx = re.compile(r"^(\d{1,4}(?:[.,]\d{2})?)\s?€$")
    prod_rx = re.compile(r"(?i)^(?:az\.?\s*(?:agr\.\s*|vit\.\s*|vin\.\s*|viticola\s+|vinicola\s+|agricola\s+)?|cantina produttori\s+|cantine?\s+|"
                         r"vini azienda\s+|tenuta\s+)")
    head_rx = re.compile(r"(?i)^(?:champagne|vini\s*(?:bianchi|rossi|ros[èeé]|rosati|dolci|passiti|"
                         r"spumanti)|bollicine|spumanti)\b")
    rows, section, prod, block, started = [], "", None, [], False
    for st in lines:
        if re.match(r"(?i)mezze bottiglie|vini al calice|distillat|grappe", st):
            if started:
                break
        if head_rx.match(st) and len(st) < 45:
            started, block = True, []
            section = "Bollicine" if re.match(r"(?i)champagne|spumant|bollicin", st) else _sec_head(st) or section
            continue
        if not started:
            continue
        if prod_rx.match(st) and (st.upper() == st or re.match(r"(?i)az\.|vini azienda|cantina produttori", st)):
            p_ = prod_rx.sub("", st).strip()
            prod, block = (_cap(p_) if _upper(p_) else p_), []
            continue
        m = prx.match(st)
        if m:
            wl = [b for b in block if not re.match(r"(?i)^uv[ae]\b", b)]
            gl = [b for b in block if re.match(r"(?i)^uv[ae]\b", b)]
            if wl:
                wine = wl[-1]
                grapes = re.sub(r"(?i)^uv[ae]\s*:?\s*", "", gl[0]) if gl else None
                sec = "Bollicine" if re.search(r"(?i)spumant|metodo classico|franciacorta|cr[ée]mant|brut\b", wine) \
                    else section
                rows.append(_mk(venue_id, sec, wine.replace('"', "“", 1).replace('"', "”", 1), prod,
                                f"{prod} | {wine} | {st}", _price(m.group(1)), grapes=grapes))
            block = []
            continue
        if len(st) < 25 and not block and re.fullmatch(r"[A-Z][a-zà-ù ]+(?:\s[A-Z][a-zà-ù]+)*", st) \
                and not re.search(r"\d", st):
            continue                                      # region line ('Francia', 'Lombardia')
        block.append(st)
    return _dedupe(rows)


# ==========================================================================
# n1645 Il Torchio (Frascati, leggimenu page): the wine tab lists
# 'wine di producer' / '€ 24' / '.00' under bianchi / rosati / rossi /
# bollicine; it ends at 'Allergeni'. The food tabs and the detail pop-ups
# that follow are not read.
# ==========================================================================
def b22_torchio(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    rows, section, started, i = [], None, False, 0
    for k, st in enumerate(lines):
        if st == "la carta dei vini" and k > 0:
            started = True
        if started and st in ("bianchi", "rosati", "rossi", "bollicine"):
            i = k
            break
    while i < len(lines):
        st = lines[i]
        if st in ("bianchi", "rosati", "rossi", "bollicine"):
            section = _sec_head(st)
        elif re.match(r"(?i)allergeni|birr", st):
            break
        elif section and i + 1 < len(lines) and re.fullmatch(r"€\s?\d{1,4}", lines[i + 1]):
            m = re.match(r"^(.+?)\s+(?:di|de)\s+(.+)$", st)
            wine, prod = (m.group(1), m.group(2)) if m else (st, None)
            small = {"di", "de", "del", "della", "la", "le", "e", "d", "dei"}
            tc = lambda t: " ".join(w if w in small and j else w[:1].upper() + w[1:]  # noqa: E731
                                    for j, w in enumerate(t.split()))
            wine, prod = tc(wine), tc(re.sub(r"^azienda agricola\s+", "", prod)) if prod else None
            price = float(re.sub(r"\D", "", lines[i + 1]))
            rows.append(_mk(venue_id, section, wine, prod, f"{st} | {lines[i + 1]}", price))
            i += 2
            continue
        i += 1
    return _dedupe(rows)


WHITE_GRAPES = re.compile(r"(?i)chardonn?ay|riesling|s[eé]millon|sauvignon\b|vermentino|malvasia|falanghina|garganega|"
                          r"grechetto|bellone|arneis|cortese|verdicchio|pecorino|passerina|"
                          r"glera|moscato|greco|fiano|trebbiano|pinot grigio|gewurz|ribolla")


# ==========================================================================
# n1537 Da Noantri al 41: 'WINE NAME' / '"Producer (place)"' / 'Uvaggio:
# grapes', no prices. 'Vini esteri' mixes colours: white grapes make it
# Bianchi, otherwise Rossi.
# ==========================================================================
def b22_danoantri(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _html_lines(raw)
    rows, section, started = [], "", False
    for i, st in enumerate(lines):
        if st == "Carta dei Vini Italiani":
            started = True
            continue
        if not started:
            continue
        if st.startswith("Scarica"):
            break
        if re.match(r"(?i)^(bollicine|vini \w+|ros[èeé])$", st):
            section = "esteri" if "esteri" in st else _sec_head(st)
            continue
        if st.startswith("Uvaggio") and i >= 2 and lines[i - 1].startswith('"'):
            grapes = st.split(":", 1)[1].strip()
            prod = re.sub(r"\s*\(.*$", "", lines[i - 1].strip('"').rstrip(')"'))
            sec = section
            if section == "esteri":
                sec = "Bianchi" if WHITE_GRAPES.match(grapes) else "Rossi"
            rows.append(_mk(venue_id, sec, _cap(lines[i - 2]), prod, f"{lines[i - 2]} | {lines[i - 1]} | {st}", None,
                            grapes=grapes))
    return _dedupe(rows)


def _br_lines(raw: bytes) -> list[str]:
    """Lines as the browser shows them: <br> and block ends break, inline spans join."""
    soup = _soup(raw)
    for t in soup(["script", "style", "noscript"]):
        t.decompose()
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for el in soup.find_all(["p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "div", "tr", "section"]):
        el.append("\n")
        el.insert(0, "\n")
    return [clean_space(l) for l in soup.get_text("").splitlines() if clean_space(l)]


REGION_LINE = re.compile(r"(?i)^(?:valle d’aosta|piemonte|veneto|alto adige|trentino(?: alto adige)?|lombardia|friuli|"
                         r"marche|umbria|abruzzo|lazio|campania|sicilia|sardegna|toscana|puglia|calabria|basilicata|"
                         r"liguria|molise|emilia(?: romagna)?|francia|spagna|germania|austria|portogallo|usa|cile|"
                         r"argentina|australia|nuova zelanda|champagne)$")


def _tail_known(texts: list[str]) -> set[str]:
    """Producer tails repeated in a list ('… Manincor' x3, '… Casale del Giglio' x3)."""
    from collections import Counter
    c: Counter = Counter()
    for t in texts:
        toks = t.split()
        for n in range(1, min(5, len(toks) - 1) + 1):
            c[" ".join(toks[-n:])] += 1
    return {k for k, v in c.items() if v >= 2 and not re.fullmatch(r"(?i)(?:doc|docg|igt|brut|rosè|rosso|bianco|"
                                                                     r"riserva|chardonnay|sauvignon|.{1,3})", k)}


TAIL_PART = {"di", "e", "del", "della", "dal", "dei", "de", "al", "la", "le"}
TAIL_LEAD = {"La", "Le", "Il", "Lo", "I", "Poderi", "Tenuta", "Castello", "Villa", "Cantina", "Marchesi", "Vie",
             "Aldo", "Paolo", "Biondi", "Campo", "Incisa", "Lis", "Delas"}


def _split_tail(t: str, known: set[str]) -> tuple[str, str | None]:
    toks = t.split()
    wine, prod = None, None
    for n in range(min(5, len(toks) - 1), 0, -1):
        tail = " ".join(toks[-n:])
        if tail in known and toks[-n] not in TAIL_PART and toks[-n - 1] not in TAIL_PART:
            wine, prod = " ".join(toks[:-n]), tail
            break
    if prod is None:
        wine, prod = _tail_producer(t)
    if not prod:
        return t, None
    w, p_ = wine.split(), prod.split()
    while w and (p_[0] in TAIL_PART or w[-1] in TAIL_PART or w[-1] in TAIL_LEAD):
        p_.insert(0, w.pop())
    if not w:
        return t, None
    return " ".join(w), " ".join(p_)


# ==========================================================================
# n1547 Il Vero Alfredo: one wine per line, 'Wine Producer' run together
# (Paolo's note); region lines between them. The producer is split off by
# tails repeated in the list, else region_centro_sud._tail_producer. The
# 'Mescita – Just Glass' block is skipped; magnums get 1500 ml.
# ==========================================================================
def b22_veroalfredo(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _br_lines(raw)
    i0 = next((k for k, l in enumerate(lines) if l.startswith("Sparkling wines")), None)
    if i0 is None:
        return []
    body, section, fmt = [], "Bollicine", 750
    for st in lines[i0 + 1:]:
        if st.startswith("Savour") or len(st) > 90:
            break
        if re.match(r"(?i)^(white|red|ros[ée]) wines?$", st):
            section = _sec_head(st) or {"w": "Bianchi", "r": "Rossi"}.get(st[0].lower(), "Rosati")
            continue
        if re.match(r"(?i)^magnum", st):
            fmt = 1500
            continue
        if REGION_LINE.match(st) or st.startswith("("):
            continue
        body.append((section, fmt, st.rstrip(" ”\"")))
    known = _tail_known([b[2] for b in body])
    rows = []
    for section, fmt, st in body:
        wine, prod = _split_tail(st, known)
        if section == "Bollicine" and re.match(r"(?i)champagne\b", wine) and not prod:
            wine, prod = st, None
        rows.append(_mk(venue_id, section, wine, prod, st, None, fmt=fmt))
    return _dedupe(rows)


# ==========================================================================
# n1528 Jim's – Singer Palace: 'Wine Producer DOC, Region   55,00' + a
# grapes line. The by-the-glass pages (up to 'VINI DEL LAZIO') and the
# small bottles at the end are skipped; dessert wines take the bottle
# price (the last column).
# ==========================================================================
def b22_jims_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    text = _pdf_text(raw)
    lines = text.splitlines()
    rows, section, on, last = [], "", False, None
    denom = re.compile(r"\s+\b(?:DOCG|DOC|IGT|IGP|AOC|DO|D\.O\.C\.G?\.?|I\.G\.T\.?)\b")
    for raw_l in lines:
        st = clean_space(raw_l)
        if not st:
            continue
        if re.search(r"VINI DEL LAZIO", st):
            on = True
        if re.search(r"MEZZE BOTTIGLIE|SMALL BOTTLES|WINES BY THE GLASS|ALLA MESCITA", st):
            on = False
        if not on:
            continue
        if _upper(st) or re.fullmatch(r"(?i)(?:vini \w+|spumanti|champagne|sparkling|white wine|red wine|ros[ée] wine)",
                                      st):
            section = _sec_head(st) or ("Dolci" if "DESSERT" in st else section)
            continue
        if re.match(r"(?i)vini bio", st):
            section = "mixed"
            continue
        m = re.search(r"\s(\d{1,4},\d{2})(?:\s+(\d{1,4},\d{2}))?$", st)
        if not m:
            if last is not None and re.search(r"\d\s?%$", st):
                last.grapes = re.sub(r"\s*-?\s*[\d.,]+\s?%$", "", st) or None
                if section == "mixed":
                    last.section = "Bianchi" if WHITE_GRAPES.match(last.grapes or "") else "Rossi"
            continue
        body = re.sub(r"\b(AOC|DOCG|DOC|IGT|IGP)(?=[A-Z][a-z])", r"\1 ", st[:m.start()].strip())
        price = _price(m.group(2) or m.group(1))
        parts = [p.strip() for p in body.split(",")]
        region = parts[-1] if len(parts) > 1 else None
        if len(parts) >= 3 and not REGION_LINE.match(parts[-2]):
            wine, prod = ", ".join(parts[:-2]), denom.sub("", parts[-2]).strip()
        else:
            dm = denom.search(parts[0])
            after = parts[0][dm.end():].strip() if dm else ""
            if after and REGION_LINE.match(after):
                region, parts[0], after = after, parts[0][:dm.start()], ""
            hm = re.match(r"(?i)^((?:Charles|Louis|Perrier|Dom|Veuve|Moët|Taittinger|Bollinger|Krug|Ruinart|Billecart)"
                          r"(?:\s+(?:Heidsieck|Roederer|Jouët|Perignon|Clicquot|Chandon|Salmon))?)\s+(.+)$", parts[0])
            bm = re.search(r"\b(Bellavista|Ferrari|Ca’ del Bosco|Ca' del Bosco)\b", parts[0])
            if hm and section in ("Champagne", "Bollicine"):
                prod, wine = hm.group(1), hm.group(2)
            elif bm:
                prod, wine = bm.group(1), denom.sub("", parts[0].replace(bm.group(1), " "))
            elif after and after[0].isupper() and not REGION_LINE.match(after):
                sup = re.match(r"^((?:Superiore|Classico|Riserva)\s+)+", after)
                lead = sup.group(0) if sup else ""
                wine, prod = parts[0][:dm.start()] + " " + lead, after[len(lead):]
            else:
                wine, prod = _tail_producer(denom.sub("", parts[0]).strip())
        gm = re.match(r"^(Gialla|Grigio|Nero|Bianco|Rosa|Noir|Blanc)\s+(.+)$", prod or "")
        if gm:
            wine, prod = f"{wine} {gm.group(1)}", gm.group(2)
        r = _mk(venue_id, section, denom.sub("", wine), prod, st, price, region=region)
        if r:
            rows.append(r)
            last = r
    return _dedupe(rows)


BAC_STYLE = re.compile(r"(?i)\b(?:brut|extra|nature|blanc|noirs?|cru|mill[ée]sim|doc|docg|igt|igp|aoc|riserva|metodo|"
                       r"franciacorta|trento|champagne|ros[ée]|rosso|bianco|cuv[ée]e|dosaggio|sat[èe]n|magnum|vino|"
                       r"vin|trocken|sp[äa]tlese|kabinett|grand|premier|1er|vieilles|superiore|classico|langhe|barolo)\b"
                       r"|[“”\"]|\d")
BAC_GRAPE = re.compile(r"(?i)pinot|chardonnay|meunier|sangiovese|nebbiolo|riesling|grenache|syrah|merlot|cabernet|"
                       r"montepulciano|frappato|grillo|garganega|fiano|greco|aglianico|mencía|garnacha|vermentino|"
                       r"malvasia|trebbiano|nerello|barbera|carignan|gamay|chenin|sauvignon|savagnin|cesanese|"
                       r"corvina|teroldego|lagrein|schiava|ribolla|friulano|verdicchio|timorasso|cortese|arneis|"
                       r"godello|palomino|alicante|grecanico|mennella|uvaggio|blend|vin rouge|semillon|moscato")


# ==========================================================================
# n1526 Baccano: pdftotext -layout. Page titles at the margin (CHAMPAGNE...,
# IL METODO CLASSICO, VINI ROSA, VINI BIANCHI ..., IL RIESLING, VINI
# ROSSI ...); region/place lines are centred; producer lines 'Producer
# Place (XX)' start at the margin (some producers are only a logo: those
# wines keep no producer); wine lines end with the price (no € sign, '2.000'
# = 2000), a wrapped first line or a lone vintage may precede them; the
# grapes line follows.
# ==========================================================================
def b22_baccano_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    text = _pdf_text(raw).replace("\f", "\n")
    rows, section, prod, pend, last = [], "", None, [], None
    for line in text.splitlines():
        if not line.strip():
            continue
        st = clean_space(line)
        indent = len(line) - len(line.lstrip())
        if indent == 0 and st.upper() == st and re.search(r"[A-Z]{3}", st):
            if st.startswith(("LA SELEZIONE", "TUTTI I")):
                continue
            section = "Bollicine" if re.search(r"CHAMPAGNE|METODO CLASSICO", st) else \
                "Rosati" if "ROSA" in st else "Bianchi" if re.search(r"BIANCHI|RIESLING", st) else \
                "Rossi" if "ROSSI" in st else section
            prod, pend, last = None, [], None
            continue
        if not section:
            continue
        m = re.search(r"\s{2,}(\d{1,2}\.\d{3}|\d{2,4})$", line.rstrip())
        if m and indent < 30:
            body = clean_space(" ".join(pend + [line[:m.start()].strip()]))
            pend = []
            vin = None
            vm = re.fullmatch(r"(.*?)\s*\b(\d{2})$", body)
            if vm and not YEAR_RX.search(body) and len(vm.group(2)) == 2 and last is not None:
                vin = 2000 + int(vm.group(2))           # 'PN AYC' / '18' (pdftotext puts the year alone)
                body = vm.group(1)
            if not body:
                continue
            fmt = 1500 if re.search(r"(?i)magnum", body) else None
            body = re.sub(r"\s+Mill[ée]sime(?=\s+\d{4}\b|$)", "", body)
            r = _mk(venue_id, section, body, prod, f"{prod} | {body} | {m.group(1)}", float(m.group(1).replace(".", "")),
                    vintage=vin, fmt=fmt)
            if r:
                rows.append(r)
                last = r
            continue
        if re.fullmatch(r"\d{1,3}", st):
            if indent > 30:
                continue                                # page number
            pend.append(st)
            continue
        if len(st) > 70 or re.search(r"[,.]$", st) and not BAC_GRAPE.search(st):
            continue                                    # the house blurb on the Bollinger page
        if last is not None and not pend and BAC_GRAPE.search(st) and \
                not re.search(r"(?i)[“”\"\d]|\b(?:brut|extra|doc|docg|igt|igp|aoc|cru|riserva)\b", st):
            last.grapes = st
            last = None
            continue
        if indent >= 8:
            if not pend:
                prod = None                             # centred region/place under a logo
            continue
        if BAC_STYLE.search(re.sub(r"\([A-Z]{2}\)", "", st)) and not re.search(r"\([A-Z]{2}\)", st):
            pend.append(st)                             # first line of a wrapped wine name
            continue
        has_prov = re.search(r"\([A-Z]{2}\)", st)
        h = re.sub(r"\s*\([A-Z]{2}\).*$|\s+–\s+.*$|,.*$", "", st)
        toks = h.split()
        if has_prov or section == "Bollicine":
            if section == "Bollicine" and re.search(r"(?i)\s(?:le mesnil sur oger|\S+ sur \S+)$", h):
                h = re.sub(r"(?i)\s(?:le mesnil sur oger|\S+ sur \S+)$", "", h)
                toks = h.split() + ["x"]
            if len(toks) > 1:
                toks.pop()                              # the village before '(BS)'
                while len(toks) > 1 and (toks[-1][:1].islower() or toks[-1] in ("di", "d’", "del", "sul")):
                    toks.pop()
                    if len(toks) > 1:
                        toks.pop()
        prod = " ".join(toks) or None
        pend, last = [], None
    return _dedupe(rows)


# ==========================================================================
# Shops (Paolo: no gift boxes / 'confezioni'; for Gadi no large formats;
# for Orologio no spirits). Generic Woo / PrestaShop importers + a filter.
# ==========================================================================
BOX_RX = re.compile(r"(?i)\b(?:confezion\w*|cassett\w*|cofanett\w*|astucci\w*|box|gift|regalo|kit|"
                    r"degustazione|selezione di \d|\d+\s*(?:bottiglie|bt\.?|pz\.?)\b|x\s?[2-9]\b|[2-9]\s?x\s?\d)")
SPIRIT_RX = re.compile(r"(?i)\b(?:grappa|whisk[e]?y|rum|gin|vodka|cognac|armagnac|brandy|amaro|liquore|"
                       r"limoncello|distillat\w*|calvados|tequila|mezcal|sake|birra|vermouth)\b")


def _shop_filter(rows: list[WineRow], big: bool) -> list[WineRow]:
    out = []
    for r in rows:
        name = f"{r.wine} {r.raw or ''}"
        if BOX_RX.search(name) or SPIRIT_RX.search(r.wine or ""):
            continue
        if not big and (r.format_ml or 750) > 750:
            continue
        out.append(r)
    return out


SHOP_LEAD = {"San", "Santa", "Sant'", "Col", "Produttori", "Cantina", "Cantine", "Fattoria", "Podere", "Tenute",
             "Tenuta", "Ca'", "Villa", "Castello", "Poggio", "Marchesi", "Conte", "Conti", "Famiglia"}


def _learn_producers(rows: list[WineRow]) -> list[WineRow]:
    """Shop names 'Wine Producer 2019' without a producer field: the producer is the
    shortest tail shared by several different wines (Gadi: '… Grattamacco'), grown
    while the longer tail is shared by exactly the same wines ('Abbazia di Novacella')."""
    from collections import Counter
    junk = re.compile(r"(?i)\s*\b0[,.]\d{2,3}\s*(?:lt|l|cl)\.?\s*(?:mezza)?\b.*$|\bmagnum\b.*$")
    bare = [clean_space(junk.sub("", YEAR_RX.sub(" ", r.wine))) for r in rows]
    names = {b_ for b_, r in zip(bare, rows) if not r.producer}
    cnt: Counter = Counter()
    for t in names:
        toks = t.split()
        for n in range(1, min(5, len(toks) - 1) + 1):
            cnt[" ".join(toks[-n:])] += 1
    stop = re.compile(r"(?i)^(?:riserva|superiore|classico|brut|dry|rosso|bianco|rosato|ros[èé]|docg?|igt|igp|nature|"
                      r"zero|dos[ée]|blancs|noirs|millesimato|mill[ée]sime|annata|selezione|vigna|cru|\d+.*)$")
    for b_, r in zip(bare, rows):
        if r.producer:
            continue
        toks = b_.split()
        n = 1
        while n < len(toks) and (cnt[" ".join(toks[-n:])] < 2 or stop.match(toks[-n]) or toks[-n] in TAIL_PART):
            n += 1
            if n > 3:
                break
        if n > 3 or n >= len(toks) or cnt[" ".join(toks[-n:])] < 2:
            continue
        while n + 1 < len(toks) and cnt[" ".join(toks[-n - 1:])] == cnt[" ".join(toks[-n:])]:
            n += 1
        while n + 1 < len(toks) and (toks[-n - 1] in TAIL_PART or toks[-n - 1] in TAIL_LEAD or
                                     toks[-n - 1] in SHOP_LEAD or toks[-n][:1].islower()):
            n += 1
        r.producer = " ".join(toks[-n:])
        y = f" {r.vintage}" if isinstance(r.vintage, int) else ""
        r.wine = clean_space(" ".join(toks[:-n])) + y
    return rows


def b22_presta_nobig(venue_id: str, raw: bytes) -> list[WineRow]:
    from .region_piemonte import prestashop_smart
    return _learn_producers(_shop_filter(prestashop_smart(venue_id, raw), big=False))


def b22_woo_nobox(venue_id: str, raw: bytes) -> list[WineRow]:
    from .region_piemonte import woo_smart
    return _learn_producers(_shop_filter(woo_smart(venue_id, raw), big=True))


REGION_IMPORTERS = {
    "b22_maccheroni": b22_maccheroni,
    "b22_santopalato_pdf": b22_santopalato_pdf,
    "b22_coppelle_pdf": b22_coppelle_pdf,
    "b22_martini_pdf": b22_martini_pdf,
    "b22_crab_pdf": b22_crab_pdf,
    "b22_tribune_pdf": b22_tribune_pdf,
    "b22_giano_pdf": b22_giano_pdf,
    "b22_aquavescine_pdf": b22_aquavescine_pdf,
    "b22_palazzina_pdf": b22_palazzina_pdf,
    "b22_jero_pdf": b22_jero_pdf,
    "b22_appuntamento_pdf": b22_appuntamento_pdf,
    "b22_marchese_pdf": b22_marchese_pdf,
    "b22_vecchiaroma_pdf": b22_vecchiaroma_pdf,
    "b22_piperno_pdf": b22_piperno_pdf,
    "b22_seu_pdf": b22_seu_pdf,
    "b22_bottegatredici": b22_bottegatredici,
    "b22_gabbiano": b22_gabbiano,
    "b22_damassi": b22_damassi,
    "b22_vladimiro": b22_vladimiro,
    "b22_modo": b22_modo,
    "b22_royalart": b22_royalart,
    "b22_sporting": b22_sporting,
    "b22_tarbert": b22_tarbert,
    "b22_eugenio": b22_eugenio,
    "b22_villetta": b22_villetta,
    "b22_torchio": b22_torchio,
    "b22_danoantri": b22_danoantri,
    "b22_veroalfredo": b22_veroalfredo,
    "b22_jims_pdf": b22_jims_pdf,
    "b22_baccano_pdf": b22_baccano_pdf,
    "b22_presta_nobig": b22_presta_nobig,
    "b22_woo_nobox": b22_woo_nobox,
}
REGION_FETCHERS: dict = {}
