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
    r"sidro|cidre|cider|americano|liqueur|limoncello|mirto|creme de|chartreuse|ratafia|cointreau|caffe|moka|"
    r"birra|birre|beer|sake|soft drink|a[nñ]ejo|spirits?|liquor|"
    r"box|confezion\w*|cassett\w*|scatol\w*|gift ?card|buono regalo|carta regalo|regalo|regali|"
    r"selezione \d|kit|pack|scorta|cofanetto|degustazion\w*|corso|corsi|evento|eventi|serata|"
    r"aperitivo q&a|biglietto|ingresso|abbonamento|"
    r"olio|aceto|pasta|biscott\w*|cioccolat\w*|panettone|pandoro|gastronomia|miele|confettur\w*|"
    r"bicchier\w*|calic[ei] riedel|decanter|cavatappi|tappo|accessori\w*|oggettistica|"
    r"spedizione)\b", re.I)


# A single bottle sold in its own box is still a bottle of wine.
PACKED_RX = re.compile(r"\b(?:con|in|e)\s+(?:scatola|astuccio|cassetta(?: di)?(?: legno)?|confezione(?: regalo| legno)?)\b|"
                       r"\bconfezione legno\b|\bcassetta legno\b", re.I)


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
        (("rosato", "rose", "rosé", "cerasuolo"), "Rosati"),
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
        if prod:
            return wine, prod
        vendor = clean_space(p.get("vendor") or "")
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
# Registry
# ==========================================================================
SHOP_IMPORTERS = {
    "shopify": shopify,
    "shopify_vendor": shopify_vendor,
    "shopify_title_dash": shopify_title_dash,
    "shopify_bottega": shopify_bottega,
    "woo_store": woo_store,
    "prestashop": prestashop,
}

SHOP_FETCHERS = {
    "shopify": shopify_fetch,
    "shopify_vendor": shopify_fetch,
    "shopify_title_dash": shopify_fetch,
    "shopify_bottega": shopify_fetch,
    "woo_store": woo_store_fetch,
    "prestashop": prestashop_fetch,
}
