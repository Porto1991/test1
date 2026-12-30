"""Importers for Paolo's batch 30 of 30/12/2026: New York wine shops (census 1874-1917), prices in USD
as printed (the sources carry "currency": "USD"). Sources are in sources_b30.json (ids ``n<census>_<slug>``).

Every importer has the usual signature ``fn(venue_id, raw) -> list[WineRow]`` and is registered under a
``b30_`` name. Fetchers go through ``shops._get`` (same UA, robots.txt checked for each URL, 401/403/429 ->
Blocked) and ``roma._sleep_for`` (>= 1.5 s between requests, or the site's Crawl-delay).

1. Shopify shops: ``b30_shopify`` reads /products.json of one or more collections (" | " separated) until
   an empty page (Shopify pages can hold fewer than 250 products before the end). Each shop has a small
   ``pre`` function that finds producer / wine / colour / grapes in its own title and tag conventions and
   drops what Paolo asked to skip (spirits, sake, cider, sold out, pre-orders, cases...). ``_shop`` builds
   the importer (sizes, prices, vintages) around it.
2. "websearch_results.html" shops (Union Square, Mister Wright, Beacon): one old-style HTML platform with
   «Producer - Wine 2022 (750ml)» items, a colour icon and the price; read 100 per page (30 s crawl-delay).
3. Pour Wines (Lightspeed/Ecwid instant site): one page per style category; the style gives the colour.
4. Royal Wine Merchants (Lightspeed eCom): the category read as JSON (``?format=json``).
5. Square Online shops (Magazzino, Vine Wine): the store's product and category API (/app/store/api/...).

Where the shop does not separate the producer, it is guessed (``producers.guess``, then the per-list
``ProducerSplitter``; ``_fix_guess`` keeps 'Chateau de X' together) and the row is flagged ``producer_guess``.
"""
from __future__ import annotations

import html
import json
import re

import requests

from .model import WineRow
from .producers import guess as guess_producer
from .region_b01 import HOUSE_PRE, NOT_WINE_EN, _clean_name, _n, _shop_base, _strip_producer, _tidy
from .roma import ProducerSplitter, _sleep_for
from .shops import _format, _get, _is_not_wine, _row, _soup, _split_urls
from .textutil import clean_space, parse_price

YEAR = r"(?:19[0-9]\d|20[0-3]\d)"
YEAR_RX = re.compile(rf"(?<![\d$.,])({YEAR})(?![\d%])")
NV_TOK = r"(?:N\.?V\.?|NV|MV|N/V)"
SPLIT_YEAR = re.compile(rf"^(?P<a>.*?)(?:^|\s+)(?P<y>{YEAR}|{NV_TOK})(?:\s+|$)(?P<b>.*)$")
MAX_SHOP_PAGES = 70
CASE_RX = re.compile(r"\b(?:\d+\s*x\s*\d+|cases?|mixed|bundle|\d+[- ]?pack|subscription|gift ?cards?|voucher|"
                     r"tasting|tickets?|event|workshop|class|masterclass|membership|sampler|advent|hamper|"
                     r"gift (?:box|set)|wine club|3[- ]bottle|6[- ]bottle|12[- ]bottle|tip|riedel|zalto|stemware|decanter|opener|"
                     r"book|feiring|sangria)\b", re.I)
SPIRIT_TYPES = re.compile(r"spirit|whisk|bourbon|scotch|rye\b|gin\b|rum\b|vodka|tequila|mezcal|cognac|brandy|"
                          r"armagnac|calvados|liqueur|liquor|amaro|aperitiv|vermouth|eau.de.vie|grappa|sake|soju|"
                          r"cider|beer|rtd|cocktail|glass|accessor|gift|gear|non.?alc|tip\b|club|event|bundle|"
                          r"seltzer|canned|plum wine|virtual|add-on|mead|juice|soda|merch|experience|party|book", re.I)
LARGE_RX = re.compile(r"\b(?:magnum|mag|double magnum|jeroboam|rehoboam|methuselah|salmanazar|"
                      r"large format|1\.5\s*l|3\s*l|5\s*l|6\s*l|1500\s*ml|3000\s*ml)\b", re.I)


SEC_RX = [
    (r"\bchampagne\b", "Champagne"),
    (r"sparkl|\bfizz|bubbl|pet.?nat|petillant|cremant|\bcava\b|prosecco|franciacorta|spumante|frizzante|"
     r"ancestral|\bsekt\b|lambrusco|\bbrut\b", "Sparkling"),
    (r"fortified|\bsweet\b|dessert|sherry|\bjerez\b|\bfino\b|oloroso|amontillado|manzanilla|palo cortado|"
     r"\bport\b|porto\b|tawny|madeira|marsala|sauternes|tokaj|banyuls|vin santo|passito|ice ?wine|eiswein|"
     r"\bmacvin\b|pineau des charentes", "Sweet & fortified"),
    (r"\borange\b|skin.?contact|\bamber\b|\bmacerat|\bramato\b|\bqvevri\b", "Orange"),
    (r"\brose\b|\brosé|\bpink\b|rosato|rosado|\bblush\b|\btavel\b", "Rosé"),
    (r"\bred\b|\breds\b|\brouge\b|\btinto\b|\brosso\b", "Red"),
    (r"\bwhite\b|\bwhites\b|\bblanc\b|\bbianco\b|\bblanco\b|\bbranco\b|\bweiss", "White"),
]


def _sec(text: str) -> str:
    """Colour section from a text, whole words only ('Chambertin' is not 'amber', 'Rougeots' not 'rouge')."""
    t = _n(text or "")
    for rx, name in SEC_RX:
        if re.search(rx, t):
            return name
    return "Wine"


def _split_year(title: str) -> tuple[str, str | None, str]:
    """'A 2021 B' -> ('A', '2021', 'B'); no vintage -> (title, None, '')."""
    m = SPLIT_YEAR.match(title)
    if not m:
        return title, None, ""
    return m.group("a").strip(), m.group("y"), m.group("b").strip()


def _flip(name: str) -> str:
    """'Bouges, Mikael' -> 'Mikael Bouges' (catalogue order 'Surname, First name')."""
    if name.count(",") == 1:
        last, first = [x.strip() for x in name.split(",")]
        if first and last and len(first.split()) <= 3 and not re.search(r"\d", first):
            return f"{first} {last}"
    return name


COUNTRY_WORDS = {"france", "italy", "spain", "portugal", "germany", "austria", "usa", "greece", "chile", "argentina",
                 "australia", "new zealand", "south africa", "hungary", "slovenia", "georgia", "vin de france"}


def _tags(p: dict) -> list[str]:
    t = p.get("tags") or []
    if isinstance(t, str):
        t = [x.strip() for x in t.split(",")]
    return [clean_space(x) for x in t if x]


def _tag_vals(tags: list[str], prefix: str) -> list[str]:
    pl = prefix.lower()
    return [t[len(prefix):].strip() for t in tags if t.lower().startswith(pl) and t[len(prefix):].strip()]


GENERIC_TAG = re.compile(r"\b(?:wine|wines|red|white|rose|rosé|sparkling|organic|natural|biodynamic|france|french|"
                         r"italy|italian|spain|spanish|california|napa|sonoma|oregon|usa|united states|bordeaux|"
                         r"burgundy|champagne|rioja|tuscany|piedmont|loire|rhone|sicily|chianti|barolo|"
                         r"cabernet|merlot|pinot|chardonnay|sauvignon|riesling|syrah|zinfandel|malbec|"
                         r"tempranillo|nebbiolo|sangiovese|grenache|blend|old vine|top \d+|sale|staff|gift|"
                         r"new zealand|australia|argentina|chile|germany|austria|portugal|greece|sale|\d)", re.I)


def _tag_prefix(title: str, tags: list[str]) -> str | None:
    """The producer when one of the tags opens the title ('Bogle', 'Tasca d'Almerita'; 'Domaine X' for tag 'X').
    Returns the title's own words."""
    best = None
    nt = _n(title)
    for t in tags:
        nt_ = _n(t)
        if len(nt_) < 3 or GENERIC_TAG.fullmatch(nt_) or re.search(r"[:|#$_]", t):
            continue
        if GENERIC_TAG.search(nt_) and len(nt_.split()) == 1:
            continue
        m = re.match(rf"{HOUSE_PRE}{re.escape(nt_)}(?![\w'’])", nt)
        if m and len(nt) > m.end() + 2:
            cand = title[:m.end()]
            if not best or len(cand) > len(best):
                best = cand
    return best


PARTICLE_END = re.compile(r"(?:^|\s)(?:de|du|des|de la|la|le|les|di|del|della|dei|da|do|dos|das|von|van|zu|y|et|&|"
                          r"st\.?|ste\.?|san|santa|saint|sainte|by)$", re.I)
HOUSE_ONLY = re.compile(r"^(?:ch[aâ]teau|domaine|dom\.|vi[nñ]a|bodegas?|tenuta|cantina|weingut|maison|quinta|clos|"
                        r"mas|famille|casa|podere|fattoria|cascina|herdade|champagne|azienda(?: agricola)?|cave|caves|"
                        r"les|la|le|the|el|il|los|las)$", re.I)


def _quotes(s: str) -> str:
    """Drop quote marks left unpaired by the title split ('Mellifera, Extra Brut\'')."""
    if s.count('"') % 2:
        s = s.replace('"', " ")
    if s.count("“") != s.count("”"):
        s = s.replace("“", " ").replace("”", " ")
    if s.count("‘") != s.count("’") and not re.search(r"\w’\w", s):
        s = s.replace("‘", " ").replace("’", " ")
    if s.count("'") % 2 and re.search(r"^'|'$", s.strip()):
        s = re.sub(r"^\s*'|'\s*$", " ", s)
    return clean_space(s)


def _fix_guess(wine: str, producer: str) -> tuple[str, str]:
    """A guessed producer must not stop at a particle, an initial or a bare house word ('Chateau de' | 'Carlmagnus')."""
    w = wine.split()
    while w and (PARTICLE_END.search(producer) or HOUSE_ONLY.match(producer) or re.search(r"(?:^|\s)[A-Z]\.?$", producer)
                 or (len(w) > 1 and re.fullmatch(r"et|&|and|y|e|und", w[0], re.I))):
        producer = f"{producer} {w.pop(0)}"
    return (" ".join(w) or producer), producer


# ==========================================================================
# 1. Shopify
# ==========================================================================
def b30_shopify_fetch(list_url: str) -> bytes:
    """Every product of one or more Shopify collections (' | '), compacted; reads pages until an empty one."""
    s = requests.Session()
    out, seen = [], set()
    for url in _split_urls(list_url):
        base = _shop_base(url)
        for page in range(1, MAX_SHOP_PAGES + 1):
            _sleep_for(base)
            r = _get(f"{base}?limit=250&page={page}", s)
            r.raise_for_status()
            prods = r.json().get("products", [])
            if not prods:
                break
            for p in prods:
                if p.get("id") in seen:
                    continue
                seen.add(p.get("id"))
                out.append({
                    "title": p.get("title"), "vendor": p.get("vendor"), "type": p.get("product_type"),
                    "tags": p.get("tags"), "handle": p.get("handle"), "collection": base,
                    "variants": [{"title": v.get("title"), "price": v.get("price"),
                                  "available": v.get("available")} for v in p.get("variants", [])],
                })
    return json.dumps({"source": list_url, "products": out}, ensure_ascii=False).encode()


def _shop(name: str, pre, in_stock: bool = False, formats=(750,), guess: bool = True):
    """Shopify importer around a shop's ``pre(p) -> dict | None``.

    ``pre`` returns None (skip) or a dict with: title (the full title, used for vintage and size), wine
    (wine name, may still carry vintage / size), producer (or None: guessed from the title when ``guess``),
    sec (text that tells the colour), grapes (or None).
    """
    formats = set(formats)

    def imp(venue_id: str, raw: bytes) -> list[WineRow]:
        prods = json.loads(raw)["products"]
        items = []
        for p in prods:
            p = dict(p, title=clean_space(html.unescape(p.get("title") or "").replace("`", "'")),
                     tags=[html.unescape(t) for t in _tags(p)], vendor=html.unescape(p.get("vendor") or ""))
            q = pre(p)
            if not q:
                continue
            t = q["title"]
            if NOT_WINE_EN.search(t) or _is_not_wine(t) or CASE_RX.search(t):
                continue
            items.append((p, q))
        splitter = ProducerSplitter([_clean_name(q["wine"]) for _, q in items if not q.get("producer")])
        rows: list[WineRow] = []
        for p, q in items:
            title, producer, wine, guessed = q["title"], q.get("producer"), q["wine"], False
            if producer:
                producer = _tidy(producer)
            elif guess:
                cn = _clean_name(wine)
                g = guess_producer(cn)
                if g and _n(cn).startswith(_n(g)):
                    producer, wine = g, _strip_producer(wine, g)
                else:
                    w, pr, guessed = splitter.split(cn)
                    if pr:
                        wine, producer = _fix_guess(w, pr)
            producer = _tidy(producer) if producer else None
            wine_clean = _quotes(_clean_name(wine))
            if not producer or not wine_clean or len(wine_clean) < 2:
                continue
            section = _sec(q.get("sec") or "")
            if section == "Wine":
                section = _sec(title)
            elif section in ("White", "Red", "Rosé") and _sec(title) in ("Champagne", "Sparkling") \
                    and re.search(r"champagne|sparkling|cr[eé]mant|p[eé]t.?nat|brut\b|cava\b|prosecco", title, re.I):
                section = _sec(title)
            m = YEAR_RX.search(title)
            vint = q["vintage"] if "vintage" in q else (m.group(1) if m else "")
            for v in p.get("variants") or [{}]:
                if in_stock and not v.get("available"):
                    continue
                vt = clean_space(v.get("title") or "")
                vt_eff = "" if vt.lower() in ("default title", "bottle", "single bottle") else vt
                if vt_eff and re.search(r"\bcase|\b\d+\s*x|\b\d+ bottles|\b\d+[- ]pack", vt_eff, re.I):
                    continue
                fmt = _format(f"{title} {vt_eff}")
                if re.search(r"\bhalf[- ]?(?:bottle)?\b|\bdemi\b", f"{title} {vt_eff}", re.I):
                    fmt = 375
                elif re.search(r"\bdouble magnum\b", f"{title} {vt_eff}", re.I):
                    fmt = 3000
                elif re.search(r"\bmagnum\b|\bmag\b", f"{title} {vt_eff}", re.I) and fmt == 750:
                    fmt = 1500
                if fmt not in formats:
                    continue
                price = parse_price((v.get("price") or "").replace(",", ""))
                if not price:
                    continue
                r = _row(venue_id, section, wine_clean, producer,
                         f"{p['title']} | {p.get('vendor') or ''} | {p.get('type') or ''} | {vt} | {v.get('price')}",
                         price=price, vintage_src=vint, fmt=fmt, grapes=q.get("grapes"))
                if guessed:
                    r.flags.append("producer_guess")
                rows.append(r)
        return rows

    imp.__name__ = f"b30_shop_{name}"
    return imp


def _skip_type(p: dict, extra: str | None = None) -> bool:
    t = f"{p.get('type') or ''}"
    return bool(SPIRIT_TYPES.search(t) or (extra and re.search(extra, f"{p['title']} | {t}", re.I)))


# --- Chambers Street Wines: 'Bouges, Mikael 2014 Petit Cormier' (vendor = importer) -----------------
def _pre_chambers(p):
    if _skip_type(p, r"\bmixed\b|\bcase\b") or "Large Format" in p["tags"] or LARGE_RX.search(p["title"]):
        return None
    a, y, b = _split_year(p["title"])
    if not y or not b:
        return dict(title=p["title"], wine=p["title"], producer=None, sec=p["type"])
    return dict(title=p["title"], wine=b, producer=_flip(a), sec=p["type"])


# --- Flatiron: 'Producer, Wine, 2005 (label damage)' ---------------------------------------------------
def _pre_flatiron(p):
    if _skip_type(p) or not re.search(r"wine", p["type"] or "", re.I):
        return None
    t = p["title"]
    sizes = " ".join(m.group(0) for m in re.finditer(r"\b\d+(?:\.\d+)?\s*(?:L|ml)\b|magnum", t, re.I))
    if sizes and LARGE_RX.search(sizes):
        return None
    t = clean_space(re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", t))
    parts = [x.strip() for x in t.split(",") if x.strip()]
    if len(parts) < 2:
        return dict(title=f"{t} {sizes}", wine=t, producer=None, sec=p["type"])
    if YEAR_RX.fullmatch(parts[-1]) or re.fullmatch(NV_TOK, parts[-1]):
        parts = parts[:-1]
    if len(parts) < 2:
        return None
    gr = _tag_vals(p["tags"], "Grape:") or _tag_vals(p["tags"], "Varietal:")
    return dict(title=f"{p['title']} {sizes}", wine=", ".join(parts[1:]), producer=parts[0], sec=p["type"],
                grapes=", ".join(gr) or None)


# --- Crush: '2021 Adam, A.J. Riesling Goldtropfchen GG' (vendor = shop; tags _color::, _producer::?) -------
def _pre_crush(p):
    tags = p["tags"]
    inv = " ".join(_tag_vals(tags, "_inventoryMessage::"))
    if not inv.startswith("In Stock"):
        return None                                    # out of stock and pre-arrivals (Paolo)
    ptype = " ".join(_tag_vals(tags, "_productType::"))
    if re.search(r"sake|spirit", ptype, re.I) or LARGE_RX.search(p["title"]):
        return None
    size = " ".join(_tag_vals(tags, "_size::"))
    a, y, b = _split_year(p["title"])
    body = b if y and not a else p["title"]
    prod = (_tag_vals(tags, "_producer::") or [None])[0]
    if prod and " - " in prod:                         # 'Boisson - Pierre' = 'Boisson, Pierre' in the title
        last, first = [x.strip() for x in prod.split(" - ", 1)]
        prod = f"{first} {last}"
        if _n(body).startswith(_n(f"{last}, {first}")):
            body = body[len(f"{last}, {first}"):]
    wine = _strip_producer(body, prod) if prod else body
    color = " ".join(_tag_vals(tags, "_color::")).replace("Tawny", "fortified")
    if re.search(r"sparkling|fortified|dessert", ptype, re.I):
        color = ptype
    gr = _tag_vals(tags, "_grapeVariety::")
    return dict(title=f"{p['title']} {size}", wine=wine, producer=prod, sec=color, grapes=", ".join(gr) or None)


# --- Verve: vendor = producer; 'Domaine Coche-Dury Auxey-Duresses Rouge 2023 750ml' ------------------------
def _pre_verve(p):
    if _skip_type(p) or LARGE_RX.search(p["title"]):
        return None
    tags = p["tags"]
    v = (_tag_vals(tags, "Producer |") or [clean_space(p.get("vendor") or "")])[0]
    color = " ".join(_tag_vals(tags, "Wine Type |") + _tag_vals(tags, "Method |"))
    if re.search(r"sake|spirit|cider", color, re.I):
        return None
    gr = _tag_vals(tags, "Grape |")
    if not v or re.search(r"verve", v, re.I):
        return dict(title=p["title"], wine=p["title"], producer=None, sec=color, grapes=", ".join(gr) or None)
    return dict(title=p["title"], wine=_strip_producer(p["title"], v), producer=v, sec=color,
                grapes=", ".join(gr) or None)


# --- 67 Wine: vendor = shop; producer = a tag that opens the title ------------------------------------------
def _pre_67(p):
    if not re.fullmatch(r"alcohol", p.get("type") or "", re.I):
        return None
    if re.search(r"\b(?:sake|vermouth|soju)\b", f"{p['title']} {' '.join(p['tags'])}", re.I):
        return None
    t = clean_space(re.sub(r"\s+Offer\s*$|\([^)]*\)", " ", p["title"]))
    prod = _tag_prefix(t, p["tags"])
    col = p["collection"].replace("-", " ")
    return dict(title=t, wine=_strip_producer(t, prod) if prod else t, producer=prod, sec=col)


# --- Convive: 'Producer 2025 Wine, Region, Country' (vendor / producer: tag) --------------------------------
def _comma_head(s: str) -> str:
    """Text before the first comma that is not inside quotes."""
    q = 0
    for i, ch in enumerate(s):
        if ch in "'\"‘’“”" and not (ch in "'’" and 0 < i < len(s) - 1 and s[i - 1].isalpha() and s[i + 1].isalpha()):
            q ^= 1
        elif ch == "," and not q:
            return s[:i]
    return s


def _pre_convive(p):
    if _skip_type(p) or re.search(r"\bsake\b", p["title"], re.I):
        return None
    tags = p["tags"]
    pos = " ".join(_tag_vals(tags, "pos:"))
    a, y, b = _split_year(p["title"])
    prod = a if y and a else (_tag_vals(tags, "producer:") or [p.get("vendor")])[0]
    wine = _comma_head(b) if y and a else _comma_head(_strip_producer(p["title"], prod or ""))
    gr = _tag_vals(tags, "grape:")
    return dict(title=p["title"], wine=wine, producer=prod, sec=pos, grapes=", ".join(gr) or None)


# --- Parcelle: 'Producer, Wine 2022 Double Magnum' (vendor = producer; variants = sizes) ------------------
def _pre_parcelle(p):
    if _skip_type(p, r"\bpre.?sale|pre.?arrival|pre.?order|presale|futures?\b") or LARGE_RX.search(p["title"]):
        return None
    t = p["title"]
    if "," in t:
        prod, wine = t.split(",", 1)
    else:
        prod = p.get("vendor") or None
        wine = _strip_producer(t, prod) if prod else t
    return dict(title=t, wine=wine, producer=prod.strip() if prod else None, sec=f"{p['type']} {' '.join(p['tags'])}")


# --- Vino Fine Wine: 'Producer Wine 2024 750mL' (vendor = distributor) ------------------------------------
def _pre_vino(p):
    if _skip_type(p, r"\bsake\b|\bcan\b"):
        return None
    years = [t for t in p["tags"] if YEAR_RX.fullmatch(t)]
    m = re.search(rf"\(({YEAR})\)", p["title"])          # 'BdN (2019) NV'
    vint = m.group(1) if m else years[0] if len(years) == 1 and years[0] in p["title"] else \
        (YEAR_RX.findall(p["title"]) or [""])[-1]
    return dict(title=p["title"], wine=p["title"], producer=None, sec=p["type"], vintage=vint)


# --- Wine Therapy: "2022 Producer 'Wine' Grape, Region, Country | 750ml" --------------------------------
def _pre_therapy(p):
    if _skip_type(p, r"\bsake\b|\bcider\b|cocktail"):
        return None
    t = p["title"]
    head, _, fmt = t.partition(" | ")
    a, y, b = _split_year(head)
    body = b if y and not a else head
    body = _comma_head(body)
    prod = None
    m = re.match(r"^(?P<p>[^'\"‘“]+?)\s+['\"‘“](?P<w>.+)$", body)
    if m:
        prod, wine = m.group("p"), m.group("w")
    else:
        wine = body
    wine = re.sub(r"['\"‘’“”]", "", wine) if prod else wine
    return dict(title=f"{head} {fmt.split('|')[0]}", wine=wine, producer=prod, sec=p["type"])


# --- Pure Wine: 'Producer Wine 2024' (vendor = distributor) -------------------------------------------------
def _pre_pure(p):
    if _skip_type(p):
        return None
    return dict(title=p["title"], wine=p["title"], producer=None, sec=p["type"])


# --- Community: vendor = producer (sometimes one word of it); 'Producer Wine 2024' ----------------------------
def _pre_community(p):
    tags = p["tags"]
    if re.search(r"spirit|liquor|whisk|tequila|vodka|\bgin\b|\brum\b|sake|cider|non.?alc", " ".join(tags), re.I) \
            and not any(re.search(r"wine", t, re.I) for t in tags):
        return None
    if not any(re.search(r"\bwine\b", t, re.I) for t in tags):
        return None
    v = clean_space(p.get("vendor") or "")
    if re.search(r"community", v, re.I):
        v = ""
    t = p["title"]
    prod = v or None
    sec = " ".join(x for x in tags if re.fullmatch(r"(?:red|white|ros[eé]|sparkling|fortified|sweet|dessert) wine|ros[eé]|"
                                                    r"production method - skin contact white wine", x, re.I))
    gr = _tag_vals(tags, "Grape - ")
    gr = [g for g in gr if not re.search(r"blend|southern|northern|other|spanish|french|italian|red\b|white\b", g, re.I)]
    return dict(title=t, wine=_strip_producer(t, prod) if prod else t, producer=prod, sec=sec, grapes=", ".join(gr) or None)


# --- Vintry: vendor = producer ----------------------------------------------------------------------------
def _pre_vintry(p):
    if _skip_type(p) or "Spirits" in p["tags"] or LARGE_RX.search(p["title"]):
        return None
    v = clean_space(p.get("vendor") or "")
    sec = f"{p['type']} {' '.join(x for x in p['tags'] if re.search(r'^(?:red|white|rose|rosé|sparkling|orange|champagne)$', x, re.I))}"
    if not v or re.search(r"vintry", v, re.I):
        return dict(title=p["title"], wine=p["title"], producer=None, sec=sec)
    return dict(title=p["title"], wine=_strip_producer(p["title"], v), producer=v, sec=sec)


# --- PJ Wine: 'Producer Wine Region 2021' (vendor = distributor) -------------------------------------------
def _pre_pj(p):
    if _skip_type(p, r"\bsake\b|\bcider\b") or LARGE_RX.search(p["title"]):
        return None
    if "WINES" not in p["tags"] and not re.search(r"wine", p["type"] or "", re.I):
        return None
    return dict(title=p["title"], wine=p["title"], producer=None, sec=p["type"])


# --- Leon & Son: '2024 Producer Wine, Region, Country' (producer = a tag) ------------------------------------
def _pre_leon(p):
    if _skip_type(p, r"\bsake\b|\bcider\b|\bspirits?\b|^SP/|^LIQ|^BEER|event|class|mixed") or LARGE_RX.search(p["title"]):
        return None
    t = p["title"]
    a, y, b = _split_year(t)
    body = b if y and not a else t
    prod = _tag_prefix(body, p["tags"])
    if prod:
        rest = body[len(prod):].lstrip()
        wine = _comma_head(rest[1:] if rest.startswith(",") else rest)
        parts = [x.strip() for x in rest.split(",")]
        if not rest.startswith(",") and len(parts) >= 4:  # 'Producer Les Referts, Puligny-Montrachet 1er Cru, Region, Country'
            wine = f"{parts[0]}, {parts[1]}"
    else:
        parts = [x.strip() for x in body.split(",")]
        if len(parts) >= 4:                            # 'Producer, Wine, Region, Country'
            prod, wine = parts[0], parts[1]
        else:
            wine = _comma_head(body)
    if not _tidy(wine) or _n(_tidy(wine)) in COUNTRY_WORDS:
        return None
    return dict(title=t, wine=wine, producer=prod,
                sec=(p["type"] or "").replace("RW/", "red ").replace("WW/", "white ").replace("SW/", "sparkling ")
                .replace("OTHER/", ""))


# --- Thirst: 'Producer, "Wine" 2023 [1.5L - MAG]' (vendor = producer) ---------------------------------------
def _pre_thirst(p):
    if _skip_type(p, r"subscription|club|membership"):
        return None
    t = p["title"]
    if "," in t:
        prod, wine = t.split(",", 1)
    else:
        prod, wine = p.get("vendor"), _strip_producer(t, p.get("vendor") or "")
    wine = re.sub(r"\[[^\]]*\]", " ", wine).replace('"', "")
    return dict(title=t, wine=wine, producer=(prod or "").strip() or None, sec=p["type"])


# --- Slope Cellars: 'Producer Wine 2023' (vendor = shop) -----------------------------------------------------
def _pre_slope(p):
    if _skip_type(p, r"\bsake\b|\bcider\b|\bcan\b|gift box|\bkit\b"):
        return None
    tags = p["tags"]
    if any(re.search(r"spirit|liquor|sake|cider|accessor|gift", t, re.I) for t in tags):
        return None
    sec = " ".join(t for t in tags if re.search(r"^(?:red|white|ros[eé]|sparkling|orange|sweet-fortified|skin contact)$", t, re.I))
    return dict(title=p["title"], wine=p["title"], producer=None, sec=sec)


SHOPS = {
    "chambers": _shop("chambers", _pre_chambers, in_stock=True),
    "flatiron": _shop("flatiron", _pre_flatiron, in_stock=True),
    "crush": _shop("crush", _pre_crush, in_stock=True),
    "verve": _shop("verve", _pre_verve, in_stock=True),
    "67": _shop("67", _pre_67, in_stock=True),
    "convive": _shop("convive", _pre_convive, formats=(750, 1500)),
    "parcelle": _shop("parcelle", _pre_parcelle, in_stock=True, formats=(375, 500, 750)),
    "vino": _shop("vino", _pre_vino, in_stock=True, formats=(375, 500, 750, 1500)),
    "therapy": _shop("therapy", _pre_therapy, in_stock=True, formats=(375, 500, 750, 1500)),
    "pure": _shop("pure", _pre_pure, in_stock=True, formats=(375, 500, 750, 1500)),
    "community": _shop("community", _pre_community, in_stock=True, formats=(750, 1000, 1500)),
    "vintry": _shop("vintry", _pre_vintry, in_stock=True, formats=(375, 500, 750)),
    "pj": _shop("pj", _pre_pj, formats=(375, 500, 750)),
    "leon": _shop("leon", _pre_leon, in_stock=True, formats=(375, 500, 750, 1500)),
    "thirst": _shop("thirst", _pre_thirst, formats=(375, 500, 750, 1000, 1500)),
    "slope": _shop("slope", _pre_slope, formats=(375, 500, 750, 1000, 1500)),
}


# ==========================================================================
# 2. "websearch_results.html" shops (Union Square, Mister Wright, Beacon)
# ==========================================================================
WS_MAX_PAGES = 40


def b30_websearch_fetch(list_url: str) -> bytes:
    """All wines, 100 per page (the sites ask for a 30 s Crawl-delay, which _sleep_for respects).
    Keeps only the item blocks (from one name link to the next)."""
    m = re.match(r"https?://[^/]+", list_url)
    base = f"{m.group(0)}/websearch_results.html?sortby=winery&l=100&item_type=wine"
    s = requests.Session()
    items, pages = [], 1
    page = 1
    while page <= min(pages, WS_MAX_PAGES):
        url = f"{base}&page={page}"
        _sleep_for(url)
        r = _get(url, s)
        r.raise_for_status()
        t = r.text
        pm = re.search(r"Page \d+ of (\d+)", t)
        pages = int(pm.group(1)) if pm else pages
        pos = [x.start() for x in re.finditer(r"class=['\"]rebl15['\"]", t)]
        if not pos:
            break
        for a, b in zip(pos, pos[1:] + [pos[-1] + 6000]):
            seg = t[a:b]
            cut = seg.find("Add to Cart")
            items.append(seg[: cut + 40] if cut > 0 else seg[:4000])
        page += 1
    return json.dumps({"source": base, "items": items}, ensure_ascii=False).encode()


WS_SKIP = re.compile(r"\b(?:sake|soju|cider|cans?|4 pack|pack|box|bag in box|non[- ]?alc|alcohol[- ]free|"
                     r"dealcoholi[sz]ed|vermouth|gift|set)\b", re.I)


def _websearch(name: str, skip: str | None = None, formats=(750,)):
    formats = set(formats)

    def imp(venue_id: str, raw: bytes) -> list[WineRow]:
        items = []
        for seg in json.loads(raw)["items"]:
            sp = _soup("<a " + seg)
            a = sp.find("a")
            title = clean_space(html.unescape(a.get_text(" ", strip=True))) if a else ""
            txt = clean_space(sp.get_text(" ", strip=True))
            img = sp.find("img", alt=re.compile(r"wine|champagne|sparkling|ros", re.I))
            colour = img["alt"] if img else ""
            prices = re.findall(r"\$\s?(\d{1,3}(?:,\d{3})*(?:\.\d\d)?)", txt)
            if not title or not prices:
                continue
            if WS_SKIP.search(title) or (skip and re.search(skip, title, re.I)) or NOT_WINE_EN.search(title) \
                    or _is_not_wine(title):
                continue
            vm = re.search(r"Varietal:\s*(.+?)(?:\s+(?:Country|Region|Our price|Current price|Original price)\b|$)", txt)
            items.append((title, colour, float(prices[-1].replace(",", "")), vm.group(1) if vm else None))
        names = [_clean_name(re.sub(r"\([^)]*\)", " ", t)) for t, *_ in items]
        splitter = ProducerSplitter([n for n in names if " - " not in n])
        rows: list[WineRow] = []
        for (title, colour, price, grapes), cn in zip(items, names):
            fm = re.search(r"\(([^)]*)\)\s*$", title)
            fmt = _format(fm.group(1)) if fm else 750
            if fm and re.search(r"^\s*750\s*$", fm.group(1)):
                fmt = 750
            if fmt not in formats:
                continue
            guessed = False
            if " - " in cn:
                producer, wine = [x.strip() for x in cn.split(" - ", 1)]
            else:
                g = guess_producer(cn)
                if g and _n(cn).startswith(_n(g)):
                    producer, wine = g, _strip_producer(cn, g)
                else:
                    wine, producer, guessed = splitter.split(cn)
                    if producer:
                        wine, producer = _fix_guess(wine, producer)
            producer = _tidy(producer) if producer else None
            wine = _clean_name(wine)
            if not producer or not wine:
                continue
            section = _sec(colour)
            if section in ("Wine", "White", "Red", "Rosé") and _sec(title) in ("Champagne", "Sparkling", "Sweet & fortified"):
                section = _sec(title) if section == "Wine" or re.search(r"champagne|sparkling|cr[eé]mant|prosecco|cava\b|"
                                                                         r"port\b|sherry|madeira|sauternes", title, re.I) else section
            if section == "Wine":
                section = _sec(title)
            m = YEAR_RX.search(re.sub(r"\([^)]*\)", " ", title))
            r = _row(venue_id, section, wine, producer, f"{title} | {colour} | ${price}", price=price,
                     vintage_src=m.group(1) if m else "", fmt=fmt, grapes=grapes)
            if guessed:
                r.flags.append("producer_guess")
            rows.append(r)
        return rows

    imp.__name__ = f"b30_ws_{name}"
    return imp


WEBSEARCH = {
    "unionsquare": _websearch("unionsquare"),
    "misterwright": _websearch("misterwright", formats=(750, 1000, 1500)),
    "beacon": _websearch("beacon", formats=(375, 500, 750, 1000, 1500)),
}


# ==========================================================================
# 3. Pour Wines (Lightspeed / Ecwid instant site): one page per style, colour from the style
# ==========================================================================
POUR_STYLES = {"Bubbly-c163101289": "Sparkling", "Crisp-c163106792": "White", "Mellow-c163106793": "White",
               "Plush-c163096784": "White", "Roses-c163202285": "Rosé", "Bright-c163101290": "Red",
               "Velvety-c163096547": "Red", "Bold-c163097781": "Red", "Sweet-c163202284": "Sweet"}


def b30_pour_fetch(list_url: str) -> bytes:
    m = re.match(r"https?://[^/]+", list_url)
    s = requests.Session()
    items = []
    for cat, colour in POUR_STYLES.items():
        for off in range(0, 600, 60):
            url = f"{m.group(0)}/products/{cat}" + (f"?offset={off}" if off else "")
            _sleep_for(url)
            sp = _soup(_get(url, s).text)
            cells = sp.select(".grid-product")
            new = 0
            for c in cells:
                t, pr = c.select_one(".grid-product__title"), c.select_one(".grid-product__price")
                if t:
                    it = {"cat": colour, "title": clean_space(t.get_text(" ")), "price": pr.get_text(" ", strip=True) if pr else "",
                          "sold_out": bool(re.search(r"sold out|out of stock", c.get_text(" "), re.I))}
                    if it not in items:
                        items.append(it)
                        new += 1
            if len(cells) < 60 or not new:
                break
    return json.dumps({"source": list_url, "items": items}, ensure_ascii=False).encode()


POUR_TAGS = re.compile(r"(?:\s+(?:[A-Z]{3,}|FWM)(?:\s*/\s*[A-Z]{3,}\s*)*)+\s*$")


def b30_pour(venue_id: str, raw: bytes) -> list[WineRow]:
    items = json.loads(raw)["items"]
    names = []
    for it in items:
        t = POUR_TAGS.sub("", html.unescape(it["title"])).strip()
        names.append(t)
    splitter = ProducerSplitter([_clean_name(n) for n in names if "," not in n])
    rows: list[WineRow] = []
    seen = set()
    for it, t in zip(items, names):
        if it.get("sold_out") or NOT_WINE_EN.search(t) or _is_not_wine(t) or CASE_RX.search(t):
            continue
        guessed = False
        if "," in t:
            a, b = [x.strip() for x in t.split(",", 1)]
            ga, gb = guess_producer(a), guess_producer(b)
            if gb and _n(gb) == _n(b) and not (ga and _n(ga) == _n(a)):
                producer, wine = b, a                     # 'Terre Siciliane Frappato, Santa Tresa'
            else:
                producer, wine = a, b
        else:
            cn = _clean_name(t)
            g = guess_producer(cn)
            if g and _n(cn).startswith(_n(g)):
                producer, wine = g, _strip_producer(cn, g)
            else:
                wine, producer, guessed = splitter.split(cn)
                if producer:
                    wine, producer = _fix_guess(wine, producer)
        wine = _clean_name(wine)
        if not producer or not wine:
            continue
        sec = it["cat"]
        if sec == "White" and re.search(r"\borange\b", t, re.I):
            sec = "Orange"
        price = parse_price(it["price"].replace(",", ""))
        fmt = _format(t)
        key = (wine, producer, fmt)
        if not price or key in seen or fmt not in (750, 1000):
            continue
        seen.add(key)
        r = _row(venue_id, sec, wine, _tidy(producer), f"{it['title']} | {it['cat']} | {it['price']}", price=price,
                 vintage_src=(YEAR_RX.search(t).group(1) if YEAR_RX.search(t) else ""), fmt=fmt)
        if guessed:
            r.flags.append("producer_guess")
        rows.append(r)
    return rows


# ==========================================================================
# 4. Royal Wine Merchants (Lightspeed eCom: '?format=json' on the category pages)
# ==========================================================================
def b30_lightspeed_fetch(list_url: str) -> bytes:
    base = list_url.rstrip("/")
    s = requests.Session()
    out, pages, page = [], 1, 1
    while page <= min(pages, 60):
        url = f"{base}/page{page}.html?format=json&limit=100" if page > 1 else f"{base}/?format=json&limit=100"
        _sleep_for(url)
        r = _get(url, s)
        r.raise_for_status()
        c = r.json().get("collection") or {}
        pages = int(c.get("pages") or 1)
        prods = c.get("products") or []
        if isinstance(prods, dict):
            prods = list(prods.values())
        for x in prods:
            out.append({"title": x.get("title"), "price": (x.get("price") or {}).get("price"),
                        "available": x.get("available"), "desc": clean_space(x.get("description") or "")[:300]})
        page += 1
    return json.dumps({"source": list_url, "products": out}, ensure_ascii=False).encode()


DESC_COLOUR = re.compile(r"\b((?:red|white|ros[eé]|orange|sparkling|dessert|fortified|skin[- ]contact) wine|"
                         r"pet[- ]nat|champagne)\b", re.I)


def b30_royal(venue_id: str, raw: bytes) -> list[WineRow]:
    prods = json.loads(raw)["products"]
    items = []
    for x in prods:
        t = clean_space(html.unescape(x.get("title") or ""))
        if not t or NOT_WINE_EN.search(t) or _is_not_wine(t) or CASE_RX.search(t) or LARGE_RX.search(t) \
                or re.search(r"\b(?:combo|pack|sake)\b", t, re.I):
            continue
        items.append((x, t, _clean_name(t)))
    splitter = ProducerSplitter([cn for _, _, cn in items])
    rows: list[WineRow] = []
    for x, t, cn in items:
        g = guess_producer(cn)
        guessed = False
        if g and _n(cn).startswith(_n(g)):
            producer, wine = g, _strip_producer(cn, g)
        else:
            wine, producer, guessed = splitter.split(cn)
            if producer:
                wine, producer = _fix_guess(wine, producer)
        wine = _clean_name(wine)
        price = x.get("price")
        fmt = _format(t)
        if not producer or not wine or not price or fmt not in (375, 500, 750, 1000):
            continue
        sec = _sec(t)
        if sec == "Wine":
            m = DESC_COLOUR.search(x.get("desc") or "")
            sec = _sec(m.group(1).replace("skin", "orange skin")) if m else "Wine"
        y = YEAR_RX.search(t)
        r = _row(venue_id, sec, wine, _tidy(producer), f"{t} | {price}", price=float(price),
                 vintage_src=y.group(1) if y else "", fmt=fmt)
        if guessed:
            r.flags.append("producer_guess")
        rows.append(r)
    return rows


# ==========================================================================
# 5. Square Online shops (Magazzino, Vine Wine): the store's own product API (/app/store/api/...)
# ==========================================================================
def b30_square_fetch(list_url: str) -> bytes:
    page_url = _split_urls(list_url)[0]
    host = re.match(r"https?://[^/]+", page_url).group(0)
    s = requests.Session()
    _sleep_for(page_url)
    t = _get(page_url, s).text
    om = re.search(r"https://(\d+)\.cdn\d*\.editmysite\.com", t) or re.search(r'"user":\{"id":"?(\d+)', t)
    owner = om.group(1)
    site = re.search(r'"catalogSiteId":"(\d+)"', t).group(1)
    api = f"{host}/app/store/api/v28/editor/users/{owner}/sites/{site}"
    cats, page, pages = {}, 1, 1
    while page <= min(pages, 10):                       # category names: the colour of each product
        _sleep_for(api)
        r = _get(f"{api}/categories?page={page}&per_page=100", s)
        if r.status_code != 200:
            break
        d = r.json()
        pages = int(((d.get("meta") or {}).get("pagination") or {}).get("total_pages") or 1)
        for c in d.get("data") or []:
            cats[c.get("id")] = c.get("name")
            cats[str(c.get("site_category_id"))] = c.get("name")
        page += 1
    out, page, pages = [], 1, 1
    while page <= min(pages, 40):
        url = f"{api}/products?page={page}&per_page=100"
        _sleep_for(url)
        r = _get(url, s)
        r.raise_for_status()
        d = r.json()
        pages = int(((d.get("meta") or {}).get("pagination") or {}).get("total_pages") or 1)
        for x in d.get("data") or []:
            out.append({"name": x.get("name"), "desc": (x.get("short_description") or "")[:400],
                        "price": (x.get("price") or {}).get("low"), "high": (x.get("price") or {}).get("high"),
                        "sold_out": bool((x.get("badges") or {}).get("out_of_stock")),
                        "alcoholic": x.get("is_alcoholic"),
                        "cats": sorted({cats[c] for c in x.get("categoryIds") or [] if cats.get(c)})})
        page += 1
    return json.dumps({"source": list_url, "products": out}, ensure_ascii=False).encode()


LOWER_WORDS = {"de", "du", "des", "la", "le", "les", "di", "del", "della", "dei", "da", "do", "dos", "et", "e", "y",
               "von", "van", "zu", "en", "sur", "of", "the", "and", "a", "al", "aux", "au"}


KEEP_CAPS = {"VDT", "VDF", "IGT", "IGP", "DOC", "DOCG", "AOC", "AOP", "DO", "GG", "NV", "BDB", "PX", "VV", "TIN", "II",
             "III", "IV", "USA"}


def _uncaps(s: str) -> str:
    """'MAS FOULAQUIER L'OISEAU' -> 'Mas Foulaquier L'Oiseau' (short codes like VDT, IGT, DOC stay)."""
    out = []
    for i, w in enumerate(s.split()):
        lw = w.lower()
        if i and lw in LOWER_WORDS:
            out.append(lw)
        elif w in KEEP_CAPS:
            out.append(w)
        else:
            out.append(re.sub(r"(^|[-'’(])(\w)", lambda m: m.group(1) + m.group(2).upper(), lw))
    return " ".join(out)


def b30_square(venue_id: str, raw: bytes) -> list[WineRow]:
    prods = json.loads(raw)["products"]
    items = []
    for x in prods:
        t = clean_space(html.unescape(x.get("name") or ""))
        ct = " ".join(x.get("cats") or [])
        if re.search(r"spirit|liquor|sake|cider|beer|gift|merch|magnum|large", ct, re.I):
            continue
        if not t or x.get("sold_out") or NOT_WINE_EN.search(t) or _is_not_wine(t) or CASE_RX.search(t) \
                or LARGE_RX.search(t) or re.search(r"\b(?:sake|cider|spirit)\b", t, re.I):
            continue
        items.append((x, t))
    splitter = ProducerSplitter([_clean_name(t) for _, t in items])
    rows: list[WineRow] = []
    for x, t in items:
        guessed = False
        m = re.match(r"^(?P<p>[^‘'“\"]+?)\s+[‘'“\"](?P<w>.+?)[’'”\"](?P<rest>.*)$", t)
        a, yy, bb = _split_year(t)
        if yy and a and bb:                              # 'PRODUCER 2023 'WINE' GRAPE'
            producer, wine = a, re.sub(r"(?<!\w)['‘’“”\"]|['‘’“”\"](?!\w)", " ", bb)
        elif m:
            producer, wine = m.group("p"), f"{m.group('w')} {m.group('rest')}"
            wine = wine.replace("‘", " ").replace("’", " ")
        else:
            cn = _clean_name(t)
            g = guess_producer(cn)
            if g and _n(cn).startswith(_n(g)):
                producer, wine = g, _strip_producer(cn, g)
            else:
                wine, producer, guessed = splitter.split(cn)
                if producer:
                    wine, producer = _fix_guess(wine, producer)
        wine = _clean_name(re.sub(r"(?<!\w)['‘’“”\"]|['‘’“”\"](?!\w)", " ", wine))
        if sum(c.isupper() for c in t) > 0.9 * max(1, sum(c.isalpha() for c in t)):   # Vine Wine: capitals
            wine, producer = _uncaps(wine), _uncaps(producer or "")
        price = x.get("price")
        fmt = _format(t)
        if not producer or not wine or not price or fmt not in (375, 500, 750, 1000):
            continue
        head = clean_space(_soup(x.get("desc") or "").get_text(" "))[:120]
        hm = re.search(r"[–—-]\s*([A-Za-zé /&-]{3,30}?)(?:\s{2,}|\s+[A-Z][a-z]+ [A-Z]|$)", head)
        colours = [c for c in x.get("cats") or [] if re.fullmatch(r"red|white|ros[eé]|orange|sparkling|champagne|"
                                                                  r"sweet|dessert|fortified|pet.?nat", c, re.I)]
        sec = _sec(colours[0]) if len(set(colours)) == 1 else _sec(hm.group(1)) if hm else "Wine"
        if sec == "Wine":
            sec = _sec(f"{t} {head[:60]}")
        y = YEAR_RX.search(t)
        r = _row(venue_id, sec, wine, _tidy(producer), f"{t} | {head[:60]} | {price}", price=float(price),
                 vintage_src=y.group(1) if y else "", fmt=fmt)
        if guessed:
            r.flags.append("producer_guess")
        rows.append(r)
    return rows


REGION_IMPORTERS = {
    **{f"b30_shop_{k}": v for k, v in SHOPS.items()},
    **{f"b30_ws_{k}": v for k, v in WEBSEARCH.items()},
    "b30_pour": b30_pour,
    "b30_royal": b30_royal,
    "b30_square": b30_square,
}

REGION_FETCHERS = {
    "b30_shopify": b30_shopify_fetch,
    "b30_websearch": b30_websearch_fetch,
    "b30_pour": b30_pour_fetch,
    "b30_lightspeed": b30_lightspeed_fetch,
    "b30_square": b30_square_fetch,
}
