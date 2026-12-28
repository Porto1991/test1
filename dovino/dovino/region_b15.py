"""Importers for batch 15 of Paolo's new venues (Padova and province, Colli Euganei).

Sources are in sources_b15.json (ids ``n<census>_<slug>``). Every importer has
the usual signature ``fn(venue_id, raw) -> list[WineRow]`` and is registered
under a ``b15_`` name. Fetchers (``fn(list_url) -> bytes``) go through
``shops._get`` (robots.txt checked, 401/403/429 -> Blocked) and wait
>= 1.5 s between requests (``roma._sleep_for``).
"""
from __future__ import annotations

import json
import re
import subprocess
import tempfile

import requests

from .model import WineRow
from .producers import guess as _guess_producer
from .roma import FIRST_NAMES, _k, _sleep_for
from .shops import (_format, _get, _is_not_wine, _row, _section_from_words, _soup, _split_title_producer,
                    _split_urls, _pdf_text, shopify, woo_store)
from .textutil import clean_space, find_vintage, parse_price

YEAR = r"(?:19[4-9]\d|20[0-3]\d)"
YEAR_RX = re.compile(rf"(?<![\d'’])(?:{YEAR})(?!\d)")
MAGNUM_RX = re.compile(r"\bmagnum\b|\(mg\)|\bmg\b|\b1[.,]5\s*l(?:t|itri)?\b|\b150\s*cl\b|\b1500\s*ml\b", re.I)
BIG_RX = re.compile(r"\b(?:jeroboam|mathusalem|salmanazar|balthazar|nabuchodonosor|rehoboam|matusalem)\b|"
                    r"\b(?:3|4[.,]5|5|6|9|12|15)\s*(?:l|lt|litri)\b", re.I)
HALF_RX = re.compile(r"\b0?[.,]375\b|\b37[.,]5\s*cl\b|\b375\s*ml\b|\bmezza\b|\bdemi\b|\b0[.,]5\s*l", re.I)


def _tidy(s: str | None) -> str:
    return clean_space(re.sub(r"^[\s,;:–—\-|·•*/]+|[\s,;:–—\-|·•*/]+$", "", s or ""))


def _no_year(s: str) -> str:
    s = re.sub(rf"(?<!\d)({YEAR})(?:\s*/\s*(?:\d{{4}}|\d{{2}}))+(?!\d)", r"\1", s)
    s = YEAR_RX.sub(" ", s)
    s = re.sub(r"\(\s*\)|\s+-\s+(?=-|$)", " ", s)
    return _tidy(re.sub(r"\s+([,)])", r"\1", clean_space(s)))


def _title_case(s: str) -> str:
    """'CANTINE TRAMIN' -> 'Cantine Tramin' (only for all-caps strings)."""
    if not s or s != s.upper():
        return s
    out = []
    for w in s.split():
        out.append(w if re.fullmatch(r"[IVX]{1,4}|DOCG?|IGT|IGP|AOC|DOP|[A-Z]\.|(?:[A-Z]\.){2,}", w) else
                   re.sub(r"(^|[\-'’“\"(])(\w)", lambda m: m.group(1) + m.group(2).upper(), w.lower()))
    return " ".join(out)


def _pget(url: str, s: requests.Session) -> requests.Response:
    _sleep_for(url)
    r = _get(url, s)
    r.raise_for_status()
    return r


def _pages_fetch(list_url: str) -> bytes:
    """Several HTML pages joined: JSON list of {url, html}."""
    s = requests.Session()
    out = []
    for i, u in enumerate(_split_urls(list_url)):
        r = _pget(u, s) if i else _get(u, s)
        r.raise_for_status()
        out.append({"url": u, "html": r.content.decode("utf-8", errors="replace")})
    return json.dumps(out, ensure_ascii=False).encode()


def _pages(raw: bytes) -> list[tuple[str, str]]:
    t = raw.lstrip()
    if t.startswith(b"["):
        return [(p["url"], p["html"]) for p in json.loads(raw)]
    return [("", raw.decode("utf-8", errors="replace"))]


def _drop_dup_big(rows: list[WineRow]) -> list[WineRow]:
    """Drop magnums / big formats when the same wine is also listed in 75 cl."""
    std = {(r.wine.lower(), (r.producer or "").lower()) for r in rows if r.format_ml == 750}
    return [r for r in rows if r.format_ml <= 750 or (r.wine.lower(), (r.producer or "").lower()) not in std]


# ==========================================================================
# 646 Enoteca La Moscheta (Girovino, WooCommerce): 'Producer, Wine 2021, 750 ml'
# ==========================================================================
def b15_girovino(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    for r in woo_store(venue_id, raw):
        w = re.sub(r",?\s*\d{2,4}\s*ml\b", " ", r.wine, flags=re.I)
        w = _no_year(w)
        if not w:
            continue
        r.wine = w
        rows.append(r)
    return rows


# ==========================================================================
# 647 HTShop (Shopify): 'Brunello di Montalcino 2018 Poggio Antico', vendor = producer
# ==========================================================================
PACK_WORDS = re.compile(r"\(?\b(?:astucciat[oa]|con astuccio|in astuccio|cassa legno|cassetta di legno|"
                        r"casetta di legno|in legno|box)\b\)?", re.I)
CONF_RX = re.compile(r"\b(?:confezione|cofanetto|kit|selezione|\d+\s*bottiglie|bott\.)\b|\bx\s*\d\b|\b\d\s*x\b", re.I)


def _strip_vendor(title: str, vendor: str) -> str:
    """Remove the vendor's words from the title (any order, case-insensitive) when most of them are there."""
    vw = [w for w in re.split(r"[\s\-]+", vendor) if len(w) > 1]
    if not vw:
        return title
    norm = lambda w: re.sub(r"[^a-z0-9]", "", w.lower().replace("’", "'"))
    vset = {norm(w) for w in vw}
    parts = DASH_PARTS.split(title)
    # a dash part made of vendor words only -> drop it
    if len(parts) > 1:
        keep = []
        for p in parts:
            toks = [norm(t) for t in p.split() if norm(t)]
            if toks and sum(t in vset or t in ("di", "la", "il", "le", "de") for t in toks) >= max(1, len(toks) - 1) \
                    and any(t in vset for t in toks):
                continue
            keep.append(p)
        if keep and len(keep) < len(parts):
            return " - ".join(keep)
    toks = title.split()
    hit = [i for i, t in enumerate(toks) if norm(t) in vset]
    if not hit or len({norm(toks[i]) for i in hit}) < max(1, len(vset) - 1):
        return title
    # remove a contiguous run of vendor words (at the start or the end preferred)
    i0, i1 = hit[0], hit[-1]
    if i1 - i0 + 1 <= len(hit) + 1:
        rest = toks[:i0] + toks[i1 + 1:]
        if rest:
            return " ".join(rest)
    return title


DASH_PARTS = re.compile(r"\s+[-–]\s+")


def b15_htshop(venue_id: str, raw: bytes) -> list[WineRow]:
    prods = {clean_space(p["title"]): p for p in json.loads(raw)["products"]}
    rows = []
    for r in shopify(venue_id, raw):
        title = r.raw.split(" | ")[0]
        p = prods.get(title) or {}
        if CONF_RX.search(title):
            continue
        vendor = clean_space(p.get("vendor") or "")
        w = PACK_WORDS.sub(" ", title)
        w = re.sub(r"\bmagnum\b", " ", w, flags=re.I)
        if vendor:
            w = _strip_vendor(w, vendor)
            r.producer = _title_case(vendor)
        w = _no_year(w)
        if not w:
            continue
        if MAGNUM_RX.search(title):
            r.format_ml = 1500
        r.wine = w
        tags = " ".join(p.get("tags") or [])
        for k, sec in (("hc-col-champagne", "Champagne"), ("hc-col-spumanti", "Bollicine"),
                       ("hc-col-vini-rosati", "Rosati"), ("hc-col-vini-bianchi", "Bianchi"),
                       ("hc-col-vini-rossi", "Rossi"), ("dolci", "Dolci"), ("passit", "Dolci")):
            if k in tags:
                r.section = sec
                break
        rows.append(r)
    return _drop_dup_big(rows)


# ==========================================================================
# 659 Ginovino (Shopify, vendor = shop): 'Producer - Wine 2019'; only bottles in stock
# ==========================================================================
def b15_ginovino(venue_id: str, raw: bytes) -> list[WineRow]:
    d = json.loads(raw)
    rows = []
    for p in d["products"]:
        title = clean_space(p["title"])
        vs = p.get("variants") or []
        if not any(v.get("available") for v in vs):
            continue
        if _is_not_wine(title) or re.search(r"\bbott\b|\bbottiglie\b|grappa|whisky|\bgin\b|cider", title, re.I):
            continue
        parts = [x.strip() for x in re.split(r"\s+-\s*|\s*-\s+", title) if x.strip()]
        if len(parts) < 2:
            continue
        prod, rest = parts[0], [x for x in parts[1:] if not re.fullmatch(rf"{YEAR}|négociant", x, re.I)]
        if re.fullmatch(r"libano", rest[-1] if rest else "", re.I) or re.match(r"(?i)chateau|domaine", prod) and \
                find_vintage(prod) and len(rest) == 1:
            pass
        wine = " - ".join(rest) if rest else ""
        if find_vintage(prod) and not wine:
            continue
        if re.fullmatch(r"(?i)blanc de noirs", prod):         # 'Blanc de noirs - Justin Maillard'
            prod, wine = wine, prod
        if re.fullmatch(r"(?i)libano", wine):                  # 'Chateau Musar 2014 - Libano'
            wine = "Rouge"
        vsrc = title
        fmt = 1500 if re.search(r"\b(?:MG|magnum)\b", title, re.I) else 750
        wine = _no_year(re.sub(r"\b(?:MG|magnum)\b", " ", wine, flags=re.I))
        prod = _no_year(prod)
        if not wine or not prod:
            continue
        price = parse_price(vs[0].get("price") or "") or None
        rows.append(_row(venue_id, _section_from_words(title), wine, prod, title, price=price,
                         vintage_src=vsrc, fmt=fmt))
    return rows


# ==========================================================================
# 667 Enoteche Piave (Shopify): 'PRODUCER Wine Denomination', vendor = producer
# ==========================================================================
PIAVE_SKIP_TYPES = re.compile(r"birra|superalcolic|distillat|liquor|grappa|gastronom|olio|access|regal|analcol", re.I)


def b15_piave(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    for p in json.loads(raw)["products"]:
        title = clean_space(p["title"])
        ptype = p.get("type") or ""
        tags = [t.lower() for t in (p.get("tags") or [])]
        tagtxt = " ".join(tags)
        if PIAVE_SKIP_TYPES.search(ptype) or re.search(r"distillati|liquori|birr|whisky|grapp|gastronom", tagtxt):
            continue
        if ptype.upper() != "VINO" and not re.search(r"vino |bollicine|champagne|liquoroso|passito", tagtxt + " "):
            continue
        if _is_not_wine(title):
            continue
        vendor = clean_space(p.get("vendor") or "")
        # producer = leading upper-case run of the title
        toks = title.split()
        i = 0
        while i < len(toks) and re.fullmatch(r"[A-ZÀ-Ý0-9'’&.\-]+", toks[i]) and not re.fullmatch(YEAR, toks[i]) \
                and not re.fullmatch(r"DOCG?|IGT|AOC|IGP|DOP", toks[i]):
            i += 1
        lead = " ".join(toks[:i])
        rest = " ".join(toks[i:])
        if not rest:
            continue
        prod = vendor or _title_case(lead)
        if vendor and re.search(r"azienda agricola|societ|soc\.|s\.r\.l|srl\b|s\.a\.s", vendor, re.I):
            prod = _title_case(lead) if lead else vendor
        if not prod:
            continue
        # a quoted 4-digit number is a name ('1961'), not a vintage
        vsrc = re.sub(r"['’\"“”]\d{4}['’\"“”]", " ", title)
        wine = _no_year(re.sub(r"['’\"“”](\d{4})['’\"“”]", r"'\1'", rest)) if not find_vintage(vsrc) else \
            _no_year(rest)
        wine = re.sub(r"(\w)(DOCG?|IGT|Superiore|Vintage|Valdobbiadene|Verona|Franciacorta)\b", r"\1 \2", wine)
        wine = re.sub(r"\b0?[,.]\d{2,3}\s*Lt\b|\b(?:magnum|jeroboam|mathusalem|con astuccio|astucciat[oa]|"
                      r"in cassetta(?: di)?(?: legno)?|cassetta legno)\b", " ", wine, flags=re.I)
        wine = clean_space(wine)
        if not wine:
            continue
        sec = ("Champagne" if "champagne" in tags else "Bollicine" if "bollicine" in tags else
               "Rosati" if "vino rosato" in tags else "Dolci" if re.search(r"dessert|liquoroso|passito", tagtxt) else
               "Bianchi" if "vino bianco" in tags else "Rossi" if "vino rosso" in tags else _section_from_words(title))
        vs = p.get("variants") or [{}]
        price = parse_price(vs[0].get("price") or "") or None
        rows.append(_row(venue_id, sec, wine, prod, title, price=price, vintage_src=vsrc, fmt_src=title))
    return rows


# ==========================================================================
# 655 Vecchio Falconiere (Gatsby + Prismic): /page-data/wines/<section>/page-data.json
# ==========================================================================
FALCO_PAGES = ("vini-spumanti", "white-wines", "vini-rose", "red-wines", "vini-dessert")


def b15_falconiere_fetch(list_url: str) -> bytes:
    base = re.match(r"https?://[^/]+", list_url).group(0)
    s = requests.Session()
    out = []
    for i, p in enumerate(FALCO_PAGES):
        u = f"{base}/page-data/wines/{p}/page-data.json"
        r = _pget(u, s) if i else _get(u, s)
        r.raise_for_status()
        out.append({"page": p, "data": r.json()})
    return json.dumps(out, ensure_ascii=False).encode()


def b15_falconiere(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    for page in json.loads(raw):
        d = page["data"]["result"]["data"]["prismicWinesection"]["data"]
        top = (d.get("title") or {}).get("text") or page["page"]
        for s in d.get("sections") or []:
            docs = ((s or {}).get("section") or {}).get("document") or []
            for doc in docs:
                sub = (doc.get("data") or {}).get("title") or ""
                for x in (doc.get("data") or {}).get("dishes") or []:
                    name = clean_space(re.sub(r"^\s*\[[^\]]*\]\s*", "", x.get("dish_name") or ""))
                    if not name or MAGNUM_RX.search(name) or BIG_RX.search(name):
                        continue
                    parts = re.split(r"\s*-\s+|\s+-\s*|\s+–\s+", name)
                    if len(parts) < 2:
                        continue
                    prod = parts[-1].strip()
                    if prod.count('"') == 1:
                        prod = clean_space(prod.replace('"', ''))
                    wine = _no_year(" - ".join(parts[:-1]))
                    wine = re.sub(r"\(\s*naturale\s*\)", "", wine, flags=re.I).strip()
                    price = parse_price(x.get("dish_price") or "")
                    if not wine or not price:
                        continue
                    rows.append(_row(venue_id, _section_from_words(top + " " + sub), wine, prod,
                                     f"{sub} | {name} | {x.get('dish_price')}", price=price, vintage_src=name,
                                     grapes=clean_space(x.get("dish_description") or "") or None))
    return rows


# ==========================================================================
# Text-line helpers for small restaurant pages
# ==========================================================================
EURO_LINE = re.compile(r"^(?:€\s*)?(\d{1,4}(?:[.,]\d{1,2})?)\s*(?:€|eur|euro)?\s*$", re.I)


def _lines(html: str, root_sel: str | None = None) -> list[str]:
    soup = _soup(html)
    for t in soup(["script", "style", "noscript", "svg", "header", "footer", "nav"]):
        t.decompose()
    root = soup.select_one(root_sel) if root_sel else None
    txt = (root or soup).get_text("\n")
    return [clean_space(x.replace("\xa0", " ")) for x in txt.splitlines() if clean_space(x.replace("\xa0", " "))]


def _euro(s: str) -> float | None:
    m = EURO_LINE.match(s.strip())
    return parse_price(m.group(1)) if m else None


# ==========================================================================
# 657 Enoteca dei Tadi: 'Wine' / '(Cantina: Producer)' / glass or '—-' / '€ bottle'
# ==========================================================================
def b15_tadi(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    for url, html in _pages(raw):
        page = "Bianchi" if "bianch" in url else "Rossi"
        L = _lines(html)
        for i, ln in enumerate(L):
            m = re.match(r"^\(Cantina:\s*(.+)\)$", ln)
            if not m or i == 0:
                continue
            prod = re.sub(r"^di\s+", "Cantina di ", _tidy(re.sub(r"\s+[–-]\s+.*$", "", m.group(1))))
            name = L[i - 1]
            nxt = L[i + 1:i + 3]
            prices = [_euro(x) for x in nxt]
            bottle = prices[1] if len(prices) > 1 else None
            if bottle is None:
                continue
            glass = prices[0]
            wine = _no_year(re.sub(r"\banno\b", " ", name))
            sec = _section_from_words(name)
            if sec in ("Vini", "Rossi", "Bianchi") or (sec == "Bollicine" and page == "Rossi" and
                                                       not re.search(r"spumant|prosecco|brut", name, re.I)):
                sec = page if sec not in ("Bollicine",) or page == "Bianchi" else sec
            if re.search(r"lambrusco", name, re.I):
                sec = "Rossi"
            rows.append(_row(venue_id, sec, wine, prod, f"{name} | {m.group(1)} | {' '.join(nxt)}",
                             price=bottle, glass=glass, vintage_src=name))
    return rows


# ==========================================================================
# 658 Ai Porteghi Bistrot: 'Bottiglia <type>' sections; PRODUCER / (place) / wine / price / (grapes)
# ==========================================================================
def b15_porteghi(venue_id: str, raw: bytes) -> list[WineRow]:
    L = _lines(raw.decode("utf-8", errors="replace"))
    rows, sec, prod = [], None, None
    for i, ln in enumerate(L):
        if re.match(r"(?i)^bottiglia\s+", ln):
            sec = ln[10:].strip()
            continue
        if re.match(r"(?i)^(?:calice|birra|caff[eè]|acqu|bibite|distillat|amari|cocktail)", ln):
            sec = None
            continue
        if sec is None:
            continue
        if re.match(r"^\(.*\)$", ln) and i and not re.match(r"^\(", L[i - 1]) and L[i - 1] == L[i - 1].upper() \
                and re.search(r"[A-Z]", L[i - 1]) and not _euro(L[i - 1]):
            prod = _title_case(L[i - 1])
            continue
        price = _euro(ln)
        if price is None or i == 0 or not prod:
            continue
        name = L[i - 1]
        if re.match(r"^\(", name) or _euro(name):
            continue
        if re.search(r"dealcol|analcol|0[.,]0\b", name, re.I):
            continue
        fmt = _format(name)
        wine = _no_year(re.sub(r"\b\d{3,4}\s*ml\b", " ", name))
        grapes = L[i + 1].strip("() ") if i + 1 < len(L) and L[i + 1].startswith("(") else None
        s2 = "Bollicine Rosati" if sec.lower() == "bollicine rosati" else sec
        rows.append(_row(venue_id, s2, wine, prod, f"{sec} | {prod} | {name} | {ln}", price=price,
                         vintage_src=name, fmt=fmt, grapes=grapes))
    return rows


# ==========================================================================
# 660 Vicoli: bottle list after the 'Birre' block: 'Wine, Producer' / '€ price'
# ==========================================================================
VICOLI_SECS = {"champagne": "Champagne", "franciacorta": "Bollicine", "trento doc": "Bollicine",
               "prosecco": "Bollicine", "bianchi": "Bianchi", "rossi": "Rossi", "rosati": "Rosati",
               "bollicine": "Bollicine", "dolci": "Dolci", "passiti": "Dolci"}
SPARK_WORDS = re.compile(r"(?i)^(?:brut|extra brut|ros[eèé]|blanc de blancs?|saten|dosaggio zero|pas dos[eéè]|"
                         r"vintage|millesimato|cuv[eé]e|nature|grand cru|reserve|r[ée]serve)")


def b15_vicoli(venue_id: str, raw: bytes) -> list[WineRow]:
    L = _lines(raw.decode("utf-8", errors="replace"))
    try:
        start = max(i for i, x in enumerate(L) if x.lower() == "birre")
    except ValueError:
        return []
    rows, sec, seen = [], None, set()
    for i in range(start + 1, len(L)):
        ln = L[i]
        if re.match(r"(?i)^lista degli allergeni", ln):
            break
        k = ln.lower()
        if k in VICOLI_SECS and (i + 1 < len(L) and not _euro(L[i + 1])):
            sec = VICOLI_SECS[k] if not (k == "bollicine" and sec) else sec
            if k == "bollicine":
                sec = "Bollicine"
            continue
        price = _euro(re.sub(r"€\s*$", "", ln)) if ln.startswith("€") else None
        if price is None or not sec:
            continue
        name = L[i - 1]
        parts = [_tidy(x) for x in re.split(r",|\s+[–-]\s+", name) if _tidy(x)]
        if len(parts) < 2:
            continue
        if sec in ("Champagne", "Bollicine") and not re.match(r"(?i)champagne|cremant|franciacorta|trento|prosecco", parts[0]):
            prod, wine = parts[0], " ".join(parts[1:])
        elif SPARK_WORDS.match(parts[-1]) or re.match(r"(?i)^(?:igt|doc|docg|sicilia|borgogna|zibibbo)", parts[-1]):
            prod, wine = parts[0], " ".join(parts[1:])
        else:
            prod, wine = parts[-1], " ".join(parts[:-1])
        prod = re.sub(r"[“”\"]", "", prod)
        wine = _no_year(re.sub(r"\(.*?\)", " ", wine))
        if find_vintage(prod):
            prod = _no_year(prod)
        key = (wine.lower(), prod.lower(), price)
        if key in seen or not wine or not prod:
            continue
        seen.add(key)
        rows.append(_row(venue_id, sec, wine, _title_case(prod), f"{sec} | {name} | {ln}", price=price,
                         vintage_src=name))
    return rows


# ==========================================================================
# 693 Il Canzoniere: 'Azienda “X”, place:' then WINE NAME / description ... € price
# ==========================================================================
def b15_canzoniere(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    for t in soup(["script", "style"]):
        t.decompose()
    rows, sec, prod, name = [], None, None, None
    for p in soup.find_all(["p", "h2", "h3", "h4"]):
        t = clean_space(p.get_text(" ", strip=True).replace("\xa0", " "))
        if not t:
            continue
        if re.match(r"^(?:VINI |BOLLICINE)", t):
            sec = t
            prod, name = None, None
            continue
        m = re.match(r"^Azienda\s+(.+?)\s*,\s*[^,]*:?\s*$|^Azienda\s+(.+?):\s*$", t)
        if m:
            prod = re.sub(r"[“”\"]", "", (m.group(1) or m.group(2) or "")).strip(" ,:")
            prod = re.sub(r",.*$", "", prod)
            name = None
            continue
        if sec is None or prod is None:
            continue
        if re.match(r"(?i)^al calice", t):
            continue
        pm = re.search(r"€\s*(\d{1,4}(?:[.,]\d{2})?)\s*$", t)
        if not pm:
            if t == t.upper() and len(t) < 60 and re.search(r"[A-Z]", t) and not re.match(r"^(?:D\.O|I\.G|VOL)", t):
                name = t
            elif re.match(r"^\d{1,4}[.,]\d{2}$", t) and name:
                pm = re.match(r"^(\d{1,4}[.,]\d{2})$", t)
            if not pm:
                continue
        price = parse_price(pm.group(1))
        desc = t[:pm.start()] if pm.start() else ""
        wine = name
        if not wine:
            first = re.split(r"\s*,\s*", desc)[0]
            wine = first if first and not re.match(r"(?i)^(?:d\.o|i\.g|vol)", first) else None
        if not wine or not price:
            name = None
            continue
        wine = _title_case(_tidy(wine))
        rows.append(_row(venue_id, _section_from_words(sec + " " + wine), wine, prod, f"{sec} | {prod} | {wine} | {t}",
                         price=price, vintage_src=wine))
        name = None
    return rows


# ==========================================================================
# 679 Il Savoiardo: 'WINE – denomination' / 'Producer' / '27,00€'; half bottles skipped
# ==========================================================================
def b15_savoiardo(venue_id: str, raw: bytes) -> list[WineRow]:
    L = _lines(raw.decode("utf-8", errors="replace"))
    rows, sec = [], None
    for i, ln in enumerate(L):
        u = ln.upper()
        if u in ("VINI BIANCHI", "VINI ROSSI", "BOLLICINE", "SPUMANTI", "VINI ROSATI", "VINI DOLCI", "VINI DA DESSERT",
                 "MEZZE BOTTIGLIE", "CHAMPAGNE"):
            sec = u
            continue
        if re.match(r"(?i)^(?:acque|birre|bibite|bevande|caff)", ln):
            sec = None
        price = _euro(ln)
        if price is None or i < 2 or not sec or sec == "MEZZE BOTTIGLIE":
            continue
        name, prod = L[i - 2], L[i - 1]
        if _euro(name) or _euro(prod) or HALF_RX.search(name):
            continue
        wine = _no_year(_title_case(re.sub(r"\s*[–-]\s*", " ", name)))
        wine = re.sub(r"\b(Docg?|Igt|Doc)\b", lambda m: m.group(1).upper(), wine)
        rows.append(_row(venue_id, _section_from_words(sec + " " + name), wine, prod, f"{sec} | {name} | {prod} | {ln}",
                         price=price, vintage_src=name))
    return rows


# ==========================================================================
# 694 Al Pozzetto: 'Wine 12% vol - "Producer"' / '28€' / area; one page per type
# ==========================================================================
def b15_pozzetto(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    for url, html in _pages(raw):
        sec = ("Bollicine" if "frizzant" in url else "Bianchi" if "bianch" in url else "Rossi" if "ross" in url
               else "Dolci" if "dessert" in url else "Vini")
        L = _lines(html)
        for i, ln in enumerate(L):
            price = _euro(ln)
            if price is None or i == 0:
                continue
            name = L[i - 1]
            m = re.match(r"^(.*?)\s*-\s*[\"“”]([^\"“”]+?)(?:\.\.)?[\"“”]?\s*$", name)
            if not m:
                continue
            wine, prod = m.group(1), m.group(2)
            if MAGNUM_RX.search(wine):
                continue
            wine = re.sub(r"\d{1,2}(?:[.,]\d{1,2})?\s*%\s*(?:vol\b\.?)?|\s%\s*vol\b\.?", " ", wine, flags=re.I)
            wine = _no_year(wine)
            rows.append(_row(venue_id, _section_from_words(wine) if sec == "Bollicine" and re.search(
                r"(?i)champagne", wine) else sec, wine, prod.strip(" ."), f"{name} | {ln}", price=price,
                vintage_src=name))
    return rows


# ==========================================================================
# 674 Miravalle, 677 Belvedere (same layout): 'PRODUCER Place (PR)' / '- WINE  2023  Sbocc. 09/24  PRICE' / grapes
# ==========================================================================
MB_SKIP_SEC = re.compile(r"(?i)calice|mescita|della casa|house|alternativ|grandi formati|large format|indice")
MB_TOP = re.compile(r"(?i)^(?:BOLLICINE|BIANCHI(?: ESTERI)?|ROSATI|ROSSI(?: ESTERI)?|VINI DOLCI|DOLCI|AL CALICE|DELLA CASA|"
                    r"ALTERNATIVE AL VINO|GRANDI FORMATI|LA MESCITA|ORANGE|MACERATI|PASSITI)\b")
MB_ITEM = re.compile(rf"^-\s*(?P<name>.+?)\s{{2,}}(?:(?P<year>{YEAR}|s\.?a\.?)\s+)?(?:(?:Sbocc\.?|Deg\.?)\s*[\d/]+\s+)?"
                     rf"(?:[\d.,]+\s*°\s+)?(?P<price>\d{{1,4}}(?:[.,]\d{{1,2}})?)\s*€?$", re.I)


def _mostly_upper(t: str) -> bool:
    letters = [c for c in t if c.isalpha()]
    return bool(letters) and sum(c.isupper() for c in letters) >= 0.6 * len(letters)


def b15_mira_belvedere(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, top, sub, prod, skip = [], "", "", None, False
    lines = _pdf_text(raw).splitlines()
    upper_tops = any(ln.startswith(" " * 8) and MB_TOP.match(ln.strip()) and _mostly_upper(ln.strip())
                     and re.match(r"(?i)bianchi|rossi", ln.strip()) for ln in lines)
    for ln in lines:
        t = ln.strip()
        if not t:
            continue
        if ln.startswith(" " * 8) and not t.startswith("-") and not re.search(r"\d", t) and len(t) < 45:
            if MB_TOP.match(t) and (_mostly_upper(t) or not upper_tops):
                top, sub, prod = t, "", None
                skip = bool(MB_SKIP_SEC.search(t))
            else:
                sub = t
                if MB_SKIP_SEC.search(t):
                    skip = True
            continue
        if skip:
            continue
        m = MB_ITEM.match(t)
        if m:
            if not prod:
                continue
            name = m.group("name")
            if re.search(r"(?i)sidro|cidre|cider|\btea\b|\bt[eè]\b|kombucha|analcol", name + " " + prod):
                continue
            if MAGNUM_RX.search(name) or BIG_RX.search(name):
                continue
            wine = _title_case(_tidy(re.sub(r"\s{2,}.*$|\b\d[.,]\d{1,3}\s*L\b", "", name)))
            fmt = _format(name)
            rows.append(_row(venue_id, _section_from_words(top + " " + sub) if not re.match(r"(?i)rossi|bianchi", top)
                             else _section_from_words(top), wine, prod, f"{top} | {sub} | {prod} | {t}",
                             price=parse_price(m.group("price")), vintage_src=m.group("year") or name, fmt=fmt))
            continue
        if not t.startswith("-") and not ln.startswith(" " * 4):
            toks = t.split()
            k = 0
            while k < len(toks) and (toks[k] == toks[k].upper() and re.search(r"[A-ZÀ-Ý]", toks[k]) or toks[k] in "-&"):
                k += 1
            if k and not re.fullmatch(r"\(.*\)", toks[0]):
                prod = _title_case(_tidy(" ".join(toks[:k])))
    return rows


# ==========================================================================
# 676 L'Ombra che Conta: 'PRODUCER   55,00€' / 'Wine (grapes) Region'
# ==========================================================================
OMBRA_PROD = re.compile(r"^(?P<prod>[^\d€]{2,}?)\s{3,}(?P<price>\d{1,4}(?:\.\d{3})?,\d{2})\s*€\s*$")


def b15_ombra(venue_id: str, raw: bytes) -> list[WineRow]:
    L = [x.strip() for x in _pdf_text(raw).splitlines() if x.strip()]
    rows, sec = [], ""
    for i, t in enumerate(L):
        m = OMBRA_PROD.match(t)
        if not m:
            if t == t.upper() and not re.search(r"\d|€", t) and i + 1 < len(L) and OMBRA_PROD.match(L[i + 1]):
                sec = t
            continue
        if re.search(r"(?i)calic|birr|distill|cocktail|analcol", sec):
            continue
        if i + 1 >= len(L) or OMBRA_PROD.match(L[i + 1]):
            continue
        desc = L[i + 1]
        mm = re.match(r"^(?P<wine>.*?)\s*\((?P<grapes>[^)]*)\)\s*(?P<region>.*)$", desc)
        wine = mm.group("wine") if mm else desc
        if MAGNUM_RX.search(wine) or BIG_RX.search(wine) or HALF_RX.search(wine):
            continue
        rows.append(_row(venue_id, _section_from_words(sec) if sec else "", _no_year(wine),
                         _title_case(m.group("prod").strip()), f"{sec} | {t} | {desc}",
                         price=parse_price(m.group("price")), vintage_src=wine,
                         grapes=mm.group("grapes") if mm else None, region=(mm.group("region") or None) if mm else None))
    return rows


# ==========================================================================
# Producer-header PDFs: centred type headings, 'PRODUCER' line, 'WINE ... [YEAR] PRICE' lines
# (652 Antonio Ferrari, 669 D'Orio)
# ==========================================================================
PH_PRICE = re.compile(rf"^(?P<name>.+?)\s+(?:(?P<year>{YEAR}|s\.?a\.?)\s+)?(?P<price>\d{{1,4}}(?:\.\d{{3}})?(?:,\d{{2}})?)\s*€?\s*$",
                      re.I)
PH_TYPE = re.compile(r"(?i)bolle|bollicine|spumant|champagne|bianch|rossi|rosati|dolci|passit|macerat|orange|"
                     r"grandi formati|calice|sake|fortificat|aperitiv")


def _producer_header_pdf(venue_id: str, raw: bytes, *, start_rx=None, stop_rx=None, skip_rx=None,
                         skip_name_rx=None, indent: int = 15) -> list[WineRow]:
    lines = [ln.rstrip() for ln in _pdf_text(raw).splitlines()]
    nonblank = [ln for ln in lines if ln.strip()]
    rows, top, sub, prod, skip = [], "", "", None, False
    started = start_rx is None
    for i, ln in enumerate(nonblank):
        t = clean_space(ln)
        centred = ln.startswith(" " * indent) and not PH_PRICE.match(t)
        if centred and not re.search(r"\d", t):
            if not started and start_rx.search(t):
                started = True
            if stop_rx and started and stop_rx.search(t):
                break
            if PH_TYPE.search(t):
                top, sub = t, ""
                skip = bool(skip_rx and skip_rx.search(t))
            else:
                sub = t
            prod = None
            continue
        if not started or skip:
            continue
        m = PH_PRICE.match(t) if not re.search(r"(?i)\bvol\b|%", t) else None
        if m and not ln.startswith(" " * 4):
            if not prod:
                continue
            name = m.group("name")
            name = re.sub(r"\s+(?:ANNO|€)\s*$", "", name)
            if skip_name_rx and skip_name_rx.search(name):
                continue
            fmt = 1500 if MAGNUM_RX.search(name) else _format(name)
            if HALF_RX.search(name) or re.search(r"\b0[,.](?:25|375|5|50)\b", name):
                continue
            wine = _tidy(re.sub(r"(?i)\bvino naturale\b|\(MG\)|\bMG\b|\bMAGNUM\b|\b\d[,.]\d{1,3}\s*L\b|\(\s*\)", " ", name, flags=re.I))
            wine = _title_case(_no_year(wine))
            if not wine:
                continue
            top_ = re.sub(r"(?i)^bolle$", "Bollicine", top)
            rows.append(_row(venue_id, _section_from_words(top_ + " " + sub) if not re.search(
                r"(?i)bianch|ross|rosat|dolc|bolle|bollicine", top) else _section_from_words(top_),
                wine, prod, f"{top} | {sub} | {prod} | {t}", price=parse_price(m.group("price")),
                vintage_src=m.group("year") or name, fmt=fmt))
            continue
        if ln.startswith(" " * 4) or re.search(r"(?i)\bvol\b|^\(|%", t):
            continue
        # producer line: upper case, no price, followed by a priced line
        nxt = clean_space(nonblank[i + 1]) if i + 1 < len(nonblank) else ""
        if t == t.upper() and re.search(r"[A-Z]{2}", t) and PH_PRICE.match(nxt) and not re.search(r"(?i)\bvol\b|%", nxt):
            pn = re.sub(r"\s+ANNO\s+€\s*$|\s+\d{3,4}\s*ML\b.*$|\s+IN CANTINA\s*$", "", t)
            prod = _title_case(_tidy(pn))
    return rows


def b15_antonioferrari(venue_id: str, raw: bytes) -> list[WineRow]:
    return _producer_header_pdf(venue_id, raw, stop_rx=re.compile(r"^SAKE$"),
                                skip_name_rx=re.compile(r"(?i)\bporto\b|marsala|madeira|sherry|jerez|banyuls|"
                                                        r"\bsake\b|vermouth|chinato"))


def b15_dorio(venue_id: str, raw: bytes) -> list[WineRow]:
    return _producer_header_pdf(venue_id, raw, start_rx=re.compile(r"^BOLLICINE ITALIA$"),
                                skip_rx=re.compile(r"(?i)grandi formati|calice"),
                                skip_name_rx=re.compile(r"(?i)chinato|aromatizzat|vermouth"))


# ==========================================================================
# 656 Elettrico: column table 'Name  Year  Region  Producer  Price' (producer may wrap to the next line)
# ==========================================================================
ELE_ROW = re.compile(rf"^(?P<name>\S.*?)\s{{2,}}(?P<year>{YEAR}|s\.\s?a\.)\s+(?P<region>\S+(?:[ /]\S+)*?)\s{{2,}}"
                     rf"(?P<prod>\S.*?)\s+(?P<price>\d{{1,4}}(?:,\d{{1,2}})?)\s*$")


def b15_elettrico(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _pdf_text(raw).splitlines()
    rows, sec = [], None
    for i, ln in enumerate(lines):
        t = ln.strip()
        if re.match(r"^(?:VINI |BOLLICINE)", t) and t == t.upper():
            sec = t
            continue
        if not sec:                                  # the opening glass list
            continue
        m = ELE_ROW.match(ln)
        if not m:
            continue
        prod = m.group("prod")
        col = m.start("prod")
        if i + 1 < len(lines):
            nx = lines[i + 1]
            cont = nx[col - 2:].strip() if len(nx) > col - 2 else ""
            if cont and not nx[:col - 2].strip()[-1:].isdigit() and len(nx) > col - 2 and \
                    (not nx[:col - 2].strip() or nx[col - 3:col - 1].strip() == "") and not re.search(r"\d", cont):
                prod = f"{prod} {cont}"
        name = m.group("name")
        if HALF_RX.search(name) or MAGNUM_RX.search(name):
            continue
        fmt = _format(name)
        wine = _tidy(re.sub(r"\(\s*\d[.,]?\d*\s*l\s*\)", " ", name, flags=re.I))
        s2 = sec
        if "ROSSETTI" in sec:
            s2 = "Rosati"
        elif "BIANCHI" in sec:
            s2 = _section_from_words(name) if re.search(r"(?i)ros[eé']|rosato|orange|macerat", name) else "Bianchi"
        rows.append(_row(venue_id, s2, _no_year(wine), clean_space(prod), f"{sec} | {t}",
                         price=parse_price(m.group("price")), vintage_src=m.group("year"), fmt=fmt,
                         region=m.group("region")))
    return rows


# ==========================================================================
# 653 Enoteca SantaLucia: 'NAME   [calice] bottiglia [1,5 L] [3L]' / producer / grapes;
# columns located from the 'CALICE BOTTIGLIA 1,5 L 3L' header line; mescita and magnums skipped
# ==========================================================================
SL_HEAD = re.compile(r"CALICE\s+BOTTIGLIA")
SL_ITEM = re.compile(r"^(?P<name>\S.*?\S)\s{3,}(?P<nums>\d{1,4}(?:[.,]\d)?(?:\s*€)?(?:\s+\d{1,4}(?:[.,]\d)?(?:\s*€)?)*)\s*$")


def b15_santalucia(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [ln.rstrip() for ln in _pdf_text(raw).splitlines()]
    rows, sec, cols = [], "", None
    nb = [ln for ln in lines if ln.strip()]
    for i, ln in enumerate(nb):
        t = ln.strip()
        if SL_HEAD.search(ln):
            cols = {}
            for lab in ("CALICE", "BOTTIGLIA", "1,5 L", "3L"):
                k = ln.find(lab)
                if k >= 0:
                    cols[lab] = k + len(lab) / 2
            continue
        m_sec = re.match(r"^(MESCITA|BOTTIGLIE|CHAMPAGNE)\s*-\s*(.+)$", t)
        if m_sec:
            sec = t
            cols = None
            continue
        if sec.startswith("MESCITA"):
            continue
        m = SL_ITEM.match(ln)
        if not m or i + 1 >= len(nb):
            continue
        name = m.group("name")
        if name != name.upper() or not re.search(r"[A-Z]{2}", name):
            continue
        prod_line = nb[i + 1].strip()
        if SL_ITEM.match(nb[i + 1]) or prod_line == prod_line.upper():
            continue
        if re.search(r"\b1[,.]5\s*l\b|\b3\s*l\b", prod_line, re.I):
            continue                                            # magnum / big format entry
        prod = _tidy(re.sub(r"\b0[,.]75\s*l\.?|\(.*?\)", " ", prod_line, flags=re.I))
        nums = [(mm.start() + m.start("nums") + len(mm.group(0)) / 2, parse_price(mm.group(1)))
                for mm in re.finditer(r"(\d{1,4}(?:[.,]\d)?)(?:\s*€)?", m.group("nums"))]
        bottle = glass = None
        if cols and len(nums) > 1:
            for pos, val in nums:
                lab = min(cols, key=lambda c: abs(cols[c] - pos))
                if lab == "BOTTIGLIA":
                    bottle = val
                elif lab == "CALICE":
                    glass = val
        elif cols and len(nums) == 1 and "CALICE" in cols:
            pos, val = nums[0]
            lab = min(cols, key=lambda c: abs(cols[c] - pos))
            if lab == "CALICE":
                glass = val
            elif lab == "BOTTIGLIA":
                bottle = val
        else:
            bottle = nums[0][1]
        if not bottle:
            continue
        wine = _title_case(_no_year(name))
        part = sec.split("-", 1)[1] if "-" in sec else sec
        rows.append(_row(venue_id, _section_from_words(part) if not sec.startswith("CHAMPAGNE") else "Champagne",
                         wine, prod, f"{sec} | {t} | {prod_line}", price=bottle, glass=glass, vintage_src=name))
    return rows


def _guess_split(text: str) -> tuple[str, str | None]:
    """Producer guessed from a known-producers list (producers.json), removed from the wine name."""
    p = _guess_producer(text)
    if not p:
        return text, None
    words = [re.escape(w) for w in re.split(r"[\s\-]+", p) if w]
    rx = re.compile(r"\b" + r"[\s\-]+".join(words) + r"\b", re.I)
    w = clean_space(rx.sub(" ", text, count=1)) if rx.search(text) else text
    return _tidy(w) or text, p


# ==========================================================================
# 670 Pepita Restaurant: dotted lines 'Wine — Producer ....... 54' (or producer inside the name);
# half bottles, glasses, water and soft drinks skipped
# ==========================================================================
PEP_LINE = re.compile(r"^(?P<name>.+?)\s*\.{3,}\s*(?P<price>\d{1,4}(?:[.,]\d{1,2})?)\s*$")


def b15_pepita(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, top, sub, skip = [], "", "", False
    for ln in _pdf_text(raw).splitlines():
        t = clean_space(ln)
        if not t:
            continue
        m = PEP_LINE.match(t)
        if not m:
            if ln.startswith(" " * 8):
                if re.search(r"(?i)bottiglie|calice|acque|bibite|birr|caff|distillat|amari|\bml\b", t):
                    skip = True
                elif re.search(r"(?i)champagne|spumant|franciacorta|trento|vini |ros[eé]|passit|dolci", t):
                    top, skip = t, False
                elif re.fullmatch(r"(?i)internazionali|francia|spagna|germania|austria|portogallo|mondo", t):
                    top, skip = "", False
                else:
                    sub = t
            continue
        if skip:
            continue
        name = m.group("name")
        if MAGNUM_RX.search(name) or HALF_RX.search(name) or re.search(r"\b[35]00\s*ml\b", name):
            continue
        parts = re.split(r"\s*[—–]\s*", name)
        while len(parts) >= 2 and re.fullmatch(r"(?i)(?:napa valley,?\s*)?california|sonoma valley,?\s*california|"
                                               r"libano|germania|australia|francia|spagna|austria|cile|argentina|"
                                               r"nuova zelanda|sud africa|portogallo|[\w\s]+,\s*california", parts[-1]):
            parts = parts[:-1]
        if len(parts) == 1:
            name = parts[0]
        if len(parts) >= 2:
            wine, prod = " — ".join(parts[:-1]), parts[-1]
            prod = re.sub(r"\s*\([^)]*\)\s*$", "", prod)
            prod = re.sub(r"^C\.\s+", "Cantina ", prod)
        else:
            nm = re.sub(r"^Champagne\s+", "", name)
            wine, prod = _guess_split(nm)
            if not prod:
                continue
            if prod.startswith("Krug "):
                wine, prod = clean_space(wine + " " + prod[5:]), "Krug"
            if nm != name:
                wine = "Champagne " + wine
        wine = re.sub(r"(?i)\bM\.?m[ée]\.?|\bS\.A\.?|\bBIO\b", " ", wine)
        wine = re.sub(r"\s+-\s+[A-Z][\w ]+$", "", wine) if re.search(r"-\s+(?:Germania|Francia|Libano|Australia|"
                                                                       r"California|Spagna|Austria|Cile)", wine) else wine
        wine = _no_year(wine)
        sec = _section_from_words(top) if top else _section_from_words(name)
        rows.append(_row(venue_id, sec, wine, _tidy(prod), f"{top} | {sub} | {t}",
                         price=parse_price(m.group("price")), vintage_src=name))
    return rows


# ==========================================================================
# 649 Gino's: column PDF (name | producer | place | dég. | format | price) with wrapped cells,
# read from word boxes (pdftotext -bbox); one entry per format cell; big formats skipped
# ==========================================================================
BBOX_WORD = re.compile(r'<word xMin="([\d.]+)" yMin="([\d.]+)" xMax="([\d.]+)" yMax="([\d.]+)">([^<]*)</word>')


def _bbox_pages(raw: bytes) -> list[list[tuple[float, float, float, str]]]:
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(raw)
        f.flush()
        out = subprocess.run(["pdftotext", "-bbox", f.name, "-"], capture_output=True).stdout.decode("utf-8", "replace")
    import html as _h
    pages = []
    for pg in out.split("<page ")[1:]:
        pages.append([(float(a), float(b), float(c), _h.unescape(w)) for a, b, c, d, w in BBOX_WORD.findall(pg)])
    return pages


def _rows_of(words, tol=4.0):
    """group words into lines by yMin -> [(y, [(x, x1, w), ...])]"""
    lines: list[list] = []
    for x0, y0, x1, w in sorted(words, key=lambda t: (t[1], t[0])):
        if lines and abs(lines[-1][0] - y0) <= tol:
            lines[-1][1].append((x0, x1, w))
        else:
            lines.append([y0, [(x0, x1, w)]])
    return [(y, sorted(ws)) for y, ws in lines]


def b15_ginos(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, sec = [], ""
    for words in _bbox_pages(raw):
        fmt_cells = [(y0, w) for x0, y0, x1, w in words if 450 <= x0 < 505 and re.fullmatch(r"\d(?:[,.]\d+)?L?", w)]
        price_cells = [(y0, w) for x0, y0, x1, w in words if x0 >= 500 and re.fullmatch(r"\d{1,4}", w)]
        name_lines = _rows_of([t for t in words if t[0] < 228])
        prod_words = [t for t in words if 228 <= t[0] < 310]
        # clusters of name-column lines (line gap <= 19 pt)
        clusters: list[list] = []
        for y, ws in name_lines:
            if clusters and y - clusters[-1][-1][0] <= 19.5:
                clusters[-1].append((y, ws))
            else:
                clusters.append([(y, ws)])
        anchors = sorted(fmt_cells)
        used = set()
        events = []
        for ci, cl in enumerate(clusters):
            y_lo, y_hi = cl[0][0], cl[-1][0]
            anc = [a for a in anchors if y_lo - 6 <= a[0] <= y_hi + 6]
            if not anc:
                events.append((y_lo, "head", " ".join(w for _, ws in cl for _, _, w in ws)))
            else:
                for a in anc:
                    events.append((a[0], "item", (cl, a)))
                    used.add(a)
        for y, kind, val in sorted(events, key=lambda e: e[0]):
            if kind == "head":
                if re.search(r"(?i)champagne|bolle|bianch|rossi|rosat|macerat|orange|dolci|passit", val):
                    sec = val
                continue
            cl, (ay, fmt_w) = val
            if not re.fullmatch(r"0[,.]75L?|0[,.]7L?", fmt_w):
                continue                                   # magnums, halves and big formats
            price = next((parse_price(w) for py, w in price_cells if abs(py - ay) < 4), None)
            if not price:
                continue
            name_toks = []
            for _, ws in cl:
                line = " ".join(w for _, _, w in ws)
                if line == line.upper() or re.search(r"\b(?:EXTRA|BRUT|NATURE)\b", line):
                    name_toks.append(line)
            # this anchor's slice of a cluster shared by several entries: lines nearest to it
            if sum(1 for a in anchors if cl[0][0] - 6 <= a[0] <= cl[-1][0] + 6) > 1:
                name_toks = [" ".join(w for _, _, w in ws) for yy, ws in cl if abs(yy - ay) <= 18 and
                             " ".join(w for _, _, w in ws).upper() == " ".join(w for _, _, w in ws)]
            name = clean_space(" ".join(name_toks))
            prod = clean_space(" ".join(w for x0, y0, x1, w in sorted(prod_words, key=lambda t: (t[1], t[0]))
                                        if abs(y0 - ay) <= 18))
            prod = re.sub(r"-\s+", "-", prod)
            if not name or not prod:
                continue
            wine = _title_case(_no_year(name))
            rows.append(_row(venue_id, _section_from_words(sec), wine, prod, f"{sec} | {name} | {prod} | {fmt_w} | {price}",
                             price=price, vintage_src=name))
    return rows


# ==========================================================================
# 668 Antica Trattoria al Bosco: 'Wine ‘19   Producer   20.00' columns; magnums skipped
# ==========================================================================
BOSCO_ROW = re.compile(r"^(?P<name>\S.*?)\s{2,}(?P<prod>\S.*?)\s{2,}(?P<price>\d{1,4}\.\d{2})\s*$")
SHORT_YR = re.compile(r"\s*[‘’'`]\s?\d{2}(?:/\d{2})?\b|\b\d{2}/\d{2}\b")


def b15_bosco(venue_id: str, raw: bytes) -> list[WineRow]:
    txt = _pdf_text(raw).replace("Õ", "’")
    rows, top, sub = [], "", ""
    for ln in txt.splitlines():
        t = ln.strip()
        if not t:
            continue
        if re.match(r"^VINI\s", t):
            top = re.sub(r"\s+€$", "", t)
            continue
        m = BOSCO_ROW.match(t)
        if not m:
            if t.endswith("€"):
                sub = t[:-1].strip()
            continue
        name = m.group("name")
        if MAGNUM_RX.search(name) or BIG_RX.search(name) or HALF_RX.search(name):
            continue
        prod = re.sub(r"\s*-\s*(?:Veneto|Emilia|Trentino|Friuli|Piemonte|Toscana|Lombardia|Marche|Sicilia|Sardegna|Puglia|"
                      r"Campania|Abruzzo|Umbria|Lazio|Calabria|Liguria|Alto Adige|Basilicata|Molise|Francia|Austria|"
                      r"Germania|Slovenia|Spagna|Grecia|Ao|Trent\.)$", "", m.group("prod"))
        vint = find_vintage(name)
        wine = _no_year(SHORT_YR.sub(" ", name))
        wine = re.sub(r"\bs\.a\.?(?=\s|$)", "", wine).strip()
        sec = top if top and not re.search(r"spumant", top, re.I) else (sub or top)
        if re.search(r"(?i)spumant", top):
            sec = "Champagne" if re.search(r"(?i)champagne", sub) else "Bollicine"
        rows.append(_row(venue_id, _section_from_words(sec), wine, prod, f"{top} | {sub} | {t}",
                         price=parse_price(m.group("price")), vintage_src=str(vint) if vint else ""))
    return rows


# ==========================================================================
# 671 Cantine G.S. Bernabei (own shop): 'Wine Denomination Producer' / APPROFONDIMENTO / price;
# producer = known producer at the end of the name, or a name ending repeated in the list; not-in-stock skipped
# ==========================================================================
BERN_STOP = {"collio", "isonzo", "grave", "friuli", "doc", "docg", "igt", "classico", "soave", "lugana", "superiore",
             "riserva", "rosso", "bianco", "biologico", "orientali", "colli", "euganei", "valpolicella", "trentino",
             "alto", "adige", "langhe", "piemonte", "toscana", "veneto", "dop", "igp", "barrique", "brut", "montalcino",
             "berici", "conero", "valpantena", "rufina", "montepulciano", "bolgheri", "dolomiti", "salento", "sicilia",
             "natur", "bio", "pavese", "az", "agr", "igp", "aoc", "sup", "cuvee", "cuvée", "rosè", "rosé", "nature",
             "reserve", "réserve", "millesimato", "dosage", "zero", "extra"}
BERN_LEAD = re.compile(r"(?i)^(?:santa|san|sant|ca'?|cà|ca’|villa|tenuta|castello|podere|fattoria|cantina|cantine|"
                       r"gaetano|marchesi|conte|conti|domaine|château|chateau|terre|masseria|casa|rocca|cascina|poderi)$")


def b15_bernabei(venue_id: str, raw: bytes) -> list[WineRow]:
    items = []
    for url, html in _pages(raw):
        sec = _section_from_words(url.rsplit("/", 1)[-1].replace(".html", ""))
        L = _lines(html)
        for i, ln in enumerate(L):
            if ln == "APPROFONDIMENTO" and i + 1 < len(L) and re.match(r"^[\d.,]+\s*€$", L[i + 1]):
                tail = " ".join(L[i + 2:i + 5])
                items.append((sec, L[i - 1], parse_price(L[i + 1]), "AGGIUNGI" in tail.upper()))
    split = _suffix_splitter([name for _, name, _, _ in items])
    rows = []
    for sec, name, price, avail in items:
        if not avail or not price or _is_not_wine(name) or HALF_RX.search(name) or re.search(r"(?i)\bcl\.?\s*0", name):
            continue
        wine, prod = split(name)
        if not prod:
            continue
        rows.append(_row(venue_id, sec, wine, prod, f"{name} | {price}", price=price, vintage_src=name,
                         fmt=1500 if MAGNUM_RX.search(name) else _format(name)))
    return rows


def _btok(t: str) -> list[str]:
    return re.sub(r"[^\w\s&'’]", " ", t).split()


def _suffix_splitter(names: list[str]):
    """Producer printed at the END of the name: a known producer (producers.json) that ends the name, or a
    name ending (1-3 words) repeated in the list. Returns fn(name) -> (wine, producer or None)."""
    suf: dict[str, int] = {}
    for name in names:
        tk = [x.lower() for x in _btok(name)]
        for k in (1, 2, 3):
            if len(tk) > k:
                suf[" ".join(tk[-k:])] = suf.get(" ".join(tk[-k:]), 0) + 1

    def fn(name: str) -> tuple[str, str | None]:
        tk = _btok(name)
        prod = None
        g = _guess_producer(name)
        if g:
            gt = re.sub(r"[^a-z0-9]", "", g.lower().replace("à", "a"))
            nt = re.sub(r"[^a-z0-9]", "", name.lower().replace("à", "a"))
            if nt.endswith(gt):
                prod = g
        if not prod and len(tk) > 1 and suf.get(tk[-1].lower(), 0) >= 2 and tk[-1].lower() not in BERN_STOP \
                and not re.fullmatch(YEAR, tk[-1]):
            c1 = suf[tk[-1].lower()]
            prod = tk[-1]
            for k in (3, 2):
                if len(tk) > k and suf.get(" ".join(tk[-k:]).lower(), 0) == c1 and tk[-k].lower() not in BERN_STOP \
                        and not re.fullmatch(YEAR, tk[-k]):
                    prod = " ".join(tk[-k:])
                    break
        if not prod:
            return name, None
        np_ = len(_btok(prod))
        if len(tk) > np_ + 1 and _k(tk[-np_ - 1]) in FIRST_NAMES and np_ == 1:
            prod = tk[-np_ - 1] + " " + prod                    # 'Isidoro Polencic', 'Piero Mancini'
        np_ = len(_btok(prod))
        if len(tk) > np_ + 1 and BERN_LEAD.match(tk[-np_ - 1]):
            prod = tk[-np_ - 1] + " " + prod                    # 'Santa Maria la Pieve'
        words = [re.escape(w) for w in _btok(prod)]
        wine = re.sub(r"\s+" + r"\W+".join(words) + r"\W*$", "", name, flags=re.I) if words else name
        if wine == name:
            wine, _ = _guess_split(name)
        if re.search(r"(?i)\b(?:di|de|del|della|dei|da|of)$", wine.strip()):
            wine = name                                            # 'Terra di Monteverro'
        wine = _no_year(wine)
        if not wine or wine.lower() == prod.lower():
            return name, None
        return wine, prod
    return fn


# ==========================================================================
# 650 Corte Sconta: 'WINE ... PRODUCER 52,00€ 45,00€' (bottle served / take-away), producer at the end
# ==========================================================================
CS_ROW = re.compile(r"^(?P<name>.+?)\s+(?P<p1>\d{1,4}[.,]\d{2})\s*€\.?\s*(?:(?P<p2>\d{1,4}[.,]\d{2})\s*€)?\s*\*?$")


def b15_cortesconta(venue_id: str, raw: bytes) -> list[WineRow]:
    L = _lines(raw.decode("utf-8", errors="replace"))
    items, sec, region = [], "", ""
    started = False
    for ln in L:
        if re.search(r"(?i)prezzi indicati sono a bottiglia", ln):
            started = True
            continue
        if not started:
            continue
        if re.match(r"(?i)^(?:birre|distillat|grappe|amari|liquori|rum|whisk|gin)\b", ln):
            sec = "SKIP"
            continue
        m = CS_ROW.match(ln.replace("&nbnbsp", " ").replace("\u00a0", " "))
        if not m:
            if ln == ln.upper() and not re.search(r"\d", ln) and len(ln) < 40:
                if re.search(r"(?i)ross|bianch|bollicin|spumant|champagne|rosat|dolc|passit|metodo", ln):
                    sec = ln
                else:
                    region = ln
            elif re.match(r"(?i)^metodo", ln):
                sec = "BOLLICINE"
            continue
        if sec == "SKIP":
            continue
        nm = re.sub(r"(?i)\bAZ(?:IENDA)?\.?\s*(?:AGR(?:ICOLA)?\.?\s*)?(?=\w)", " ", m.group("name"))
        nm = re.sub(r"(?<=\w)”(?=\w)|”(\d{4})”", " ", nm)
        items.append((sec, region, clean_space(nm).rstrip(". "), m.group("p1"), m.group("p2"), ln))
    split = _suffix_splitter([x[2] for x in items])
    rows, seen = [], set()
    for sec, region, name, p1, p2, ln in items:
        if MAGNUM_RX.search(name) or BIG_RX.search(name):
            continue
        wine, prod = split(name)
        if not prod:
            continue
        price, take = parse_price(p1), parse_price(p2) if p2 else None
        key = (wine.lower(), prod.lower(), find_vintage(name))
        if key in seen:
            continue
        seen.add(key)
        r = _row(venue_id, _section_from_words(sec), _title_case(wine), _title_case(prod), f"{sec} | {region} | {ln}",
                 price=price, vintage_src=name)
        if take and take != price:
            r.flags.append(f"takeaway:{take:g}")
        rows.append(r)
    return rows


REGION_IMPORTERS = {
    "b15_girovino": b15_girovino,
    "b15_htshop": b15_htshop,
    "b15_ginovino": b15_ginovino,
    "b15_piave": b15_piave,
    "b15_falconiere": b15_falconiere,
    "b15_tadi": b15_tadi,
    "b15_porteghi": b15_porteghi,
    "b15_vicoli": b15_vicoli,
    "b15_canzoniere": b15_canzoniere,
    "b15_savoiardo": b15_savoiardo,
    "b15_pozzetto": b15_pozzetto,
    "b15_mira_belvedere": b15_mira_belvedere,
    "b15_ombra": b15_ombra,
    "b15_antonioferrari": b15_antonioferrari,
    "b15_dorio": b15_dorio,
    "b15_elettrico": b15_elettrico,
    "b15_santalucia": b15_santalucia,
    "b15_pepita": b15_pepita,
    "b15_ginos": b15_ginos,
    "b15_bosco": b15_bosco,
    "b15_bernabei": b15_bernabei,
    "b15_cortesconta": b15_cortesconta,
}

REGION_FETCHERS = {
    "b15_falconiere": b15_falconiere_fetch,
    "b15_pages": _pages_fetch,
}
