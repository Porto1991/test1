"""Importers for wine shops and venue wine lists added in the second census.

Every importer has the usual signature ``fn(venue_id, raw) -> list[WineRow]``
and is registered in ``SHOP_IMPORTERS``. Sources that need more than one HTTP
request (paginated shops) also have a fetcher in ``SHOP_FETCHERS``:
``fn(list_url) -> bytes``. A fetcher downloads every page politely (same UA as
fetch.py, 1.5 s between requests, robots.txt checked for each URL) and returns
one JSON blob that the matching importer parses.

Generic importers come first (Shopify, WooCommerce Store API, PrestaShop,
text PDFs), then venue-specific parsers. Wine only: spirits, beer, food, gift
boxes, accessories and events are skipped.
"""
from __future__ import annotations

import html as htmllib
import json
import re
import subprocess
import tempfile
import time
from urllib.parse import urljoin, urlparse, urlencode, parse_qsl, urlunparse

import requests
from bs4 import BeautifulSoup

from .fetch import UA, TIMEOUT, allowed_by_robots
from .model import WineRow
from .textutil import clean_space, find_format, find_vintage, parse_price, strip_accents

PAUSE = 1.5          # seconds between two requests to the same shop
MAX_PAGES = 60       # hard stop for every paginated fetcher


# ==========================================================================
# Shared helpers
# ==========================================================================
def _soup(raw: bytes | str) -> BeautifulSoup:
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    return BeautifulSoup(raw, "lxml")


class Blocked(Exception):
    """robots.txt disallows the URL, or the site refuses the bot (403/429)."""


def _get(url: str, session: requests.Session | None = None, **kw) -> requests.Response:
    if not allowed_by_robots(url):
        raise Blocked(f"robots.txt disallows {url}")
    r = (session or requests).get(url, headers={"User-Agent": UA}, timeout=TIMEOUT, **kw)
    if r.status_code in (401, 403, 429):
        raise Blocked(f"HTTP {r.status_code} for {url}")
    return r


def _text(html: str | None) -> str:
    if not html:
        return ""
    return clean_space(BeautifulSoup(html, "lxml").get_text(" "))


def _norm(s: str) -> str:
    return strip_accents((s or "").lower())


# Words that mark a product that is not a bottle of wine.
NOT_WINE_RX = re.compile(
    r"\b(gin|rum|rhum|whisk(?:e)?y|vodka|grappa|grappe|amaro|amari|liquore|liquori|distillat\w*|"
    r"acquavite|brandy|cognac|armagnac|calvados|tequila|mezcal|cacha[cç]a|bitter|vermouth|"
    r"sidro|cidre|cider|americano|nocino|liqueur|limoncello|mirto|creme de|chartreuse|ratafia|cointreau|caffe|moka|"
    r"birra|birre|beer|sake|soft drink|a[nñ]ejo|spirits?|liquor|"
    r"box|confezion\w*|cassett\w*|scatol\w*|gift ?card|buono regalo|carta regalo|regalo|regali|"
    r"selezione \d|kit|pack|scorta|cofanetto|degustazion\w*|corso|corsi|evento|eventi|serata|"
    r"aperitivo q&a|biglietto|ingresso|abbonamento|"
    r"olio|aceto|pasta|biscott\w*|cioccolat\w*|panettone|pandoro|gastronomia|miele|confettur\w*|"
    r"bicchier\w*|calic[ei] riedel|decanter|cavatappi|tappo|tappi|accessori\w*|oggettistica|oggetti|rinfrescatore|wine saver|"
    r"spedizione)\b", re.I)


# A single bottle sold in its own box is still a bottle of wine.
PACKED_RX = re.compile(r"\b(?:con|in|e)\s+(?:scatola|astuccio|cassetta(?: di)?(?: legno)?|confezione(?: regalo| legno)?)\b|"
                       r"\bconfezione legno\b|\bcassetta legno\b", re.I)


WINE_HINT_RX = re.compile(
    r"\bvin[oiu]?\b|\bvini\b|\bwine|\bdocg?\b|\bigt\b|\bigp\b|\baoc\b|\bdop\b|champagne|spumant|bollicin|franciacorta|prosecco|"
    r"\btrento\b|cr[eé]mant|\bcava\b|\bbrut\b|pas dos|passito|\brosso\b|\bbianco\b|\brosato\b|\borange\b|macerat|"
    r"barolo|barbaresco|brunello|chianti|amarone|valpolicella|bolgheri|nebbiolo|sangiovese|barbera|dolcetto|aglianico|"
    r"primitivo|montepulciano|cesanese|verdicchio|vermentino|fiano|greco|falanghina|chardonnay|sauvignon|riesling|pinot|"
    r"merlot|cabernet|syrah|grenache|chenin|gamay|tempranillo|malvasia|moscato|lambrusco|etna|cannonau|trebbiano|"
    r"grillo|frappato|nerello|lagrein|teroldego|ribolla|friulano|garganega|soave|lugana|timorasso|bourgogne|bordeaux|"
    r"chablis|sancerre|beaujolais|rioja|\bmagnum\b|\b75\s?cl\b|\b0[.,]75\b", re.I)


def _looks_like_wine(*texts: str) -> bool:
    """Positive check for mixed shops (food, gifts, tea, merchandise next to wine)."""
    return any(WINE_HINT_RX.search(_norm(t or "")) for t in texts)


def _is_not_wine(*texts: str) -> bool:
    return any(NOT_WINE_RX.search(PACKED_RX.sub(" ", _norm(t or ""))) for t in texts)


DASH_SPLIT = re.compile(r"\s+-\s+|\s*[–—]\s*")
YEAR_ONLY = re.compile(r"^(?:19|20)\d{2}(?:\s*/\s*(?:19|20)?\d{2})?$|^s\.?\s?a\.?$|^n\.?v\.?$", re.I)
FORMAT_ONLY = re.compile(r"^\(?\s*(?:\d+(?:[.,]\d+)?\s*(?:l|lt|cl|ml)|magnum|jeroboam|mathusalem)\s*\)?$", re.I)


def _split_title_producer(title: str) -> tuple[str, str | None]:
    """'Wine - Denomination - 2021 - Producer' -> (wine, producer).

    Producer is the last dash-separated part that is not a vintage/format.
    """
    parts = [p.strip() for p in DASH_SPLIT.split(title) if p.strip()]
    if len(parts) < 2:
        return title, None
    for i in range(len(parts) - 1, 0, -1):
        if YEAR_ONLY.match(parts[i]) or FORMAT_ONLY.match(parts[i]):
            continue
        prod = parts[i]
        wine = " - ".join(parts[:i] + parts[i + 1:])
        return wine, prod
    return title, None


LITRE_RX = re.compile(r"(?<![\d.,])(\d{1,2}(?:[.,]\d{1,3})?)\s*(l|lt|litri|litro|cl|ml)\b\.?", re.I)


def _format(s: str) -> int:
    """Bottle size in ml: '0,75L', '1.5 lt', '37,5 cl', '750ml', 'Magnum'."""
    s = s or ""
    for m in LITRE_RX.finditer(s):
        n = float(m.group(1).replace(",", "."))
        unit = m.group(2).lower()
        ml = n * (10 if unit == "cl" else 1 if unit == "ml" else 1000)
        if unit == "ml" and n < 100:
            continue
        if 180 <= ml <= 18000:
            return int(round(ml))
    m = re.search(r"\b(\d{3,4})\s*ml\b", s, re.I)
    if m and 180 <= int(m.group(1)) <= 18000:
        return int(m.group(1))
    s2 = LITRE_RX.sub(" ", s)
    ml = find_format(s2)
    return ml if 180 <= ml <= 18000 else 750


def _row(venue_id, section, wine, producer, raw, price=None, glass=None, vintage_src=None,
         fmt_src=None, region=None, grapes=None, fmt=None) -> WineRow:
    wine = clean_space(wine)
    producer = clean_space(producer) or None if producer else None
    flags = []
    if not producer:
        flags.append("producer_missing")
    if price is None and glass is None:
        flags.append("price_missing")
    return WineRow(
        venue_id=venue_id, section=section or "", wine=wine, producer=producer,
        vintage=find_vintage(vintage_src if vintage_src is not None else wine),
        format_ml=fmt or _format(fmt_src if fmt_src is not None else wine),
        price_bottle=price, price_glass=glass, region=region, grapes=grapes,
        raw=clean_space(raw)[:400], flags=flags,
    )


def _section_from_words(*texts: str) -> str:
    t = _norm(" ".join(t or "" for t in texts))
    for words, name in [
        (("champagne",), "Champagne"),
        (("spumant", "bollicin", "metodo classico", "franciacorta", "frizzant", "prosecco", "sparkling",
          "rifermentat", "pet nat", "pet-nat", "cremant"), "Bollicine"),
        (("rosat", "rose", "rosé", "rosè", "cerasuolo"), "Rosati"),
        (("orange", "macerat"), "Orange"),
        (("passito", "dolce", "dessert", "liquoros", "fortificat", "porto", "marsala", "sherry",
          "moscato"), "Dolci"),
        (("bianc", "white", "blanc"), "Bianchi"),
        (("ross", "red", "rouge", "nero"), "Rossi"),
    ]:
        if any(w in t for w in words):
            return name
    return "Vini"


# ==========================================================================
# 1. Shopify (public /products.json)
# ==========================================================================
def _shopify_base(list_url: str) -> str:
    p = urlparse(list_url)
    m = re.match(r"(/collections/[^/?#]+)", p.path)
    path = m.group(1) if m and not m.group(1).endswith("/all") else ""
    return f"{p.scheme}://{p.netloc}{path}/products.json"


def shopify_fetch(list_url: str) -> bytes:
    """All products of a Shopify shop (or of one collection), compacted."""
    base = _shopify_base(list_url)
    out = []
    s = requests.Session()
    for page in range(1, MAX_PAGES + 1):
        if page > 1:
            time.sleep(PAUSE)
        r = _get(f"{base}?limit=250&page={page}", s)
        r.raise_for_status()
        prods = r.json().get("products", [])
        if not prods:
            break
        for p in prods:
            out.append({
                "title": p.get("title"), "vendor": p.get("vendor"), "type": p.get("product_type"),
                "tags": p.get("tags"), "handle": p.get("handle"),
                "body": _text(p.get("body_html"))[:600],
                "variants": [{"title": v.get("title"), "price": v.get("price"),
                              "available": v.get("available")} for v in p.get("variants", [])],
            })
        if len(prods) < 250:
            break
    return json.dumps({"source": base, "products": out}, ensure_ascii=False).encode()


def _shopify_products(raw: bytes) -> list[dict]:
    d = json.loads(raw)
    prods = d.get("products", [])
    # Accept the raw Shopify format too (body_html / product_type).
    for p in prods:
        if "type" not in p:
            p["type"] = p.get("product_type")
            p["body"] = _text(p.get("body_html"))[:600]
    return prods


def _shopify_generic(venue_id: str, raw: bytes, producer_fn, skip_fn=None, wine_fn=None) -> list[WineRow]:
    rows: list[WineRow] = []
    for p in _shopify_products(raw):
        title = clean_space(p["title"])
        ptype = p.get("type") or ""
        tags = p.get("tags") or []
        if isinstance(tags, str):
            tags = [t.strip() for t in tags.split(",")]
        if _is_not_wine(title, ptype) or (skip_fn and skip_fn(p, title, tags)):
            continue
        if _format(title) == 700:          # 70 cl = spirits/liqueurs
            continue
        if not _looks_like_wine(ptype, " ".join(tags), title, p.get("body", "")[:200]):
            continue
        wine, producer = producer_fn(p, title)
        if wine_fn:
            wine = wine_fn(wine)
        section = _section_from_words(ptype)
        if section == "Vini":
            section = _section_from_words(title, " ".join(tags))
        variants = p.get("variants") or [{"title": "Default Title", "price": None}]
        for v in variants:
            vt = (v.get("title") or "").strip()
            price = parse_price(v.get("price") or "")
            if not price:
                price = None
            extra = "" if vt.lower() in ("default title", "") else vt
            vsrc = extra if find_vintage(extra) else title
            rows.append(_row(venue_id, section, wine + (f" ({extra})" if extra and not find_vintage(extra) else ""),
                             producer, f"{title} | {p.get('vendor')} | {ptype} | {vt} | {v.get('price')}",
                             price=price, vintage_src=vsrc, fmt_src=f"{title} {extra}"))
    return rows


def _vendor_producer(shop_names: tuple[str, ...]):
    """Producer = vendor unless the vendor is the shop or a distributor."""
    def fn(p, title):
        vendor = clean_space(p.get("vendor") or "")
        if vendor and _norm(vendor) not in shop_names and "," not in vendor:
            return title, vendor
        return _split_title_producer(title)
    return fn


def shopify(venue_id: str, raw: bytes) -> list[WineRow]:
    """Generic Shopify: vendor if it is not the shop, else 'Wine - Producer' title."""
    def fn(p, title):
        vendor = clean_space(p.get("vendor") or "")
        wine, prod = _split_title_producer(title)
        if prod:
            return wine, prod
        return title, vendor or None
    return _shopify_generic(venue_id, raw, fn)


def shopify_vendor(venue_id: str, raw: bytes) -> list[WineRow]:
    """Shopify shops whose vendor field is the producer (Vino al Vino, Il Secco)."""
    return _shopify_generic(venue_id, raw, _vendor_producer(()),
                            skip_fn=lambda p, t, tags: "spirit" in _norm(p.get("type") or ""))


def shopify_title_dash(venue_id: str, raw: bytes) -> list[WineRow]:
    """Shopify shops with 'Wine ... - Producer' titles (Vinoir, Hic, Enoteca Simone)."""
    def fn(p, title):
        wine, prod = _split_title_producer(title)
        vendor = clean_space(p.get("vendor") or "")
        vn = re.sub(r"[^a-z0-9 ]", "", _norm(vendor))
        if prod and vn and len(vn) > 3 and not re.search(r"enoteca|shop|vari\b|vargros|hic", vn):
            pn = re.sub(r"[^a-z0-9 ]", "", _norm(prod))
            if vn.split()[0] not in pn and pn.split()[-1] not in vn:
                # suffix is not the vendor ('... 2018 Gran Cru - Saint Emillon'): if the
                # vendor's words are in the title, that is the producer
                m = re.search(r"\b" + r"\W+".join(map(re.escape, vendor.split())) + r"\b", wine, re.I)
                if m:
                    return clean_space(wine[:m.start()] + " " + wine[m.end():]) + " - " + prod, m.group(0)
        if prod:
            return wine, prod
        if vendor and not re.search(r"enoteca|shop|vari\b|vargros|hic", vendor, re.I):
            return title, vendor.title() if vendor.isupper() else vendor
        return title, None
    return _shopify_generic(venue_id, raw, fn)


UPPER_TOKEN = re.compile(r"^[A-ZÀ-Ý'’]{2,}(?:-[A-ZÀ-Ý'’]{2,})*$")


def _strip_upper_prefix(title: str) -> str:
    """'FRIULI-VENEZIA GIULIA Vigna Petrussa - ...' -> 'Vigna Petrussa - ...'.

    If the upper-case run reaches the dash ('LOMBARDIA DOMM - Rosé'), the last
    upper-case word is the producer and is kept.
    """
    toks = title.split(" ")
    i = 0
    while i < len(toks) and UPPER_TOKEN.match(toks[i]):
        i += 1
    if i == 0:
        return title
    if i < len(toks) and toks[i] in ("-", "–"):
        i -= 1
    return " ".join(toks[i:]) if i < len(toks) else title


def shopify_bottega(venue_id: str, raw: bytes) -> list[WineRow]:
    """Bottega dell'Arte del Vino: 'REGIONE Produttore - Vino 2022 0,75L'."""
    def fn(p, title):
        t = _strip_upper_prefix(title)
        t = re.sub(r"\s+\d+[.,]\d+\s*L\b\s*$", "", t)        # trailing "0,75L"
        parts = DASH_SPLIT.split(t, maxsplit=1)
        if len(parts) == 2:
            return parts[1], parts[0]
        return t, None

    def skip(p, title, tags):
        tl = [_norm(x) for x in tags]
        if "distillato" in tl or "gastronomia" in tl or any(x.startswith("gastro") for x in tl):
            return True
        # Wine has a bottle-size tag (0.75L, 1.5L ...) or the 'vino' tag.
        return not ("vino" in tl or any(re.fullmatch(r"\d+(?:\.\d+)?l", x) for x in tl))
    rows = _shopify_generic(venue_id, raw, fn, skip)
    for r in rows:      # the bottle size is a tag/title suffix like "0,5L"
        r.format_ml = _format(r.raw.split(" | ")[0])
    return rows


# ==========================================================================
# 2. WooCommerce Store API (/wp-json/wc/store/v1/products)
# ==========================================================================
def woo_store_fetch(list_url: str) -> bytes:
    """Every product of a WooCommerce shop through the public Store API."""
    p = urlparse(list_url)
    base = f"{p.scheme}://{p.netloc}/wp-json/wc/store/v1/products"
    out = []
    s = requests.Session()
    for page in range(1, MAX_PAGES + 1):
        if page > 1:
            time.sleep(PAUSE)
        r = _get(f"{base}?per_page=100&page={page}", s)
        if r.status_code == 400:          # past the last page
            break
        r.raise_for_status()
        if "json" not in r.headers.get("content-type", ""):
            raise Blocked(f"Store API answered with {r.headers.get('content-type')} (bot challenge?)")
        prods = r.json()
        if not prods:
            break
        for x in prods:
            out.append({
                "name": htmllib.unescape(x.get("name") or ""),
                "permalink": x.get("permalink"),
                "price": x.get("prices", {}).get("price"),
                "minor": x.get("prices", {}).get("currency_minor_unit", 2),
                "categories": [htmllib.unescape(c["name"]) for c in x.get("categories", [])],
                "tags": [htmllib.unescape(t["name"]) for t in x.get("tags", [])],
                "brands": [htmllib.unescape(b["name"]) for b in x.get("brands", []) or []],
                "attributes": {a["name"]: [t["name"] for t in a.get("terms", [])] for a in x.get("attributes", [])},
                "short": _text(x.get("short_description"))[:500],
                "desc": _text(x.get("description"))[:800],
                "in_stock": x.get("is_in_stock"),
            })
        if len(prods) < 100:
            break
    return json.dumps({"source": base, "products": out}, ensure_ascii=False).encode()


PRODUCER_ATTRS = re.compile(r"produttore|cantina|azienda|producer|winery|brand|marca|maison|domaine", re.I)
YEAR_TOKEN = re.compile(r"^(?:19|20)\d{2}$")
# Capitalised words that start/end many titles but are not producers.
GENERIC_WORDS = {
    "champagne", "franciacorta", "trentodoc", "trento", "doc", "docg", "igt", "brut", "extra", "rosé", "rose",
    "barolo", "barbaresco", "brunello", "chianti", "amarone", "prosecco", "valpolicella", "bolgheri", "rosso",
    "bianco", "vino", "pinot", "nero", "grigio", "chardonnay", "sauvignon", "merlot", "langhe", "etna", "riserva",
    "classico", "superiore", "magnum", "satèn", "saten", "dosaggio", "zero", "nature", "pas", "dosé", "blanc",
    "de", "noirs", "blancs", "millesimato", "cuvée", "cuvee", "grand", "cru", "premier", "1er", "gran", "selezione",
    "alto", "adige", "sicilia", "toscana", "montalcino", "di", "del", "della", "metodo", "spumante", "vintage",
    "lambrusco", "nebbiolo", "barbera", "dolcetto", "moscato", "vermentino", "primitivo", "aglianico", "greco",
    "fiano", "falanghina", "ribolla", "gialla", "friulano", "lugana", "soave", "gewurztraminer", "riesling",
    "rosato", "il", "la", "le", "i", "sassicaia", "tignanello", "ornellaia", "rioja", "bourgogne", "chablis",
    "friuli", "collio", "cabernet", "franc", "montepulciano", "abruzzo", "trebbiano", "sangiovese", "syrah",
    "kerner", "sylvaner", "muller", "müller", "thurgau", "rulander", "ruländer", "gewürztraminer", "traminer",
    "aromatico", "grillo", "nero d'avola", "cannonau", "sardegna", "piemonte", "veneto", "lombardia", "puglia",
    "campania", "marche", "verdicchio", "pecorino", "passerina", "malvasia", "teroldego", "lagrein", "schiava",
    "refosco", "schioppettino", "glera", "valdobbiadene", "conegliano", "cartizze", "asti", "alba", "dogliani",
    "roero", "arneis", "gavi", "cortese", "timorasso", "erbaluce", "ghemme", "gattinara", "valtellina", "sforzato",
    "sfursat", "oltrepò", "oltrepo", "pavese", "cuvée", "reserve", "réserve", "brut", "nature", "rosè", "and",
    "pantelleria", "trentino", "maremma", "montefalco", "sagrantino", "taurasi", "irpinia", "salento",
    "igp", "dop", "aoc", "bio", "biologico", "naturale", "orange", "anfora", "rosso", "bianco", "fondatore",
}
LINK_WORDS = {"di", "de", "del", "della", "dei", "d'", "da", "&", "e", "et", "la", "le", "il", "von", "van", "des", "du"}


def _plausible_producer(cand: str) -> bool:
    words = cand.split()
    if not words or not words[0][0].isupper() or _norm(words[-1]) in LINK_WORDS:
        return False
    return not any(_norm(w) in GENERIC_WORDS for w in words if _norm(w) not in LINK_WORDS)


def _title_core(title: str) -> list[str]:
    t = re.sub(r"\(.*?\)", " ", title)
    t = LITRE_RX.sub(" ", t)
    return [w for w in t.split() if not YEAR_TOKEN.match(w) and w not in ("-", "–")]


def _producer_lexicon(titles: list[str]) -> tuple[set, set]:
    """Title prefixes / suffixes (1-4 words) shared by 2+ products of the shop."""
    from collections import Counter
    pre, suf = Counter(), Counter()
    for t in set(titles):
        toks = _title_core(t)
        for n in range(1, min(4, len(toks) - 1) + 1):
            pre[" ".join(toks[:n])] += 1
            suf[" ".join(toks[-n:])] += 1

    ok = _plausible_producer
    return ({c for c, k in pre.items() if k >= 2 and ok(c)}, {c for c, k in suf.items() if k >= 2 and ok(c)})


def _producer_from_text(title: str, desc: str, lex: tuple[set, set] = (set(), set())) -> tuple[str, str | None]:
    """Find which end of 'Wine Producer 2021' / 'Producer Wine' is the producer.

    1. the description says '... di/de/della <suffix or prefix of the title>';
    2. the prefix / suffix is shared by other products of the same shop.
    """
    toks = _title_core(title)
    if len(toks) < 2:
        return title, None
    d = " " + _norm(desc) + " "
    best = None
    pre, suf = lex
    for n in range(min(4, len(toks) - 1), 0, -1):
        if " ".join(toks[:n]) in pre:
            best = (" ".join(toks[:n]), "pre")
            break
        if " ".join(toks[-n:]) in suf:
            best = (" ".join(toks[-n:]), "suf")
            break
    if not best:
        for n in range(min(5, len(toks) - 1), 0, -1):
            for cand, side in ((" ".join(toks[-n:]), "suf"), (" ".join(toks[:n]), "pre")):
                if not _plausible_producer(cand):
                    continue
                c = re.escape(_norm(cand))
                if re.search(rf"(?:\bdi|\bde|\bd['’]|\bda|\bcantina|\btenuta|\bazienda|\bmaison|\bdomaine)\s*{c}\b", d):
                    best = (cand, side)
                    break
            if best:
                break
    if not best:
        return title, None
    cand, side = best
    words = cand.split()
    rest = toks[len(words):] if side == "pre" else toks[:-len(words)]
    wine = " ".join(rest)
    yr = find_vintage(title)
    return (f"{wine} {yr}" if yr and str(yr) not in wine else wine), cand


WOO_SKIP_CATS = re.compile(
    r"whisk|rum|tequila|gin\b|vodka|grappa|amari|amaro|liquor|vermouth|distillat|cognac|armagnac|brandy|"
    r"birr|beer|gastronom|food|aliment|olio|dolci|regal|gift|confezion|accessor|calic|bicchier|corsi|eventi|"
    r"spirit|sake|soft|acqua|caff", re.I)


def woo_store(venue_id: str, raw: bytes) -> list[WineRow]:
    """Generic WooCommerce Store API importer (blob from woo_store_fetch)."""
    prods = json.loads(raw)["products"]
    lex = _producer_lexicon([p["name"] for p in prods])
    rows = []
    for p in prods:
        name = clean_space(p["name"])
        cats = p.get("categories") or []
        if any(WOO_SKIP_CATS.search(c) for c in cats) and not any(re.search(r"\bvin|champagne|spumant|bollicin|franciacorta|trento", c, re.I) for c in cats):
            continue
        if _is_not_wine(name) or _format(name) == 700:
            continue
        if not _looks_like_wine(" ".join(cats), name, p.get("short", "")):
            continue
        producer, guessed = None, False
        for k, v in (p.get("attributes") or {}).items():
            if PRODUCER_ATTRS.search(k) and v:
                producer = v[0]
        if not producer and p.get("brands"):
            producer = p["brands"][0]
        wine = name
        if producer:
            w = re.sub(re.escape(producer), " ", name, flags=re.I)
            wine = clean_space(w) or name
        else:
            wine, producer = _producer_from_text(name, p.get("short", "") + " " + p.get("desc", ""), lex)
            guessed = bool(producer)
        price = None
        if p.get("price"):
            price = int(p["price"]) / (10 ** int(p.get("minor") or 2)) or None
        section = _section_from_words(" ".join(cats))
        if section == "Vini":
            section = _section_from_words(name, p.get("short", ""))
        r = _row(venue_id, section, wine, producer, f"{name} | {', '.join(cats)} | {p.get('price')}",
                 price=price, vintage_src=name, fmt_src=name)
        if guessed:
            r.flags.append("producer_guessed")
        rows.append(r)
    return rows


# ==========================================================================
# 3. PrestaShop category pages (product-miniature markup)
# ==========================================================================
CHALLENGE_RX = re.compile(r"One moment, please|Just a moment|cf-challenge|challenge-platform|captcha", re.I)


def _get_page(url: str, session: requests.Session) -> str:
    """GET with one slow retry when the host answers with a 'wait' page.

    Some hosts (Guerini, Vino Vino) serve a JS 'One moment, please' page when
    requests come too fast. We do not run the JS: we wait and try once more,
    then give up.
    """
    for attempt in range(2):
        r = _get(url, session)
        r.raise_for_status()
        if not CHALLENGE_RX.search(r.text[:20000]) or len(r.text) > 60000:
            return r.text
        time.sleep(20)
    raise Blocked(f"bot challenge page at {url}")


def _split_urls(list_url: str) -> list[str]:
    """list_url may hold several category URLs separated by ' | '."""
    return [u.strip() for u in list_url.split("|") if u.strip()]


def _with_param(url: str, **params) -> str:
    p = urlparse(url)
    q = dict(parse_qsl(p.query))
    q.update({k: str(v) for k, v in params.items()})
    return urlunparse(p._replace(query=urlencode(q)))


def prestashop_fetch(list_url: str) -> bytes:
    """All pages of one or more PrestaShop categories, products only."""
    s = requests.Session()
    out, seen, first = [], set(), True
    for cat_url in _split_urls(list_url):
        cat_name = None
        for page in range(1, MAX_PAGES + 1):
            if not first:
                time.sleep(PAUSE * 2)
            first = False
            html = _get_page(_with_param(cat_url, resultsPerPage=100, page=page), s)
            soup = _soup(html)
            if cat_name is None:
                h = soup.select_one("h1")
                cat_name = clean_space(h.get_text()) if h else cat_url
            arts = soup.select("article.js-product-miniature, article.product-miniature")
            new = [a for a in arts if a.get("data-id-product") not in seen]
            if not new:
                break
            seen.update(a.get("data-id-product") for a in new)
            out.append(f'<section data-cat="{htmllib.escape(cat_name)}">' + "".join(str(a) for a in new) + "</section>")
            nxt = soup.select_one(".pagination a.next, .pagination a[rel=next]")
            if not nxt:
                break
    return ("<html><body>" + "".join(out) + "</body></html>").encode()


def prestashop(venue_id: str, raw: bytes) -> list[WineRow]:
    """PrestaShop 1.7+/8 product miniatures: title, brand (=producer), price."""
    soup = _soup(raw)
    blocks = soup.select("section[data-cat]") or [soup]
    rows = []
    for blk in blocks:
        cat = blk.get("data-cat") if blk is not soup else (clean_space(soup.h1.get_text()) if soup.h1 else "")
        for a in blk.select("article.js-product-miniature, article.product-miniature"):
            t = a.select_one(".product-title")
            if not t:
                continue
            title = clean_space(t.get_text())
            if _is_not_wine(title, cat) or _format(title) == 700:
                continue
            b = a.select_one(".product-brand")
            producer = clean_space(b.get_text()) if b else None
            pe = a.select_one(".product-price")
            price = None
            if pe is not None:
                price = parse_price(pe.get("content") or pe.get_text())
            region = a.select_one(".product-category-name")
            region = clean_space(region.get_text()) if region else None
            wine = title
            if producer:
                w = clean_space(re.sub(r"\s*\b" + re.escape(producer) + r"\b\s*", " ", title, flags=re.I))
                wine = w or title
            wine = clean_space(re.sub(r"^(magnum|jeroboam|mezza bottiglia|mezza)\s+", "", wine, flags=re.I)) or wine
            sec = _section_from_words(cat)
            if sec == "Vini":
                sec = _section_from_words(title)
            rows.append(_row(venue_id, sec, wine, producer, f"{title} | {producer} | {region} | {price}",
                             price=price, vintage_src=title, fmt_src=title, region=region))
    return rows


# ==========================================================================
# 4. Text PDFs
# ==========================================================================
def _pdf_text(raw: bytes, layout: bool | str = True, first: int | None = None, last: int | None = None,
              crop: tuple[float, float, float, float] | None = None) -> str:
    """pdftotext wrapper (optionally a page range and a crop box in points)."""
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(raw)
        f.flush()
        # layout=True -> -layout, "raw" -> -raw (content-stream order), False -> default
        cmd = ["pdftotext"] + (["-raw"] if layout == "raw" else ["-layout"] if layout else [])
        if first:
            cmd += ["-f", str(first)]
        if last:
            cmd += ["-l", str(last)]
        if crop:
            x, y, w, h = crop
            cmd += ["-x", str(int(x)), "-y", str(int(y)), "-W", str(int(w)), "-H", str(int(h))]
        out = subprocess.run(cmd + [f.name, "-"], capture_output=True)
    return out.stdout.decode("utf-8", errors="replace")


def _pdf_pages(raw: bytes) -> int:
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(raw)
        f.flush()
        out = subprocess.run(["pdfinfo", f.name], capture_output=True).stdout.decode(errors="replace")
    m = re.search(r"Pages:\s+(\d+)", out)
    return int(m.group(1)) if m else 0


PRICE_LINE = re.compile(r"^(?:€\s*)?(\d{1,4}(?:[.,]\d{1,2})?)\s*(?:€|euro)?$", re.I)
TOC_LINE = re.compile(r"(?:-{4,}|\.{4,}|…{2,})\s*\d+\s*$")


def _is_heading(line: str) -> bool:
    letters = [c for c in line if c.isalpha()]
    return bool(letters) and all(c.isupper() for c in letters) and not re.search(r"\d", line) and "," not in line


REGIONS = {
    "piemonte", "valle d'aosta", "valle d’aosta", "lombardia", "liguria", "veneto", "trentino", "alto adige",
    "trentino alto adige", "trentino-alto adige", "friuli", "friuli venezia giulia", "emilia romagna",
    "emilia-romagna", "toscana", "umbria", "marche", "lazio", "abruzzo", "molise", "campania", "puglia",
    "basilicata", "calabria", "sicilia", "sardegna", "francia", "spagna", "germania", "austria", "portogallo",
    "borgogna", "bordeaux", "champagne", "loira", "rodano", "alsazia", "jura", "slovenia", "usa", "california",
}


def _is_region(s: str) -> bool:
    s = _norm(s).split("-")[0].strip()
    return s in REGIONS


def _split_name_commas(name: str) -> tuple[str, str | None, str | None]:
    """'Barolo DOCG ‘Conteisa’ 2019, Gaja, Piemonte' -> (wine, producer, region)."""
    parts = [p.strip() for p in name.split(",") if p.strip()]
    if len(parts) == 1:
        return name, None, None
    wine, producer = parts[0], parts[1]
    region = ", ".join(parts[2:]) or None
    if _is_region(producer) and not region:
        # 'Valpolicella Superiore DOC 2018 Dal Forno, Veneto'
        region = producer
        m = re.search(r"\b(?:19|20)\d{2}\b\s+(.+)$", wine)
        producer = m.group(1) if m else None
        if m:
            wine = wine[:m.end() - len(m.group(1))].strip()
    if producer:
        yr = re.search(r"\s*\b(?:19|20)\d{2}\s*$", producer)          # 'Vega Sicilia Unico 1998'
        if yr:
            wine += " " + yr.group(0).strip()
            producer = producer[:yr.start()].strip()
    return wine, producer, region


def cantine_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Cantine Milano / Cantine A' Mare: centred blocks
    'Denominazione ‘Etichetta’ 2021, Produttore, Regione' / grapes / (notes) / price.
    Upper-case lines are sections; 'Wine experience' flights are skipped;
    the 'al calice' section gives glass prices."""
    lines = [clean_space(l) for l in _pdf_text(raw).splitlines()]
    rows: list[WineRow] = []
    section, sub, glass, block = "", None, False, []
    for line in lines:
        if not line or TOC_LINE.search(line):
            continue
        m = PRICE_LINE.match(line)
        if m:
            if block:
                text = " ".join(block)
                if not re.search(r"percorso|degustazione|experience", text, re.I):
                    name = block[0]
                    wine, producer, region = _split_name_commas(name)
                    grapes = next((b for b in block[1:] if not b.startswith("(")), None)
                    price = parse_price(m.group(1))
                    rows.append(_row(venue_id, section, wine, producer, " | ".join(block + [line]),
                                     price=None if glass else price, glass=price if glass else None,
                                     vintage_src=name, fmt_src=name + " " + sub_or(sub), region=region or sub,
                                     grapes=grapes))
            block = []          # a number without a block is a page number
            continue
        if _is_heading(line) and not block:
            if glass and not (line.startswith("VINI") and not re.search(r"CALICE|GLASS", line)):
                sub = line.title()
                continue
            if re.match(r"(VINI|CHAMPAGNE|SPUMANTI|PROSECCO|COLLEZIONE|ULTIME|SELEZIONE|WINE EXPERIENCE|"
                        r"PRESTIGE|BOLLICINE|MEZZE|GRANDI FORMATI|MAGNUM)", line):
                section, sub = line.title(), None
                glass = bool(re.search(r"CALICE|GLASS", line))
            else:
                sub = line.title()
            continue
        if _is_heading(line):                 # heading right after a block w/o price
            block = []
            sub = line.title()
            continue
        block.append(line)
    return [r for r in rows if r.producer or r.vintage or "DOC" in r.wine.upper() or "IGT" in r.wine.upper()]


ALCH_ITEM = re.compile(r"^(?P<name>.*?)\s*(?P<year>(?:19|20)\d{2}|s\.\s?a\.?|n\.\s?v\.?)\s+(?P<price>\d{1,4}(?:[.,]\d{1,2})?)\s*€?$", re.I)
ALCH_TOP = re.compile(r"^(VINI|LE ETICHETTE|LA NOSTRA|IL FUORICLASSE|I BIANCHI|I ROSSI|CHAMPAGNE$|SPUMANTI|"
                      r"BOLLICINE|DI MEZZE|LE MEZZE)")


def alchimia_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """L'Alchimia wine list (pdftotext -raw keeps words whole).

    Glass / favourites / half bottles: 'Etichetta – Produttore 2021 45'.
    Main list: a producer line, then 'Etichetta 2021 45' lines.
    """
    lines = [clean_space(l) for l in _pdf_text(raw, layout="raw").splitlines()]
    rows: list[WineRow] = []
    section = sub = ""
    producer = None
    pending: list[str] = []
    grapes_for: WineRow | None = None
    for line in lines:
        if not line or TOC_LINE.search(line) or re.fullmatch(r"\d{1,2}", line):
            continue
        if line.startswith("(") and line.endswith(")"):
            if grapes_for is not None and not grapes_for.grapes:
                grapes_for.grapes = line.strip("() ")
            elif pending:                      # glass list: grapes come before the price
                pending.append(line)
            continue
        m = ALCH_ITEM.match(line)
        if m and section:
            dash_mode = bool(re.search(r"calice|etichette|mezze|fuoriclasse|selezione", section, re.I))
            glass = bool(re.search(r"calice", section, re.I))
            texts = [p for p in pending if not p.startswith("(")]
            grapes = next((p.strip("() ") for p in pending if p.startswith("(")), None)
            name = m.group("name")
            if dash_mode:
                full = clean_space(" ".join(texts + [name]))
                parts = re.split(r"\s+[–-]\s+|,\s+(?=[A-Z])", full)
                wine, prod = (" – ".join(parts[:-1]), parts[-1]) if len(parts) > 1 else (full, None)
                if full.endswith("–") or full.endswith("-"):
                    wine, prod = full.rstrip("–- "), None
            else:
                if name and texts:
                    producer = clean_space(" ".join(texts))
                wine = name or (texts[-1] if texts else "")
                prod = producer
            price = parse_price(m.group("price"))
            yr = m.group("year")
            r = _row(venue_id, section, f"{wine} {yr}" if yr[0].isdigit() else wine, prod, line if not texts else " | ".join(texts + [line]),
                     price=None if glass else price, glass=price if glass else None,
                     fmt=(375 if re.search(r"mezze|half", section, re.I) and not LITRE_RX.search(line) else None),
                     fmt_src=line, region=sub or None,
                     grapes=grapes)
            rows.append(r)
            grapes_for = r
            pending = []
            continue
        grapes_for = None
        if _is_heading(line) or re.match(r"^[A-Z'’ \-]+,\s*\w+\s*/", line):
            if re.search(r"mezze", section, re.I) and re.search(r"\bWINES?\b", line) and not line.startswith("VINI DA"):
                sub = line.title()                   # sub-sections of the half-bottle list
            elif ALCH_TOP.match(line) and not (line.startswith("DI MEZZE") and "Mezze" in section):
                section, sub, producer = line.title(), "", None
            elif not re.search(r"\b(WINES?|BY THE GLASS|BOTTLES|SELECTION)\b", line):
                sub = line.split(",")[0].title()
            pending = []
            continue
        pending.append(line)
    return rows


LINEA_TYPE = re.compile(r"^(?P<name>.*?)\s{3,}(?P<type>bianco|rosso|rosato|macerato|passito|orange|bollicin\w*|"
                        r"frizzante|spumante|rifermentato|ramato|dolce)\s*$", re.I)


def linearetta_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Linearetta 'carta vini': two columns of cards per page
    (name + type / notes / producer + vintage / region + abv / grapes + price).
    Each page is cut in two halves; only pages with a text layer are read
    (most pages of the current edition are images, so they yield nothing)."""
    rows: list[WineRow] = []
    for page in range(1, _pdf_pages(raw) + 1):
        for x in (0, 297):
            text = _pdf_text(raw, first=page, last=page, crop=(x, 0, 298, 842))
            lines = [l.rstrip() for l in text.splitlines() if l.strip()]
            for i, l in enumerate(lines):
                m = re.match(r"^\s*(?P<prod>\S.*?)\s{2,}(?P<year>(?:19|20)\d{2}|s\.?\s?a\.?)\s*$", l)
                if not m or i + 2 >= len(lines):
                    continue
                reg = re.match(r"^\s*(?P<region>\S.*?)\s{2,}(?P<abv>\d{1,2}(?:[.,]\d)?)\s*%\s*$", lines[i + 1])
                pr = re.match(r"^\s*(?P<grapes>\S.*?)\s{2,}(?P<price>\d{1,4})\s*€\s*$", lines[i + 2])
                if not (reg and pr):
                    continue
                name_parts, sect = [], ""
                for j in range(i - 1, -1, -1):
                    t = LINEA_TYPE.match(lines[j])
                    if t:
                        name_parts.insert(0, t.group("name").strip())
                        sect = t.group("type").title()
                        # wrapped name lines above ('Scodovacca -' / 'Refosco dal')
                        k = j - 1
                        while k >= 0 and not re.search(r"€\s*$|%\s*$", lines[k]) and len(lines[k].strip()) < 25 \
                                and not re.search(r"\s{3,}", lines[k].strip()) and not LINEA_TYPE.match(lines[k]):
                            if re.fullmatch(r"\s*(bianco|rosso|rosato)\s*", lines[k], re.I):
                                break
                            name_parts.insert(0, lines[k].strip())
                            k -= 1
                        break
                if not name_parts:
                    continue
                wine = clean_space(" ".join(name_parts))
                year = m.group("year")
                rows.append(_row(venue_id, sect, f"{wine} {year}" if year[0].isdigit() else wine,
                                 m.group("prod"), " | ".join(x.strip() for x in [wine, l, lines[i + 1], lines[i + 2]]),
                                 price=parse_price(pr.group("price")), region=reg.group("region"),
                                 grapes=pr.group("grapes")))
    return rows



# ==========================================================================
# 5. HTML wine lists (venue sites)
# ==========================================================================
WINE_SECTION_RX = re.compile(r"bollicin|spumant|champagne|bianc|ross|rosat|macerat|orange|dessert|dolc|passit|"
                             r"vin[io]|wine|calice|glass|franciacorta|bubbles", re.I)
NON_WINE_SECTION_RX = re.compile(r"cocktail|birr|beer|spirit|distillat|amari|gin\b|food|cucina|antipast|primi|"
                                 r"secondi|dolci della|dessert menu|caff|soft|analcol|acqua|tagliere", re.I)


def elementor_price_list(venue_id: str, raw: bytes) -> list[WineRow]:
    """Elementor 'price list' widgets, grouped by accordion/tab title or heading.

    Title 'Produttore - VINO' (Bar Sensa) and description
    'uve - annata - zona'. 'Calice 15' prices are glass prices.
    """
    soup = _soup(raw)
    rows = []
    for item in soup.select(".elementor-price-list-item"):
        sec_el = item.find_parent("details")
        if sec_el is not None:
            t = sec_el.select_one(".e-n-accordion-item-title-text, summary")
            section = clean_space(t.get_text()) if t else ""
        else:
            h = item.find_previous(["h2", "h3", "h4"])
            section = clean_space(h.get_text()) if h else ""
        if NON_WINE_SECTION_RX.search(section) and not WINE_SECTION_RX.search(section):
            continue
        title_el = item.select_one(".elementor-price-list-title")
        if not title_el:
            continue
        title = clean_space(title_el.get_text())
        price_txt = clean_space(item.select_one(".elementor-price-list-price").get_text()) \
            if item.select_one(".elementor-price-list-price") else ""
        d = item.select_one(".elementor-price-list-description")
        desc = clean_space(d.get_text()) if d else ""
        if _is_not_wine(title):
            continue
        producer, wine = None, title
        parts = re.split(r"\s+[-–]\s+", title, maxsplit=1)
        if len(parts) == 2:
            producer, wine = parts
        dparts = [x.strip() for x in re.split(r"\s+[-–]\s+", desc)]
        grapes = dparts[0] if dparts and dparts[0] else None
        region = dparts[-1] if len(dparts) > 2 else None
        price = parse_price(price_txt)
        glass = bool(re.search(r"calice|glass|bicchiere", price_txt + " " + section, re.I))
        vint = next((x for x in dparts if re.fullmatch(r"(?:19|20)\d{2}", x)), None)
        rows.append(_row(venue_id, section.title(), wine + (f" {vint}" if vint else ""), producer,
                         f"{title} | {price_txt} | {desc}", price=None if glass else price,
                         glass=price if glass else None, fmt_src=title, region=region, grapes=grapes,
                         vintage_src=f"{wine} {vint or desc}"))
    return rows


def gutenverse_list(venue_id: str, raw: bytes) -> list[WineRow]:
    """La Cantina di Manuela: <h2> sections ('Vini bianchi'), each wine an
    <h6> 'NOME  2024  PRODUTTORE' followed by an <h2> with grapes/region.
    No prices on the page."""
    soup = _soup(raw)
    rows = []
    for h6 in soup.find_all("h6"):
        title = h6.get_text(" ").replace("\xa0", " ").strip()
        if not title or re.search(r"©|diritti|copyright|cookie|privacy", title, re.I):
            continue
        # the section heading is the nearest previous h2 whose text has no 'Uve:'
        section = ""
        for h2 in h6.find_all_previous("h2"):
            t = clean_space(h2.get_text())
            if t and "uve:" not in t.lower() and len(t) < 40:
                section = t
                break
        if NON_WINE_SECTION_RX.search(section) and not WINE_SECTION_RX.search(section):
            continue
        desc = ""
        for h2 in h6.find_all_next("h2", limit=3):
            t = clean_space(h2.get_text(" "))
            if "uve" in t.lower() or "regione" in t.lower():
                desc = t
                break
        m = re.match(r"^(?P<wine>.*?)\s+(?P<year>(?:19|20)\d{2}|s\.?\s?a\.?)\s+(?P<prod>.+)$", clean_space(title))
        if m:
            wine, producer, year = m.group("wine"), m.group("prod"), m.group("year")
            wine = f"{wine} {year}" if year[0].isdigit() else wine
        else:
            parts = re.split(r"\s{2,}", title)
            wine, producer = (" ".join(parts[:-1]), parts[-1]) if len(parts) > 1 else (title, None)
        grapes = re.search(r"Uve:\s*([^:]+?)(?:\s+Profumo:|\s+Sapore:|\s+Alcol|$)", desc)
        region = re.search(r"Regione:\s*([\w’' \-]+)", desc)
        rows.append(_row(venue_id, section, wine, producer, f"{title} | {desc[:200]}",
                         grapes=grapes.group(1).strip() if grapes else None,
                         region=region.group(1).strip() if region else None))
    return rows



def divi_pricelist(venue_id: str, raw: bytes) -> list[WineRow]:
    """Divi Supreme 'dsm_pricelist' items (Diciotto Sessantuno):
    title 'Etichetta (2020)', price '45Є', description 'uve ( Produttore )'.
    Section = previous <h3>, zone = previous <h4>/<h6>."""
    soup = _soup(raw)
    rows = []
    for it in soup.select(".dsm_pricelist_item_wrapper"):
        t = it.select_one(".dsm-pricelist-title")
        if not t:
            continue
        title = clean_space(t.get_text())
        pe = it.select_one(".dsm-pricelist-price")
        price_txt = clean_space(pe.get_text()) if pe else ""
        d = it.select_one(".dsm-pricelist-description")
        desc = clean_space(d.get_text(" ")) if d else ""
        h3 = it.find_previous(["h3", "h4"])
        section = clean_space(h3.get_text()) if h3 else ""
        if NON_WINE_SECTION_RX.search(section) and not WINE_SECTION_RX.search(section):
            continue
        h6 = it.find_previous(["h6"])
        zone = clean_space(h6.get_text()) if h6 else None
        if _is_not_wine(title):
            continue
        m = re.search(r"\(\s*([^()]+?)\s*\)\s*$", desc)
        producer = m.group(1) if m else None
        grapes = clean_space(desc[:m.start()]) if m else (desc or None)
        price = parse_price(price_txt.replace("Є", "€"))
        glass = bool(re.search(r"calice|glass", section + " " + price_txt, re.I))
        rows.append(_row(venue_id, section, title, producer, f"{title} | {price_txt} | {desc} | {zone}",
                         price=None if glass else price, glass=price if glass else None,
                         region=zone, grapes=grapes or None))
    return rows



def _js_unescape(s: str) -> str:
    """Undo JS single-quoted string escapes so the text is plain JSON again."""
    return re.sub(r"\\(.)", lambda m: {"\\": "\\", "'": "'"}.get(m.group(1), "\\" + m.group(1)), s)


def next_catalog_fetch(list_url: str) -> bytes:
    """Le7Viti: the Next.js page shows 24 bottles and pages in the browser;
    the whole catalogue is a JSON array inside one of the page's JS chunks.
    Download the page, then its chunks until the one holding the catalogue."""
    s = requests.Session()
    html = _get(list_url, s).text
    base = f"{urlparse(list_url).scheme}://{urlparse(list_url).netloc}"
    for src in dict.fromkeys(re.findall(r'src="(/_next/static/chunks/[\w.-]+\.js)"', html)):
        time.sleep(PAUSE / 2)
        js = _get(base + src, s).text
        if '"type":"bottle"' not in js:
            continue
        # Catalogue = JSON.parse('{"bulk":[...],"bottles":[...]}') inside the chunk.
        for m in re.finditer(r"JSON\.parse\('((?:[^'\\]|\\.)*)'\)", js):
            if '"type":"bottle"' not in m.group(1):
                continue
            data = json.loads(_js_unescape(m.group(1)))
            objs = [o for v in data.values() if isinstance(v, list) for o in v if isinstance(o, dict)]
            return json.dumps({"source": base + src, "products": objs}, ensure_ascii=False).encode()
    raise ValueError("catalogue chunk not found")


def next_catalog(venue_id: str, raw: bytes) -> list[WineRow]:
    """Le7Viti catalogue objects: name, producer, region, grape, year, size, price."""
    rows = []
    for o in json.loads(raw)["products"]:
        if o.get("type") != "bottle":          # 'bulk' = vino sfuso alla spina
            continue
        name = clean_space(o.get("name") or "")
        if _is_not_wine(name):
            continue
        yr = o.get("year")
        size = o.get("size") or ""
        r = _row(venue_id, _section_from_words(o.get("color") or "", o.get("style") or ""),
                 name if (not yr or str(yr) in name) else f"{name} {yr}", o.get("producer"),
                 f"{name} | {o.get('producer')} | {yr} | {size} | {o.get('price')}",
                 price=float(o["price"]) if o.get("price") else None, fmt_src=f"{name} {size}",
                 region=o.get("region"), grapes=", ".join(o.get("grape") or []) or None)
        if o.get("available") is False:
            r.flags.append("out_of_stock")
        rows.append(r)
    return rows



# --------------------------------------------------------------------------
# Ecwid storefront rendered server-side (Vitis on Duda): 60 products per
# category page and no server-side paging, so we read every leaf category.
# --------------------------------------------------------------------------
ECWID_SKIP = re.compile(r"BIRR|LIQUOR|DISTILL|GRAPP|WHISK|RUM|GIN\b|REGAL|GIFT|ACCESS", re.I)


def ecwid_fetch(list_url: str) -> bytes:
    s = requests.Session()
    p = urlparse(list_url)
    base = f"{p.scheme}://{p.netloc}"
    home = _get(list_url, s).text
    cats = sorted(set(re.findall(r'href="(/category/[A-Z0-9\-]+(?:/[A-Z0-9\-]+)?)"', home)))
    cats = [c for c in cats if not ECWID_SKIP.search(c)]
    leaves = [c for c in cats if not any(o.startswith(c + "/") for o in cats)]
    out, seen = [], set()
    for c in leaves:
        time.sleep(PAUSE)
        html = _get(base + c, s).text
        soup = _soup(html)
        cnt = soup.select_one(".pager__count-pages")
        cells = []
        for cell in soup.select(".grid-product"):
            w = cell.select_one(".grid-product__wrap")
            pid = w.get("data-product-id") if w else None
            if pid in seen:
                continue
            seen.add(pid)
            cells.append(str(cell))
        out.append(f'<section data-cat="{htmllib.escape(c)}" data-count="{htmllib.escape(cnt.get_text(strip=True) if cnt else "")}">'
                   + "".join(cells) + "</section>")
    return ("<html><body>" + "".join(out) + "</body></html>").encode()


def ecwid_grid(venue_id: str, raw: bytes) -> list[WineRow]:
    """Ecwid product grid; titles 'Produttore - Vino - 2020' (dash-separated)."""
    soup = _soup(raw)
    rows = []
    blocks = soup.select("section[data-cat]") or [soup]
    for blk in blocks:
        cat = blk.get("data-cat", "") if blk is not soup else ""
        if ECWID_SKIP.search(cat):
            continue
        for cell in blk.select(".grid-product"):
            t = cell.select_one(".grid-product__title")
            if not t:
                continue
            title = clean_space(t.get_text())
            if _is_not_wine(title):
                continue
            pe = cell.select_one(".grid-product__price")
            price = parse_price(pe.get_text()) if pe else None
            parts = [x for x in re.split(r"\s*-\s*", title) if x]
            year = None
            if parts and re.fullmatch(r"(?:19|20)\d{2}", parts[-1]):
                year = parts.pop()
            producer = parts[0] if len(parts) > 1 else None
            wine = " ".join(parts[1:]) if len(parts) > 1 else title
            if year:
                wine = f"{wine} {year}"
            segs = cat.strip("/").split("/")
            r = _row(venue_id, _section_from_words(segs[1] if len(segs) > 1 else ""), wine, producer,
                     f"{title} | {pe.get_text(strip=True) if pe else ''} | {cat}", price=price,
                     vintage_src=title, fmt_src=title, region=segs[2].title() if len(segs) > 2 else None)
            if "outOfStock" in " ".join(cell.get("class") or []):
                r.flags.append("out_of_stock")
            rows.append(r)
    return rows



# --------------------------------------------------------------------------
# Several static pages -> one blob
# --------------------------------------------------------------------------
def _decode(r: requests.Response) -> str:
    if r.encoding and "charset" in r.headers.get("content-type", "").lower():
        return r.content.decode(r.encoding, errors="replace")
    try:
        return r.content.decode("utf-8")
    except UnicodeDecodeError:
        return r.content.decode("cp1252", errors="replace")


def pages_fetch(list_url: str) -> bytes:
    """Fetch every URL of 'url1 | url2 | ...' and return them as one JSON blob."""
    s = requests.Session()
    pages = []
    for i, u in enumerate(_split_urls(list_url)):
        if i:
            time.sleep(PAUSE)
        r = _get(u, s)
        r.raise_for_status()
        pages.append({"url": u, "html": _decode(r)})
    return json.dumps({"pages": pages}, ensure_ascii=False).encode()


def _pages(raw: bytes) -> list[tuple[str, str]]:
    """(url, html) pairs from a pages_fetch blob, or one raw HTML page."""
    try:
        d = json.loads(raw)
        return [(p["url"], p["html"]) for p in d["pages"]]
    except (ValueError, KeyError, TypeError):
        try:
            return [("", raw.decode("utf-8"))]
        except UnicodeDecodeError:
            return [("", raw.decode("cp1252", errors="replace"))]


def rotondi_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """Vinicola Rotondi catalogue pages (WebSite X5): one <li> per wine,
    'Vino "Etichetta" annata 2020 - Produttore - Regione - €24,90;'."""
    rows = []
    for url, html in _pages(raw):
        soup = _soup(html)
        title = clean_space(soup.title.get_text()) if soup.title else url
        section = _section_from_words(url + " " + title)
        if "vecchie" in url:
            section = "Vecchie annate"
        elif "rossi" in url:
            section = "Rossi e rosati"
        for li in soup.select("ul.imBullet li"):
            text = clean_space(li.get_text(" ")).rstrip(";").strip()
            parts = [x.strip() for x in re.split(r"\s*-\s+|\s+-\s*", text) if x.strip()]
            if len(parts) < 2 or _is_not_wine(text):
                continue
            price = None
            pi = next((i for i, x in enumerate(parts) if "€" in x or "prezzo" in x.lower()), None)
            tail = []
            if pi is not None:
                price = parse_price(re.split(r"\(", parts[pi])[0]) if "€" in parts[pi] else None
                tail = parts[pi + 1:]
                parts = parts[:pi]
            fmt_txt = " ".join(x for x in parts if re.fullmatch(r"cl\.?\s*\d+", x, re.I))
            parts = [x for x in parts if not re.fullmatch(r"cl\.?\s*\d+", x, re.I)]
            region = producer = None
            if len(parts) >= 3:
                wine, producer, region = " - ".join(parts[:-2]), parts[-2], parts[-1]
            elif len(parts) == 2:
                if _is_region(parts[1]) or re.search(r"\b(doc|docg|igt)\b", parts[1], re.I):
                    wine, region = parts
                elif re.fullmatch(r"(?:19|20)\d{2}", parts[1]):
                    wine = " ".join(parts)
                else:
                    wine, producer = parts
            else:
                wine = parts[0]
            wine = re.sub(r"\bannata\s+", "", wine, flags=re.I)
            fmt = None
            m = re.search(r"cl\.?\s*(\d+(?:[.,]\d)?)", fmt_txt + " " + text, re.I)
            if m:
                fmt = int(float(m.group(1).replace(",", ".")) * 10)
            rows.append(_row(venue_id, section, wine, producer, text, price=price, region=region,
                             fmt=fmt if fmt and 180 <= fmt <= 18000 else None, fmt_src=text))
    return rows



def winemilano_fetch(list_url: str) -> bytes:
    """Wine Milano: /vini shows 24 cards and pages in the browser. Every
    producer page listed in the sitemap is server-rendered, so the union of
    /vini and the producer pages covers the catalogue."""
    s = requests.Session()
    p = urlparse(list_url)
    base = f"{p.scheme}://{p.netloc}"
    sm = _get(base + "/sitemap.xml", s).text
    urls = [list_url] + sorted(set(u for u in re.findall(r"<loc>([^<]+)</loc>", sm) if "/vini/produttore/" in u))
    pages = []
    for i, u in enumerate(urls):
        if i:
            time.sleep(PAUSE)
        r = _get(u, s)
        if r.status_code != 200:
            continue
        soup = _soup(r.text)
        cards = "".join(str(a) for a in soup.select('a[href^="/vino/"]'))
        pages.append({"url": u, "html": "<html><body>" + cards + "</body></html>"})
    return json.dumps({"pages": pages}, ensure_ascii=False).encode()


def winemilano(venue_id: str, raw: bytes) -> list[WineRow]:
    """Wine Milano product cards: producer (small caps), name, price, size chip."""
    rows, seen = [], set()
    for url, html in _pages(raw):
        for a in _soup(html).select('a[href^="/vino/"]'):
            href = a.get("href")
            if href in seen:
                continue
            spans = [clean_space(x.get_text()) for x in a.select("span.mt-4 > span, span.flex-col > span")]
            spans = [x for x in spans if x]
            if len(spans) < 2:
                continue
            seen.add(href)
            producer, name = spans[0], spans[1]
            price = next((parse_price(x) for x in spans[2:] if "€" in x), None)
            chip = " ".join(clean_space(x.get_text()) for x in a.find_all(string=re.compile(r"^\s*\d+(?:[.,]\d+)?\s*L\s*$")))
            wine = clean_space(re.sub(r"^" + re.escape(producer) + r"\s+", "", name, flags=re.I)) or name
            rows.append(_row(venue_id, _section_from_words(name + ' ' + href.replace('-', ' ')), wine, producer,
                             f"{producer} | {name} | {price} | {chip} | {href}", price=price,
                             vintage_src=name, fmt_src=f"{name} {chip or href.replace('-', ' ')}"))
    return rows



TSR_PRODUCT = re.compile(r'slug:"(?P<slug>[^"]+)",name_it:"(?P<name>(?:[^"\\]|\\.)*)".*?price_min:(?P<pmin>[\d.]+)'
                         r'(?:,price_max:(?P<pmax>[\d.]+))?,category_slug:"(?P<cat>[^"]+)"', re.S)


def tanstack_shop(venue_id: str, raw: bytes) -> list[WineRow]:
    """Il Vinaio di Furio (TanStack Start + Supabase): the page shows 12 cards
    but the hydration script ($R[..]={...}) carries every product of the
    category with name_it, price_min and category_slug. 'Nome – Produttore'."""
    html = raw.decode("utf-8", errors="replace")
    rows, seen = [], set()
    for m in TSR_PRODUCT.finditer(html):
        if m.group("cat") != "bottiglia" or m.group("slug") in seen:
            continue
        seen.add(m.group("slug"))
        name = clean_space(json.loads('"' + m.group("name") + '"'))
        if _is_not_wine(name):
            continue
        parts = re.split(r"\s+[–—]\s+|\s*[–—]\s*|-\s*(?=[A-Z][a-z]+\.?\s)", name)
        wine, producer = (parts[0], parts[-1]) if len(parts) > 1 else (name, None)
        m2 = None if producer else re.search(r"\s+((?:Az\.\s*Agr\.|Azienda)\s+.+)$", name)
        if m2:
            wine, producer = name[:m2.start()], m2.group(1).replace("Azienda ", "")
        if producer:
            producer = re.sub(r"^(?:Soc\.|Az\.)\s*Agr\.\s*", "", producer).strip()
        price = float(m.group("pmin"))
        rows.append(_row(venue_id, _section_from_words(name), clean_space(wine.strip("- ")), producer,
                         f"{name} | {price} | {m.group('slug')}", price=price or None))
    return rows



# --------------------------------------------------------------------------
# VirtueMart (Joomla) category lists (Malfassi Enoclub)
# --------------------------------------------------------------------------
def virtuemart_fetch(list_url: str) -> bytes:
    """Every page of one or more VirtueMart categories (200 per page; the
    page size is kept in the session, the pager links are '/results,201-400')."""
    s = requests.Session()
    pages, n = [], 0
    for cat in _split_urls(list_url):
        url = _with_param(cat, limit=200)
        seen = set()
        while url and url not in seen and len(seen) < MAX_PAGES:
            seen.add(url)
            if n:
                time.sleep(PAUSE)
            n += 1
            html = _get(url, s).text
            soup = _soup(html)
            items = "".join(str(d) for d in soup.select("div.product.vm-col"))
            h1 = soup.select_one(".browse-view h1")
            pages.append({"url": url, "html": f"<html><body><h1>{h1.get_text(strip=True) if h1 else ''}</h1>{items}</body></html>"})
            nxt = soup.select_one("ul.pagination li.active + li a[href]")
            url = urljoin(url, nxt["href"]) if nxt and "results," in nxt["href"] else None
    return json.dumps({"pages": pages}, ensure_ascii=False).encode()


def virtuemart(venue_id: str, raw: bytes) -> list[WineRow]:
    """VirtueMart product grid. Names are 'DENOMINAZIONE ETICHETTA PRODUTTORE'
    with no separator: the producer is guessed from words that end several
    names of the same shop (flag 'producer_guessed'). Prices of 0,00 are
    'not shown online' and become None."""
    items = []
    for url, html in _pages(raw):
        soup = _soup(html)
        cat = clean_space(soup.h1.get_text()) if soup.h1 else ""
        for d in soup.select("div.product.vm-col"):
            pn = d.select_one("input[name=pname]")
            a = d.select_one("a[title]")
            name = clean_space(pn["value"] if pn else (a["title"] if a else ""))
            if not name:
                continue
            pr = d.select_one(".PricesalesPrice, .vm-price-value")
            items.append((cat, name, parse_price(pr.get_text()) if pr else None))
    lex = _producer_lexicon([n.title() for _, n, _ in items])
    rows, seen = [], set()
    for cat, name, price in items:
        if (name, cat) in seen or _is_not_wine(name, cat):
            continue
        seen.add((name, cat))
        clean = re.sub(r"\b(mezza\s*(?:bt|bot|bottiglia)\.?|magnum|jeroboam)\b", " ", name, flags=re.I)
        wine, producer = _producer_from_text(clean_space(clean).title(), "", lex)
        r = _row(venue_id, _section_from_words(cat) if _section_from_words(cat) != "Vini" else _section_from_words(name),
                 name if not producer else clean_space(re.sub(re.escape(producer), " ", name, flags=re.I)),
                 producer, f"{name} | {cat} | {price}", price=price or None, vintage_src=name, fmt_src=name)
        if producer:
            r.flags.append("producer_guessed")
        rows.append(r)
    return rows



# --------------------------------------------------------------------------
# Feathers.js REST service behind a React shop (Enoteca Ricciardi)
# --------------------------------------------------------------------------
def feathers_fetch(list_url: str) -> bytes:
    """Published products from the public '/products' service the shop's
    own front end calls (Feathers paging: $limit / $skip)."""
    p = urlparse(list_url)
    base = f"{p.scheme}://{p.netloc}/products"
    s = requests.Session()
    out, skip = [], 0
    for page in range(MAX_PAGES):
        if page:
            time.sleep(PAUSE)
        r = _get(f"{base}?$limit=200&$skip={skip}&isPublished=true&_deleted=false", s)
        r.raise_for_status()
        d = r.json()
        data = d.get("data", [])
        out += [{k: x.get(k) for k in ("name", "producerName", "year", "bottleSize", "grossPrice", "type",
                                        "origCategory", "origSubcategory", "_regionRef", "_denominationRef",
                                        "grapesBlendTxt", "stocks")} for x in data]
        skip += len(data)
        if not data or skip >= d.get("total", 0):
            break
    return json.dumps({"source": base, "products": out}, ensure_ascii=False).encode()


def feathers_products(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    for x in json.loads(raw)["products"]:
        typ = (x.get("type") or "").lower()
        if typ not in ("wine", "spumante", "champagne") or _is_not_wine(x.get("name") or ""):
            continue
        name = clean_space(x.get("name") or "")
        yr = x.get("year")
        size = x.get("bottleSize") or ""
        r = _row(venue_id, _section_from_words(typ if typ != "wine" else (x.get("origSubcategory") or name)),
                 name if not yr else f"{name} {yr}", x.get("producerName"),
                 f"{name} | {x.get('producerName')} | {yr} | {size} | {x.get('grossPrice')}",
                 price=float(x["grossPrice"]) if x.get("grossPrice") else None, fmt_src=f"{name} {size}",
                 region=x.get("_regionRef"), grapes=x.get("grapesBlendTxt"))
        st = x.get("stocks") or {}
        if not any((v or 0) > 0 for v in st.values()):
            r.flags.append("out_of_stock")
        rows.append(r)
    return rows



# --------------------------------------------------------------------------
# Salesforce Commerce Cloud product grid (Signorvino). robots.txt asks for
# Crawl-delay: 5, so pages of 300 tiles are fetched 5 s apart.
# --------------------------------------------------------------------------
SFCC_ATTRS = ("item_name", "item_id", "price", "item_category2", "item_category3", "item_category4",
              "item_category5", "item_variant", "item_format", "item_availability", "item_vine_variety")


def sfcc_fetch(list_url: str) -> bytes:
    s = requests.Session()
    out, seen = [], set()
    for page in range(MAX_PAGES):
        if page:
            time.sleep(5)
        html = _get(_with_param(list_url, start=page * 300, sz=300), s).text
        soup = _soup(html)
        tiles = soup.select("div.product-tile div.analytics.product")
        new = 0
        for t in tiles:
            key = t.get("data-item_sfcc") or t.get("data-item_id")
            if key in seen:
                continue
            seen.add(key)
            new += 1
            out.append({a: t.get("data-" + a) for a in SFCC_ATTRS})
        if new == 0 or len(tiles) < 300:
            break
    return json.dumps({"source": list_url, "products": out}, ensure_ascii=False).encode()


def sfcc_tiles(venue_id: str, raw: bytes) -> list[WineRow]:
    """Signorvino tiles: data-item_name (label), item_category5 (producer),
    item_category2 (vintage), item_category3 (colour), item_format (litres)."""
    rows = []
    for x in json.loads(raw)["products"]:
        name = clean_space(htmllib.unescape(x.get("item_name") or ""))
        if not name or _is_not_wine(name):
            continue
        yr = x.get("item_category2")
        yr = yr if yr and re.fullmatch(r"(?:19|20)\d{2}", yr) else None
        prod = x.get("item_category5")
        prod = None if not prod or prod == "null" else prod.replace("_", " ")
        prod = prod.title() if prod and prod.isupper() else prod
        fmt = x.get("item_format") or ""
        color = x.get("item_category3") or ""
        r = _row(venue_id, _section_from_words({"red": "rosso", "white": "bianco", "rose": "rosato",
                                                "sparkling": "spumante"}.get(color, color) + " " + name),
                 f"{name} {yr}" if yr else name, prod,
                 f"{name} | {prod} | {yr} | {fmt} | {x.get('price')} | {x.get('item_variant')}",
                 price=parse_price(x.get("price") or "") or None, fmt_src=f"{name} {fmt} l",
                 region=x.get("item_category4") if x.get("item_category4") not in (None, "null") else None,
                 grapes=x.get("item_vine_variety"))
        if x.get("item_availability") and x["item_availability"] != "available":
            r.flags.append("out_of_stock")
        rows.append(r)
    return rows



# --------------------------------------------------------------------------
# WooCommerce category HTML (no Store API): Vino Vino dal 1921
# --------------------------------------------------------------------------
WOO_NON_WINE_CATS = re.compile(r"superalcolici|oggettistica|idea-regalo|freschi|ultimi-arrivi|fivi|biologico|"
                               r"nostre-importazioni|cidre|gastronom|liquor|birr", re.I)


def woo_html_fetch(list_url: str) -> bytes:
    """All wine categories of a WooCommerce shop, page by page.

    list_url: a shop URL; top-level categories come from the Yoast
    product_cat sitemap. Products are de-duplicated by post id."""
    s = requests.Session()
    p = urlparse(list_url)
    base = f"{p.scheme}://{p.netloc}"
    sm = _get_page(base + "/product_cat-sitemap.xml", s)
    cats = []
    for u in re.findall(r"<loc>([^<]+)</loc>", sm):
        path = urlparse(u).path.strip("/").split("/")
        if len(path) == 2 and path[0] in ("categoria-prodotto", "product-category") and not WOO_NON_WINE_CATS.search(path[1]):
            cats.append(u)
    cats.append(base + "/categoria-prodotto/grandi-formati/")
    out, seen, n = [], set(), 0
    for cat in cats:
        url = cat
        for page in range(1, MAX_PAGES + 1):
            time.sleep(PAUSE + 0.5)
            try:
                html = _get_page(url, s)
            except requests.HTTPError:
                break
            soup = _soup(html)
            items = []
            for li in soup.select("li.product"):
                pid = next((c for c in li.get("class", []) if c.startswith("post-")), None)
                if pid in seen:
                    continue
                seen.add(pid)
                items.append(str(li))
            out.append(f'<section data-cat="{htmllib.escape(cat)}">' + "".join(items) + "</section>")
            nxt = soup.select_one("a.next.page-numbers")
            if not nxt:
                break
            url = nxt["href"]
    return ("<html><body>" + "".join(out) + "</body></html>").encode()


def woo_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """WooCommerce loop items: <h2> title with the wine and, in a second
    <span>, the producer (Vino Vino). Prices are not published there."""
    soup = _soup(raw)
    rows = []
    for li in soup.select("li.product"):
        cls = " ".join(li.get("class", []))
        if re.search(r"product_cat-(superalcolici|oggettistica|idea-regalo)\b", cls):
            continue
        h = li.select_one(".woocommerce-loop-product__title")
        if not h:
            continue
        spans = [clean_space(x.get_text()) for x in h.find_all("span") if clean_space(x.get_text())]
        wine = spans[0] if spans else clean_space(h.get_text())
        producer = spans[1] if len(spans) > 1 else None
        if _is_not_wine(wine):
            continue
        pe = li.select_one(".price")
        price = parse_price(pe.get_text()) if pe else None
        m = re.search(r"product_cat-[\w-]+-(rossi|bianchi|rosati?|spumanti?|dolci|orange|champagne-c|cava|cremant|petnat)\b", cls)
        section = _section_from_words(m.group(1) if m else wine)
        if "grandi-formati" in cls and _format(wine) == 750 and not re.search(r"\b0[.,]75\b", wine):
            fmt = 1500 if re.search(r"magnum|1[.,]5", wine, re.I) else None
        else:
            fmt = None
        rows.append(_row(venue_id, section, wine, producer, f"{wine} | {producer} | {cls[:120]}",
                         price=price, fmt=fmt))
    return rows


def sub_or(x):
    return x or ""


# ==========================================================================
# Registry
# ==========================================================================
SHOP_IMPORTERS = {
    "shopify": shopify,
    "shopify_vendor": shopify_vendor,
    "shopify_title_dash": shopify_title_dash,
    "shopify_bottega": shopify_bottega,
    "woo_store": woo_store,
    "prestashop": prestashop,
    "cantine_pdf": cantine_pdf,
    "alchimia_pdf": alchimia_pdf,
    "linearetta_pdf": linearetta_pdf,
    "elementor_price_list": elementor_price_list,
    "gutenverse_list": gutenverse_list,
    "divi_pricelist": divi_pricelist,
    "next_catalog": next_catalog,
    "ecwid_grid": ecwid_grid,
    "rotondi_html": rotondi_html,
    "winemilano": winemilano,
    "tanstack_shop": tanstack_shop,
    "virtuemart": virtuemart,
    "feathers_products": feathers_products,
    "sfcc_tiles": sfcc_tiles,
    "woo_html": woo_html,
}

SHOP_FETCHERS = {
    "shopify": shopify_fetch,
    "shopify_vendor": shopify_fetch,
    "shopify_title_dash": shopify_fetch,
    "shopify_bottega": shopify_fetch,
    "woo_store": woo_store_fetch,
    "prestashop": prestashop_fetch,
    "next_catalog": next_catalog_fetch,
    "ecwid_grid": ecwid_fetch,
    "rotondi_html": pages_fetch,
    "winemilano": winemilano_fetch,
    "virtuemart": virtuemart_fetch,
    "feathers_products": feathers_fetch,
    "sfcc_tiles": sfcc_fetch,
    "woo_html": woo_html_fetch,
}
