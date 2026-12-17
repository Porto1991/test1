"""Importers for the Centre/South census (Tuscany, Florence, Bologna, Naples,
Bari and eight more Rome venues).

Every importer has the usual signature ``fn(venue_id, raw) -> list[WineRow]``
and is registered in ``REGION_IMPORTERS``. Sources that need more than one
HTTP request have a fetcher in ``REGION_FETCHERS``: ``fn(list_url) -> bytes``
(same UA as fetch.py, robots.txt checked for every URL through
``shops._get``, >= 1.5 s between requests or the site's Crawl-delay when it
asks for more, through ``roma._sleep_for``).

Generic parsers come first (platforms used by several venues, or layouts that
other venues are likely to share), then venue-specific ones. Wine only:
spirits, beer, food, gift boxes, tastings and by-the-glass offers are skipped.
"""
from __future__ import annotations

import html as htmllib
import json
import re
from collections import Counter
from urllib.parse import urljoin, urlparse, unquote

import requests
from bs4 import BeautifulSoup

from .model import WineRow
from .roma import (HOUSE_WORDS, PARTICLES, FIRST_NAMES, SKIP_SECTION_RX, ZW_RX, ProducerSplitter, _guess_row,
                   _is_wine_word, _k, _producer_from_end, _sleep_for, _z)
from .shops import (MAX_PAGES, Blocked, CHALLENGE_RX, _format, _get, _is_not_wine, _is_region, _looks_like_wine,
                    _norm, _pdf_text, _producer_from_text, _producer_lexicon, _row, _section_from_words,
                    _shopify_generic, _soup, _split_title_producer, _split_urls, _decode, _text, woo_store)
from .textutil import clean_space, find_vintage, parse_price

YEAR_RX = re.compile(r"(?<!\d)(?:19[5-9]\d|20[0-3]\d)(?!\d)")
GLASS_RX = re.compile(r"calice|al bicchiere|by the glass|mescita|\bglass\b", re.I)
NOT_WINE_SECTION = re.compile(r"birr|beer|cocktail|distillat|spirit|liquor|amar[io]\b|grapp|whisk|rum\b|gin\b|"
                              r"vodka|analcol|soft|bevande|caff[eè]|acqua|food|cucina|tagliere|dessert menu|"
                              r"aperitiv|tisan|\bt[eè]\b|sake|servizio|degustazion|percors|leccornie|battilard|"
                              r"novit[aà] del giorno|conto|zero alcool|dealcol|alcohol free|non alcol", re.I)
QUOTED_RX = re.compile(r"[“\"«„][^”\"»“]{1,60}[”\"»“]")


# ==========================================================================
# Shared helpers
# ==========================================================================
def _pget(url: str, s: requests.Session) -> requests.Response:
    """Polite GET: robots.txt (shops._get), then >= 1.5 s / Crawl-delay."""
    _sleep_for(url)
    r = _get(url, s)
    r.raise_for_status()
    return r


def _page_text(r: requests.Response) -> str:
    t = _decode(r)
    if CHALLENGE_RX.search(t[:20000]) and len(t) < 60000:
        raise Blocked(f"bot challenge page at {r.url}")
    return t


def _blob(pages: list[dict]) -> bytes:
    return json.dumps({"pages": pages}, ensure_ascii=False).encode()


def _pages(raw: bytes) -> list[dict]:
    try:
        return json.loads(raw)["pages"]
    except (ValueError, KeyError, TypeError):
        return [{"url": "", "html": raw.decode("utf-8", errors="replace")}]


def _lines(html: str | bytes) -> list[str]:
    s = _soup(html)
    for x in s(["script", "style", "svg", "noscript"]):
        x.decompose()
    return [t for t in (_z(x) for x in s.get_text("\n").split("\n")) if t]


def _upper_ratio(s: str) -> float:
    letters = [c for c in s if c.isalpha()]
    return sum(c.isupper() for c in letters) / len(letters) if letters else 0.0


def _tidy(s: str) -> str:
    """Strip separators left at the ends of a split ('Wine 2021,' -> 'Wine 2021')."""
    return clean_space(re.sub(r"^[\s,;:–—\-|·•]+|[\s,;:–—\-|·•]+$", "", s or ""))


def _titlecase(s: str | None) -> str | None:
    if not s:
        return s
    return s.title() if _upper_ratio(s) > 0.9 and len(s) > 3 else s


PLACE_WORDS = {"d'alba", "d’alba", "d'asti", "d’asti", "d'abruzzo", "d’abruzzo", "d'aosta", "d’aosta", "alba", "asti",
               "abruzzo", "toscana", "toscano", "sicilia", "sardegna", "puglia", "campania", "piemonte", "veneto",
               "langhe", "maremma", "umbria", "lazio", "marche", "friuli", "colli", "orientali", "terre", "siciliane",
               "salento", "romagna", "emilia", "trentino", "alto", "adige", "sudtirol", "südtirol", "isola", "nuraghi",
               "vulture", "tufo", "avellino", "sannio", "benevento", "taburno", "vesuvio", "flegrei", "campi",
               "costa", "amalfi", "cilento", "paestum", "manduria", "gioia", "colle", "castel", "monte", "montefalco",
               "scansano", "cortona", "carmignano", "rufina", "pomino", "mosel", "loire", "rhone", "rhône",
               "mandrolisai", "sorbara", "grasparossa", "castelvetro", "salamino", "modena", "reggiano", "lison",
               "valdadige", "valpolicella", "sorni", "valle", "isarco", "venosta", "dolomiti", "vigneti", "delle",
               "nobile", "selezione", "gran", "vigna", "cru", "1er", "grand", "premier", "village", "villages", "vieilles",
               "vignes", "rouge", "blanc", "rosso", "bianco", "rosato", "frizzante", "spumante", "metodo", "classico",
               "ancestrale", "dosaggio", "zero", "extra", "brut", "nature", "pas", "dosé", "dose", "rosé", "rose",
               "riserva", "superiore", "igt", "igp", "doc", "docg", "dop", "aoc", "bio", "biologico", "naturale",
               "macerato", "orange", "passito", "secco", "dolce", "amabile", "tardiva", "vendemmia", "di", "del",
               "della", "dei", "delle", "d'", "e", "&", "da", "dal", "sur", "lie", "col", "fondo", "in", "anfora"}


def _is_denom_word(tok: str) -> bool:
    t = _k(tok)
    return _is_wine_word(tok) or t in PLACE_WORDS or bool(re.fullmatch(r"d['’]\w+", t))


def _tail_producer(text: str) -> tuple[str, str | None]:
    """'Denomination “Label” Producer' -> (wine, producer).

    1. text after the last quoted label is the producer;
    2. otherwise leading denomination/grape/place words are the wine and the
       rest (up to 3 words, else the house/first-name tail) is the producer.
    """
    t = clean_space(text)
    yr = YEAR_RX.search(t)
    core = clean_space(YEAR_RX.sub(" ", t))
    core = clean_space(re.sub(r"\b\d+(?:[.,]\d+)?\s*(?:cl|lt|l|ml)\b\.?|\bmagnum\b", " ", core, flags=re.I))
    q = list(QUOTED_RX.finditer(core))
    if q:
        after = _tidy(core[q[-1].end():])
        if after and not all(_is_denom_word(w) for w in after.split()):
            return _tidy(core[:q[-1].end()]) + (f" {yr.group(0)}" if yr else ""), after
    toks = core.split()
    i = 0
    while i < len(toks) - 1 and _is_denom_word(toks[i]):
        i += 1
    rest = toks[i:]
    if i == 0 or not rest or all(_is_denom_word(w) for w in rest):
        w, p = _producer_from_end(core)
        if p and not all(_is_denom_word(x) for x in p.split()):
            return w + (f" {yr.group(0)}" if yr else ""), p
        return t, None
    if len(rest) > 3:
        w, p = _producer_from_end(" ".join(rest))
        wine = " ".join(toks[:i] + w.split())
    else:
        wine, p = " ".join(toks[:i]), " ".join(rest)
    return clean_space(wine + (f" {yr.group(0)}" if yr else "")), p


def _fix_producer(wine: str, producer: str | None) -> tuple[str, str | None]:
    """'Ch.' + 'D'Esclans Garrus' -> 'Ch. D'Esclans' + 'Garrus'; 'Castello di
    Romitorio Toscana IGT' -> producer without the trailing appellation words."""
    if not producer:
        return wine, producer
    p = producer.split()
    w = wine.split()
    if len(p) == 1 and (_k(p[0]) in HOUSE_WORDS or _k(p[0]) in {"ch", "dom", "az", "d", "a"}) and w:
        take = 1
        while take < len(w) - 1 and _k(w[take - 1]) in PARTICLES:
            take += 1
        p, w = p + w[:take], w[take:]
    tail = []
    while len(p) > 1 and (_k(p[-1]) in {"igt", "igp", "doc", "docg", "aoc", "dop", "bio", "biologico"} or _is_region(p[-1].lower()) or
                          (_is_denom_word(p[-1]) and _k(p[-1]) not in PARTICLES and len(p) > 2 and _is_denom_word(p[-2]))):
        tail.insert(0, p.pop())
    return clean_space(" ".join(w + tail)) or wine, " ".join(p)


def _fixed(fn):
    """Wrap an importer: tidy guessed producers with _fix_producer."""
    def wrapped(venue_id: str, raw: bytes) -> list[WineRow]:
        rows = fn(venue_id, raw)
        for r in rows:
            if r.producer and any(f.startswith("producer_guess") for f in r.flags):
                r.wine, r.producer = _fix_producer(r.wine, r.producer)
        return rows
    wrapped.__name__ = fn.__name__
    wrapped.__doc__ = fn.__doc__
    return wrapped


def _price_any(s: str) -> float | None:
    m = re.search(r"(\d{1,3}(?:(?:[ \u00a0\u202f]|,)\d{3})+,\d{2}|\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d{1,5}(?:[.,]\d{1,2})?)", (s or "").replace("€", " "))
    return parse_price(m.group(1)) if m else None


def _bottle_section(section: str) -> bool:
    return not (NOT_WINE_SECTION.search(section or "") and not re.search(r"\bvin[oi]\b|bollicin|champagne", section or "", re.I))


# ==========================================================================
# 1. WooCommerce Store API, cleaner rows (blob from shops.woo_store_fetch)
#    - drops the copies of a multilingual shop (same name and price twice:
#      Enoteca Gambi .it/.com);
#    - producer from 'Storia/History <Producer> ...' descriptions that name a
#      run of title words, or from the product slug when the title is only the
#      appellation ('BRUNELLO DI MONTALCINO' + slug '...-collemattoni-2021');
#    - trailing commas and 'Copia' markers removed.
# ==========================================================================
def _slug_words(url: str) -> list[str]:
    path = unquote(urlparse(url or "").path).strip("/").split("/")[-1]
    return [w for w in path.split("-") if w]


def _slugify(s: str) -> list[str]:
    from .textutil import strip_accents
    return [w for w in re.split(r"[^a-z0-9]+", strip_accents(s.lower())) if w]


def woo_plus(venue_id: str, raw: bytes) -> list[WineRow]:
    d = json.loads(raw)
    prods, seen = [], set()
    for p in d["products"]:
        key = (clean_space(p["name"]).lower(), p.get("price"))
        if key in seen:
            continue
        seen.add(key)
        prods.append(p)
    names = Counter(clean_space(p["name"]).lower() for p in prods)
    rows = woo_store(venue_id, json.dumps({"products": prods}).encode())
    out = []
    k = 0                                    # woo_store keeps the product order: walk both lists together
    for r in rows:
        name = r.raw.split(" | ")[0]
        while k < len(prods) and clean_space(prods[k]["name"]) != name:
            k += 1
        p = prods[k] if k < len(prods) else {}
        k += 1
        desc = clean_space((p.get("desc") or "") + " " + (p.get("short") or ""))
        guessed = "producer_guessed" in r.flags or not r.producer
        # 'Storia Da generazioni Domaine Ramonet coltiva ...': a run of title words in the history text
        m = re.match(r"(?:storia|history|la cantina|il produttore)\s+(.{0,160})", desc, re.I)
        if guessed and m:
            head = m.group(1)
            best = None
            toks = [t for t in re.split(r"\s+", re.sub(r"[“”\"(),.]", " ", name)) if t]
            for n in range(min(4, len(toks)), 0, -1):
                for i in range(0, len(toks) - n + 1):
                    cand = " ".join(toks[i:i + n])
                    if len(cand) > 3 and cand[0].isupper() and not all(_is_denom_word(x) for x in toks[i:i + n]) \
                            and re.search(r"\b" + re.escape(cand) + r"\b", head):
                        best = cand
                        break
                if best:
                    break
            if best:
                r.producer = best
                r.wine = clean_space(re.sub(re.escape(best), " ", name)) or name
        # title is only the appellation: the rest of the slug is the producer (+ label)
        if (not r.producer or guessed) and names[name.lower()] > 2 and p.get("permalink"):
            sw = _slug_words(p["permalink"])
            nw = _slugify(name)
            if sw[:len(nw)] == nw and len(sw) > len(nw):
                rest = [w for w in sw[len(nw):] if not re.fullmatch(r"(?:19|20)\d{2}|\d+|cl|lt|ml|magnum", w)]
                if rest:
                    r.producer = " ".join(rest).title()
                    yr = next((w for w in sw if re.fullmatch(r"(?:19|20)\d{2}", w)), None)
                    r.wine = name.title() if name.isupper() else name
                    if yr:
                        r.wine += f" {yr}"
                        r.vintage = int(yr)
                    r.flags = [f for f in r.flags if f not in ("producer_guessed", "producer_missing")] + ["producer_from_slug"]
        r.wine = _tidy(re.sub(r"\((?:copia|copy)\)", " ", r.wine, flags=re.I))
        if r.producer:
            r.producer = _tidy(r.producer)
        if r.wine:
            out.append(r)
    return out


# ==========================================================================
# 2. Shopify shops whose vendor is the shop itself: producer from the title
#    ('Wine – Producer', a prefix/suffix shared by several products, or the
#    'Producer Wine' prefix learnt from the whole list).
# ==========================================================================
def shopify_title(venue_id: str, raw: bytes) -> list[WineRow]:
    prods = json.loads(raw).get("products", [])
    vendors = Counter(clean_space(p.get("vendor") or "") for p in prods)
    shop_vendor = {v for v, c in vendors.items() if v and (c > 0.3 * len(prods) or re.search(r"enoteca|shop|store", v, re.I))}
    titles = [clean_space(p.get("title") or "") for p in prods]
    lex = _producer_lexicon(titles)
    splitter = ProducerSplitter([re.sub(r"\s+[-–]\s+.*$", "", t) for t in titles])

    def ok(wine, prod):
        if not prod or not wine:
            return False
        words = re.sub(r"[.\d]", "", prod).split()
        return bool(words) and not all(_is_denom_word(w) for w in words) and \
            not all(_is_denom_word(w) or YEAR_RX.fullmatch(w) for w in re.sub(r"[.]", "", wine).split())

    def fn(p, title):
        if re.search(r"pulltex|\bset\b|tappo|sciabol", title, re.I):
            return title, None
        vendor = clean_space(p.get("vendor") or "")
        if vendor and vendor not in shop_vendor:
            return title, vendor
        t = re.sub(r"^[^\w“\"']+", "", title)           # emoji bullets
        t = re.sub(r"\b(?:[DIV]\.(?:[A-Z]\.){1,3})", lambda m: m.group(0).replace(".", ""), t)   # D.O.C.G. -> DOCG
        wine, prod = _split_title_producer(t)
        if ok(wine, prod):
            return wine, prod
        wine, prod = _producer_from_text(t, p.get("body", ""), lex)
        if ok(wine, prod):
            return wine, prod
        w, prod, guessed = splitter.split(t)
        if prod and not _is_wine_word(prod.split()[0]):
            return w, prod + "​"                   # marker: guessed (removed below)
        return t, None
    rows = _shopify_generic(venue_id, raw, fn)
    out = []
    for r in rows:
        if r.producer and r.producer.endswith("​"):
            r.producer = r.producer.rstrip("​")
            r.flags.append("producer_guess")
        if r.producer and _upper_ratio(r.producer) > 0.9:
            r.producer = r.producer.title()
        if r.price_bottle == 0:
            r.price_bottle = None
        out.append(r)
    return out


# ==========================================================================
# 3. WooCommerce category pages (Store API closed or answering 403/500):
#    every page of every category in list_url ('url1 | url2'), loop items
#    with title, price and product_cat-* classes. Producer from 'Wine,
#    Producer' / 'Wine - Producer' titles, else the 'Producer Wine' prefix.
# ==========================================================================
def woo_loop_fetch(list_url: str) -> bytes:
    s = requests.Session()
    pages, seen = [], set()
    for cat in _split_urls(list_url):
        url = cat
        for _ in range(MAX_PAGES):
            r = _pget(url, s)
            html = _page_text(r)
            soup = _soup(html)
            items = soup.select("li.product, div.product.type-product, div.wd-product, div.product-grid-item")
            new = []
            for it in items:
                pid = next((c for c in it.get("class", []) if re.fullmatch(r"post-\d+", c)), None)
                if pid is None:
                    b = it.select_one("[data-product_id]")
                    pid = b.get("data-product_id") if b else str(it)[:300]
                if pid in seen:
                    continue
                seen.add(pid)
                new.append(str(it))
            pages.append({"url": url, "html": "".join(new)})
            nxt = soup.select_one("a.next.page-numbers, a.next, link[rel=next]")
            if not new or not nxt or not nxt.get("href"):
                break
            url = urljoin(url, nxt["href"])
    return _blob(pages)


WOO_LOOP_SKIP = re.compile(r"product_cat-[\w-]*(?:distillat|grappa|liquor|amari|whisk|rum|gin|birr|gastronom|"
                           r"regal|gift|accessor|olio|aceto|food|confezion|cassett|degustaz|eventi|esperienz|experience|"
                           r"experienc|tour|corsi|libri|bicchier|calici)", re.I)


def woo_loop(venue_id: str, raw: bytes) -> list[WineRow]:
    items = []
    for pg in _pages(raw):
        soup = _soup(pg["html"])
        for it in soup.select("li.product, div.product.type-product, div.wd-product, div.product-grid-item"):
            cls = " ".join(it.get("class", []))
            if WOO_LOOP_SKIP.search(cls):
                continue
            t = it.select_one(".woocommerce-loop-product__title, .wd-entities-title, h2, h3")
            if not t:
                continue
            title = clean_space(t.get_text(" "))
            pe = it.select_one(".price ins .amount, .price .amount, .price")
            price = _price_any(pe.get_text(" ")) if pe else None
            cats = " ".join(clean_space(x.get_text()) for x in it.select(".wd-product-cats a, .posted_in a, .product-cats a"))
            sold = bool(it.select_one(".out-of-stock, .outofstock")) or "outofstock" in cls
            items.append((title, price, cats + " " + cls, sold))
    splitter = ProducerSplitter([x[0] for x in items])
    rows = []
    for title, price, cats, sold in items:
        if _is_not_wine(title) or _format(title) == 700:
            continue
        if not _looks_like_wine(title, cats):
            continue
        body = re.sub(r"^\d+%\s+\w+(?:\s+\w+)?,\s*", "", title)     # '100% Pignolo, “Nereo” 1997, Bressan'
        parts = [x.strip() for x in body.rsplit(",", 1)]
        guessed = False
        if len(parts) == 2 and parts[1] and not YEAR_RX.fullmatch(parts[1]) and not re.search(r"\d", parts[1]):
            wine, producer = parts
        else:
            wine, producer = _split_title_producer(title)
            if not producer:
                wine, producer, guessed = splitter.split(title)
        r = _row(venue_id, _section_from_words(cats, title), _tidy(wine), _tidy(producer) if producer else None,
                 f"{title} | {price} | {cats[:80]}", price=price, vintage_src=title, fmt_src=title)
        if sold:
            r.flags.append("sold_out")
        rows.append(_guess_row(r, guessed))
    return rows


# ==========================================================================
# 4. PrestaShop 1.6 category pages (ul.product_list li.ajax_block_product,
#    '?p=N' pagination). Titles are 'Denomination Producer Label 2021 0,75 lt.':
#    the producer is the run of title words shared by other products after
#    the appellation (learnt from the whole catalogue).
# ==========================================================================
def ps16_fetch(list_url: str) -> bytes:
    s = requests.Session()
    pages, seen = [], set()
    for cat in _split_urls(list_url):
        for page in range(1, 400):
            url = cat if page == 1 else f"{cat}{'&' if '?' in cat else '?'}p={page}"
            html = _page_text(_pget(url, s))
            soup = _soup(html)
            h = soup.select_one("h1")
            items = []
            for li in soup.select("li.ajax_block_product, div.product-container"):
                a = li.select_one("a.product-name")
                key = a.get("href") if a else str(li)[:200]
                if key in seen:
                    continue
                seen.add(key)
                items.append(str(li))
            pages.append({"url": url, "cat": clean_space(h.get_text()) if h else cat, "html": "".join(items)})
            if not items or not soup.select_one('li.pagination_next a, #pagination_next a, a[rel="next"]'):
                break
    return _blob(pages)


def _mid_producer(titles: list[str]) -> dict[str, tuple[str, str | None]]:
    """For 'Appellation Producer Label' titles: the producer is a 1-3 word run
    right after the appellation words that recurs in other titles."""
    def core(t):
        t = re.sub(r"\b\d+(?:[.,]\d+)?\s*(?:lt|cl|l|ml)\b\.?|\bmagnum\b|\bastucciat\w*|\bcassetta\b.*$", " ", t, flags=re.I)
        return [w for w in YEAR_RX.sub(" ", t).split() if w]
    cores = {t: core(t) for t in titles}
    cnt = Counter()
    for toks in cores.values():
        seen = set()
        for n in (1, 2, 3):
            for i in range(len(toks) - n + 1):
                g = " ".join(toks[i:i + n])
                if g not in seen:
                    seen.add(g)
                    cnt[g] += 1
    out = {}
    for t, toks in cores.items():
        i = 0
        while i < len(toks) - 1 and _is_denom_word(toks[i]):
            i += 1
        best = None
        for start in range(i, min(i + 3, len(toks))):
            if not toks[start][:1].isupper() or _is_denom_word(toks[start]):
                continue
            for n in (3, 2, 1):
                g = toks[start:start + n]
                if len(g) < n or any(_is_denom_word(x) and _k(x) not in PARTICLES for x in g[1:]) or _k(g[-1]) in PARTICLES:
                    continue
                gs = " ".join(g)
                if cnt[gs] >= 2:
                    best = (start, n)
                    break
            if best:
                break
        if best is None and i < len(toks) and toks[i][:1].isupper():
            # producer only once in the shop: first non-appellation word(s)
            n = 1
            while i + n < len(toks) and (_k(toks[i + n - 1]) in HOUSE_WORDS | PARTICLES | FIRST_NAMES):
                n += 1
            best = (i, n) if i > 0 else None
        if best:
            s0, n = best
            # 'Castello' + 'di Ama', 'Tenuta' + 'di Biserno': keep the estate name whole
            while s0 + n + 1 < len(toks) and _k(toks[s0 + n]) in PARTICLES and toks[s0 + n + 1][:1].isupper() \
                    and not YEAR_RX.fullmatch(toks[s0 + n + 1]) and (_k(toks[s0 + n - 1]) in HOUSE_WORDS or n == 1):
                n += 2
            prod = " ".join(toks[s0:s0 + n])
            wine = clean_space(re.sub(r"\s*\b" + re.escape(prod) + r"\b\s*", " ", t, count=1))
            out[t] = (wine, prod)
        else:
            out[t] = (t, None)
    return out


def ps16(venue_id: str, raw: bytes) -> list[WineRow]:
    items = []
    for pg in _pages(raw):
        sec = pg.get("cat") or ""
        if NOT_WINE_SECTION.search(sec):
            continue
        soup = _soup(pg["html"])
        for li in soup.select("li.ajax_block_product, div.product-container"):
            a = li.select_one("a.product-name")
            if not a:
                continue
            title = clean_space(a.get_text(" "))
            pe = li.select_one(".content_price .price, .price")
            price = _price_any(pe.get_text()) if pe else None
            sold = bool(li.select_one(".out-of-stock, .label-danger")) or "esaurit" in li.get_text().lower()
            items.append((sec, title, price, sold))
    split = _mid_producer([t for _, t, _, _ in items])
    rows = []
    for sec, title, price, sold in items:
        if _is_not_wine(title) or _format(title) == 700:
            continue
        wine, producer = split.get(title, (title, None))
        wine = clean_space(re.sub(r"\s+\d+[.,]\d+\s*lt\.?\s*$", "", wine))
        r = _row(venue_id, _section_from_words(sec, title), wine, producer, f"{title} | {price} | {sec}",
                 price=price, vintage_src=title, fmt_src=title.replace("0,75 lt", "750 ml"))
        r.flags.append("producer_guess")
        rows.append(r)
    return rows


# ==========================================================================
# 5. Generic HTML tables: a header row naming the wine / producer / price
#    columns (Vino, Cantina|Produttore, Prezzo, Anno), or 3-column rows
#    'wine | producer | 20 €' under <h1>/<strong> section rows.
# ==========================================================================
COL_RX = {
    "wine": re.compile(r"^(?:vino|vini|prodotto|etichetta|nome|wine|label)$", re.I),
    "producer": re.compile(r"cantina|produttore|azienda|producer|winery", re.I),
    "price": re.compile(r"prezzo|price|€|euro|bottiglia", re.I),
    "year": re.compile(r"^(?:anno|annata|vintage)$", re.I),
    "status": re.compile(r"stato|status|disponib", re.I),
}


def html_table(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    for pg in _pages(raw):
        soup = _soup(pg["html"])
        for table in soup.select("table"):
            cols = {}
            header = table.select_one("thead tr") or table.select_one("tr")
            hcells = [clean_space(c.get_text(" ")) for c in header.find_all(["th", "td"])] if header else []
            for i, h in enumerate(hcells):
                for k, rx in COL_RX.items():
                    if k not in cols and rx.search(h):
                        cols[k] = i
            ph = table.find_previous(["h1", "h2", "h3", "h4"])
            section = clean_space(ph.get_text(" ")) if ph is not None and cols else ""
            for tr in table.select("tr"):
                if tr is header and cols:
                    continue
                cells = tr.find_all(["td", "th"])
                texts = [clean_space(c.get_text(" ")) for c in cells]
                if not any(texts):
                    continue
                if len([t for t in texts if t]) == 1 and not re.search(r"\d", texts[0]):
                    section = texts[0] if len(cells) <= 1 or cells[0].get("colspan") or len(texts[0]) < 40 else section
                    continue
                if "wine" in cols and "price" in cols:
                    if max(cols.values()) >= len(cells):
                        continue
                    first = cells[cols["wine"]]
                    strong = first.find(["strong", "b"])
                    wine = clean_space(strong.get_text(" ")) if strong else texts[cols["wine"]]
                    pc = cells[cols["producer"]] if "producer" in cols else None
                    producer = None
                    if pc is not None:
                        producer = clean_space(next((x for x in pc.stripped_strings), ""))
                    price_txt = texts[cols["price"]]
                    year = texts[cols["year"]] if "year" in cols else ""
                    status = texts[cols["status"]] if "status" in cols else ""
                elif len(texts) >= 3 and _price_any(texts[-1]) is not None and re.search(r"\d", texts[-1]) \
                        and not re.search(r"[a-z]{3}", texts[-1], re.I):
                    wine, producer, price_txt, year, status = texts[0], texts[1], texts[-1], "", ""
                else:
                    continue
                if not wine or _is_not_wine(wine) or not _bottle_section(section):
                    continue
                if re.search(r"esaurit|sold out|non disponibile", status, re.I):
                    continue
                prices = re.findall(r"\d{1,4}(?:[.,]\d{1,2})?", price_txt)
                price = parse_price(prices[-1]) if prices else None
                glass = bool(GLASS_RX.search(section))
                wn = wine + (f" {year}" if year and year not in wine else "")
                r = _row(venue_id, section.title() if section.isupper() else section, wn, _titlecase(producer) or None,
                         " | ".join(texts), price=None if glass else price, glass=price if glass else None)
                if re.search(r"ultima", status, re.I):
                    r.flags.append("last_bottles")
                rows.append(r)
    return rows


# ==========================================================================
# 6. schema.org Menu in JSON-LD (MenuSection > MenuItem with offers):
#    names 'Wine “Label” Producer — Region'.
# ==========================================================================
def schema_menu(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []

    def walk(node, path):
        if isinstance(node, list):
            for x in node:
                walk(x, path)
            return
        if not isinstance(node, dict):
            return
        t = node.get("@type")
        if t in ("Menu", "MenuSection"):
            p = path + ([node.get("name")] if t == "MenuSection" and node.get("name") else [])
            for k in ("hasMenuSection", "hasMenuItem"):
                if k in node:
                    walk(node[k], p)
            return
        if t == "MenuItem":
            sec = " / ".join(path)
            if not _bottle_section(sec) or (GLASS_RX.search(sec) and not re.search(r"bottigli", sec, re.I)):
                return
            name = clean_space(node.get("name") or "")
            offers = node.get("offers") or {}
            if isinstance(offers, list):
                offers = offers[0] if offers else {}
            price = offers.get("price")
            price = float(price) if price not in (None, "") else None
            body, _, region = name.partition(" — ")
            if _is_not_wine(body):
                return
            wine, producer = _tail_producer(body)
            r = _row(venue_id, path[-1] if path else "", wine, producer, f"{name} | {price} | {sec}",
                     price=price, region=region or None, vintage_src=body, fmt_src=body)
            rows.append(_guess_row(r, bool(producer)))
        for v in node.values():
            if isinstance(v, (dict, list)):
                walk(v, path)

    for sc in soup.select('script[type="application/ld+json"]'):
        try:
            walk(json.loads(sc.string or sc.get_text()), [])
        except ValueError:
            continue
    return rows


# ==========================================================================
# 7. Digital wine-list platforms with a public JSON feed
# ==========================================================================
def _takeaway_row(r: WineRow, takeaway: float | None, onsite: float | None) -> WineRow:
    """Owner's rule: when a list states a take-away bottle price, that is the price shown."""
    if takeaway:
        r.price_bottle = float(takeaway)
        r.flags = [f for f in r.flags if f != "price_missing"] + ["takeaway_price"]
    elif onsite:
        r.price_bottle = float(onsite)
        r.flags = [f for f in r.flags if f != "price_missing"]
    return r


# 7a. Vinipad web list (weblistdata?q=list, 60 items a call). info[] holds
#     region, producer and grapes; prices 'Bottiglia' and 'Da asporto'.
def vinipad_fetch(list_url: str) -> bytes:
    p = urlparse(list_url)
    base = f"{p.scheme}://{p.netloc}/weblistdata"
    s = requests.Session()
    page_html = _page_text(_pget(list_url, s))
    m = re.search(r'"categories":\[(.*?)\]', page_html)
    cts = [int(x) for x in re.findall(r'"id":(\d+),"text":"Vin', m.group(1))] if m else [1]
    items = []
    for ct in cts or [1]:
        start = 0
        for _ in range(100):
            url = f"{base}?q=list&lang=8&ct={ct}&fromrow={start}&ipp=60"
            _sleep_for(url)
            r = _get(url, s)
            r.raise_for_status()
            d = r.json()
            got = d.get("items") or []
            items += got
            start += len(got)
            if not got or start >= int(d.get("total") or 0):
                break
    return json.dumps({"items": items}, ensure_ascii=False).encode()


def vinipad(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    for it in json.loads(raw).get("items", []):
        name = clean_space(it.get("name") or "")
        plain = [clean_space(x.get("value") or "") for x in it.get("info") or [] if not x.get("label")]
        grapes = next((clean_space(x.get("value")) for x in it.get("info") or [] if re.search(r"uva|grape", x.get("label") or "", re.I)), None)
        producer = plain[1] if len(plain) >= 2 else (plain[0] if plain and it.get("do") else None)
        region = plain[0] if len(plain) >= 2 else None
        prices = it.get("prices") or []
        bottle = next((x.get("number") for x in prices if x.get("main")), None)
        take = next((x.get("number") for x in prices if re.search(r"asporto|take", x.get("label") or "", re.I)), None)
        glass = next((x.get("number") for x in prices if GLASS_RX.search(x.get("label") or "")), None)
        if not name or _is_not_wine(name) or (glass and not bottle and not take):
            continue
        vint = it.get("vintage")
        wine = name + (f" {it['do']}" if it.get("do") and it["do"] not in name else "") + (f" {vint}" if vint else "")
        fmt = next((x.get("label") for x in prices if re.search(r"magnum|\d+\s*cl|\d[.,]\d+\s*l", x.get("label") or "", re.I)), "")
        r = _row(venue_id, it.get("type") or "", wine, producer,
                 f'{name} | {" / ".join(plain)} | {vint} | ' + " | ".join(f'{x.get("label")} {x.get("text")}' for x in prices),
                 price=None, region=region, grapes=grapes, fmt_src=f"{wine} {fmt}")
        rows.append(_takeaway_row(r, take, bottle))
    return rows


# 7b. Hagakure group PWA (wine.<venue>/<CODE>): admin.hagakuregroup.it/api/pwa/<CODE>/wines
def hagakure_fetch(list_url: str) -> bytes:
    code = urlparse(list_url).path.strip("/").split("/")[0]
    s = requests.Session()
    api = f"https://admin.hagakuregroup.it/api/pwa/{code}/wines"
    cats = []
    try:
        cats = _pget("https://admin.hagakuregroup.it/api/pwa/wine-categories", s).json().get("data") or []
    except (requests.RequestException, ValueError, Blocked):
        cats = []
    data = _pget(api, s).json().get("data") or []
    return json.dumps({"wines": data, "categories": cats}, ensure_ascii=False).encode()


def hagakure_json(venue_id: str, raw: bytes) -> list[WineRow]:
    d = json.loads(raw)
    cats = {c.get("id"): c.get("name") or c.get("title") for c in d.get("categories") or [] if isinstance(c, dict)}
    rows = []
    for w in d.get("wines", []):
        name = clean_space(w.get("name") or "")
        if not name or _is_not_wine(name):
            continue
        year = str(w.get("year") or "").strip()
        sec = cats.get(w.get("category_id")) or ""
        if not w.get("bottle_price") and not w.get("take_away_bottle_price"):
            continue
        r = _row(venue_id, sec, name + (f" {year}" if year and year not in name else ""), w.get("producer_name"),
                 f'{w.get("complete_name")} | {sec} | bottiglia {w.get("bottle_price")} | asporto {w.get("take_away_bottle_price")}',
                 price=None)
        if w.get("limited_availability"):
            r.flags.append("limited")
        rows.append(_takeaway_row(r, w.get("take_away_bottle_price"), w.get("discounted_price") or w.get("bottle_price")))
    return rows


# 7c. Static wines.json (Vinarì): Tipologia, Regione, Societa (producer),
#     Descrizione, Uvaggio, Annata, Prezzo Asporto, Prezzo Somministrazione.
def wines_json(venue_id: str, raw: bytes) -> list[WineRow]:
    data = json.loads(raw)
    if isinstance(data, dict):
        data = next((v for v in data.values() if isinstance(v, list)), [])
    rows = []
    for w in data:
        g = {_norm(k).replace(" ", "_"): v for k, v in w.items()}
        name = clean_space(str(g.get("descrizione") or g.get("nome") or g.get("vino") or ""))
        sec = clean_space(str(g.get("tipologia") or ""))
        if not name or _is_not_wine(name, sec) or not _bottle_section(sec):
            continue
        year = g.get("annata")
        producer = clean_space(str(g.get("societa") or g.get("produttore") or g.get("cantina") or "")) or None
        grapes = g.get("uvaggio")
        grapes = ", ".join(grapes) if isinstance(grapes, list) else grapes
        take, onsite = g.get("prezzo_asporto"), g.get("prezzo_somministrazione") or g.get("prezzo")
        wine = (name.title() if name.isupper() else name) + (f" {year}" if year and str(year) not in name else "")
        r = _row(venue_id, sec.title(), wine, _titlecase(producer), f"{producer} | {name} | {year} | asporto {take} | sala {onsite}",
                 region=clean_space(str(g.get("regione") or "")).title() or None, grapes=grapes or None)
        rows.append(_takeaway_row(r, take, onsite))
    return rows


# ==========================================================================
# 8. leggimenu.it digital menus: the menu page links one page per category;
#    each item has <h2> name, .prezzo and p.descrizione ('Cantina: X' or the
#    producer on the first line).
# ==========================================================================
LEGGI_WINE = re.compile(r"\bvin[oi]\b|bollicin|champagne|spumant|bianch|ross[io]|rosat|primitivo|negroamaro|salice|"
                        r"malvasia|aglianico|nero di troia|susumaniello|grandi vini|bottigli|carta dei vini|franciacorta", re.I)


def leggimenu_fetch(list_url: str) -> bytes:
    s = requests.Session()
    m = re.search(r"(https?://[^/]+/menu/[^/]+)", list_url)
    root = m.group(1) if m else list_url.rstrip("/")
    html = _page_text(_pget(list_url, s))
    soup = _soup(html)
    targets = []
    for a in soup.select("a[href]"):
        href = urljoin(list_url, a["href"])
        label = clean_space(a.get_text(" "))
        if not re.match(re.escape(root) + r"/\d+/?$", href) or label.startswith("-"):
            continue
        if LEGGI_WINE.search(label) and not GLASS_RX.search(label) and not NOT_WINE_SECTION.search(label):
            if href not in [t[0] for t in targets]:
                targets.append((href, label))
    pages = [{"url": list_url, "cat": "", "html": html}] if soup.select("p.descrizione") else []
    for href, label in targets:
        if href.rstrip("/") == list_url.rstrip("/"):
            continue
        pages.append({"url": href, "cat": label, "html": _page_text(_pget(href, s))})
    return _blob(pages)


def leggimenu(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, seen = [], set()
    for pg in _pages(raw):
        soup = _soup(pg["html"])
        cat = pg.get("cat") or ""
        for content in soup.select("div.content"):
            h = content.select_one("h2")
            pe = content.select_one(".prezzo")
            if not h or not pe:
                continue
            name = clean_space(h.get_text(" "))
            price_txt = clean_space(pe.get_text(""))
            info = clean_space(pe.select_one(".prezzo-info").get_text(" ")) if pe.select_one(".prezzo-info") else ""
            d = content.select_one("p.descrizione")
            desc_lines = [clean_space(x) for x in d.get_text("\n").split("\n") if clean_space(x)] if d else []
            if GLASS_RX.search(info) or _is_not_wine(name):
                continue
            producer, guessed = None, False
            for ln in desc_lines:
                mm = re.match(r"(?:cantina|produttore|azienda)\s*:\s*(.+)", ln, re.I)
                if mm:
                    producer = mm.group(1)
            if not producer and desc_lines and ":" not in desc_lines[0] and len(desc_lines[0].split()) <= 5 \
                    and not re.search(r"\d|%|\bdoc|\bigt|\bigp", desc_lines[0], re.I):
                producer = desc_lines[0]
            wine = name
            if not producer:
                mm = re.match(r"^((?:[A-Z][a-zà-ÿ’'.]+\s+){1,3})([A-Z0-9’'\"]{2,}(?:\s+\S+)*)$", name)
                if mm and _upper_ratio(mm.group(2).split()[0]) > 0.9 and not all(_is_denom_word(x) for x in mm.group(1).split()):
                    producer, wine, guessed = clean_space(mm.group(1)), mm.group(2), True   # 'San Marzano COLLEZIONE 50'
            if not producer:
                mm = re.match(r"^(.*?[A-Z0-9’'\"]{2,}(?:\s+[A-Z0-9’'\"&.-]+)*)\s+([A-Z][a-zà-ÿ].*)$", name)
                if mm and _upper_ratio(mm.group(1)) > 0.9 and not all(_is_denom_word(x) for x in mm.group(2).split()):
                    wine, producer, guessed = mm.group(1), mm.group(2), True      # 'VIGNA PEDALE Torrevento'
            key = (name, price_txt, producer)
            if key in seen:
                continue
            seen.add(key)
            price = _price_any(price_txt)
            r = _row(venue_id, cat, wine.title() if wine.isupper() else wine, _titlecase(producer),
                     f"{name} | {price_txt} {info} | {' / '.join(desc_lines)[:200]}", price=price,
                     fmt_src=f"{name} {info}")
            rows.append(_guess_row(r, guessed))
    return rows


# ==========================================================================
# 9. Wix Stores product galleries ('?page=N' renders page N server-side).
#    list_url may hold several category pages ('url1 | url2').
# ==========================================================================
def wix_store_fetch(list_url: str) -> bytes:
    s = requests.Session()
    pages = []
    for cat in _split_urls(list_url):
        prev = None
        for page in range(1, MAX_PAGES):
            url = cat if page == 1 else f"{cat}{'&' if '?' in cat else '?'}page={page}"
            html = _page_text(_pget(url, s))
            soup = _soup(html)
            items = soup.select('[data-hook="product-list-grid-item"], li[data-hook="product-list-grid-item"]') or \
                [x.find_parent("li") or x.parent for x in soup.select('[data-hook="product-item-name"]')]
            names = [clean_space(x.get_text(" ")) for x in soup.select('[data-hook="product-item-name"]')]
            if not names or names == prev:
                break
            prev = names
            pages.append({"url": url, "html": "".join(str(x) for x in items)})
            m = re.search(r'"totalCount":(\d+)', html)
            if m and sum(len(_soup(p["html"]).select('[data-hook="product-item-name"]')) for p in pages if p["url"].startswith(cat)) >= int(m.group(1)):
                break
    return _blob(pages)


def wix_store(venue_id: str, raw: bytes) -> list[WineRow]:
    items = []
    for pg in _pages(raw):
        soup = _soup(pg["html"])
        for n in soup.select('[data-hook="product-item-name"]'):
            box = n.find_parent(attrs={"data-hook": "product-list-grid-item"}) or n.find_parent("li") or n.parent.parent
            name = clean_space(n.get_text(" "))
            pe = box.select_one('[data-hook="product-item-price-to-pay"], [data-hook="product-item-price"], [data-hook="price-range-from"]')
            price = _price_any(pe.get_text(" ")) if pe else None
            ribbon = box.select_one('[data-hook="RibbonDataHook"], [data-hook="product-item-ribbon"]')
            sold = bool(box.select_one('[data-hook="product-item-out-of-stock"]')) or "esaurit" in box.get_text(" ").lower()
            items.append((name, price, clean_space(ribbon.get_text()) if ribbon else "", sold))
    titles = [x[0] for x in items]
    lex = _producer_lexicon(titles)
    splitter = ProducerSplitter(titles)
    rows, seen = [], set()
    for name, price, ribbon, sold in items:
        if (name, price) in seen or _is_not_wine(name) or _format(name) == 700:
            continue
        seen.add((name, price))
        guessed = False
        wine, producer = _split_title_producer(name)
        if not producer:
            wine, producer = _producer_from_text(name, "", lex)
            guessed = bool(producer)
        if not producer:
            wine, producer = _tail_producer(name)
            guessed = bool(producer)
            if producer and len(producer.split()) > 4:
                wine, producer, guessed = splitter.split(name)
        if producer:
            ym = re.search(r"\s+((?:19|20)\d{2})(\s+.*)?$", producer)      # 'Kellerei Bozen 2023' / 'Poggio Landi 2021 BIO'
            if ym:
                producer = producer[:ym.start()].strip()
                if ym.group(1) not in wine:
                    wine = f"{wine} {ym.group(1)}"
        r = _row(venue_id, _section_from_words(name), _tidy(wine), _tidy(producer) if producer else None,
                 f"{name} | {price} | {ribbon}", price=price, vintage_src=name, fmt_src=name)
        if sold:
            r.flags.append("sold_out")
        rows.append(_guess_row(r, guessed))
    return rows


# ==========================================================================
# 10. Price-list widgets of page builders
# ==========================================================================
def _builder_items(soup, item_sel, title_sel, price_sel, desc_sel):
    for item in soup.select(item_sel):
        sec_el = item.find_parent("details")
        if sec_el is not None:
            t = sec_el.select_one(".e-n-accordion-item-title-text, summary")
            section = clean_space(t.get_text(" ")) if t else ""
        else:
            h = item.find_previous(["h1", "h2", "h3", "h4", "h5"])
            section = clean_space(h.get_text(" ")) if h else ""
        te = item.select_one(title_sel)
        if not te:
            continue
        pe = item.select_one(price_sel)
        de = item.select_one(desc_sel)
        yield section, clean_space(te.get_text(" ")), clean_space(pe.get_text(" ")) if pe else "", \
            clean_space(de.get_text(" ")) if de else ""


def _price_list_rows(venue_id, entries, split):
    """entries: (section, title, price_txt, desc). split(title, desc) -> (wine, producer, region, guessed)."""
    rows = []
    for section, title, price_txt, desc in entries:
        if not _bottle_section(section) or _is_not_wine(title):
            continue
        nums = re.findall(r"\d{1,4}(?:[.,]\d{1,2})?", price_txt.replace("€", " "))
        if not nums:
            continue
        glass_sec = bool(GLASS_RX.search(section))
        if glass_sec and len(nums) < 2:
            continue                                      # by-the-glass only
        price = parse_price(max(nums, key=lambda x: float(x.replace(",", "."))))
        wine, producer, region, guessed = split(title, desc)
        if not wine:
            continue
        r = _row(venue_id, section.title() if section.isupper() else section, wine, producer,
                 f"{title} | {price_txt} | {desc}", price=price, region=region, vintage_src=f"{title} {desc}",
                 fmt_src=title)
        rows.append(_guess_row(r, guessed))
    return rows


def _split_desc_region_producer(title, desc):
    """Fresco: title = wine, description 'Region, Producer'."""
    parts = [x.strip() for x in desc.split(",")]
    if len(parts) >= 2:
        return title, parts[-1], parts[0], False
    return title, None, None, False


def _split_title_splitter_factory(titles):
    sp = ProducerSplitter([re.sub(r"\(.*?\)", " ", t) for t in titles])

    def split(title, desc):
        t = clean_space(re.sub(r"\((?:[^()]*?)\)\s*$", " ", title))
        w, p = _split_title_producer(t)
        if p:
            return w, p, None, False
        w, p, g = sp.split(t)
        return w, p, None, g
    return split


def elementor_desc_producer(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    return _price_list_rows(venue_id, _builder_items(soup, ".elementor-price-list-item", ".elementor-price-list-title",
                                                     ".elementor-price-list-price", ".elementor-price-list-description"),
                            _split_desc_region_producer)


def elementor_title_producer(venue_id: str, raw: bytes) -> list[WineRow]:
    """Elementor price list with 'Producer Wine 2023 (region)' titles."""
    soup = _soup(raw)
    entries = list(_builder_items(soup, ".elementor-price-list-item", ".elementor-price-list-title",
                                  ".elementor-price-list-price", ".elementor-price-list-description"))
    return _price_list_rows(venue_id, entries, _split_title_splitter_factory([e[1] for e in entries]))


def qode_pricing(venue_id: str, raw: bytes) -> list[WineRow]:
    """Qode/eltdf 'pricing' items: title = wine, description = producer,
    price 'bottle / glass*' ('25 / 6* €')."""
    soup = _soup(raw)
    entries = []
    for section, title, price_txt, desc in _builder_items(soup, ".eltdf-pricing-item", ".eltdf-pricing-title",
                                                          ".eltdf-pricing-price", ".eltdf-pricing-desc"):
        bottle = re.sub(r"/.*$", "", price_txt)          # '25 / 6* €' -> bottle 25
        entries.append((re.sub(r"(?i)calice|glass", "", section), title, bottle, desc))
    def split(t, d):
        if _upper_ratio(t) > 0.9 and len(d) > len(t) + 10:      # 'LAHERTE FRÈRES' + 'Champagne Les Grandes Crayères ...'
            return clean_space(re.sub(r"\(.*?\)|\d+%\s*\w+", " ", d)), t.title(), None, False
        return t, d or None, None, False
    return _price_list_rows(venue_id, entries, split)


def nectar_menu(venue_id: str, raw: bytes) -> list[WineRow]:
    """Salient/Nectar 'food menu' items (WPBakery): <h4><strong>Producer</strong>
    (Region)</h4> followed by items name / price / description."""
    soup = _soup(raw)
    rows = []
    for item in soup.select(".nectar_food_menu_item"):
        ne, pe = item.select_one(".item_name"), item.select_one(".item_price")
        if not ne or not pe:
            continue
        name = clean_space(ne.get_text(" "))
        de = item.select_one(".item_description")
        desc = clean_space(de.get_text(" ")) if de else ""
        h4 = item.find_previous("h4")
        h3 = item.find_previous("h3")
        producer, region = None, None
        if h4 is not None and (h3 is None or h3.sourceline is None or h4.sourceline is None or h4.sourceline > h3.sourceline):
            st = h4.find("strong")
            producer = clean_space(st.get_text(" ")) if st else clean_space(re.sub(r"\(.*?\)", "", h4.get_text(" ")))
            m = re.search(r"\(([^)]+)\)", h4.get_text(" "))
            region = m.group(1) if m else None
        sec = clean_space(h3.get_text(" ")) if h3 else ""
        title = item.find_previous(class_=re.compile(r"menu-title|vc_custom_heading"))
        if not _bottle_section(sec) or _is_not_wine(name):
            continue
        price = _price_any(pe.get_text())
        rows.append(_row(venue_id, sec, name, producer, f"{producer} | {name} | {pe.get_text(strip=True)} | {desc}",
                         price=price, region=region, vintage_src=name, fmt_src=f"{name} {desc}"))
    return rows


# ==========================================================================
# 11. Text PDFs
# ==========================================================================
def pdf_list_fetch(list_url: str) -> bytes:
    """Several PDFs given in list_url ('url1 | url2'), one blob (roma format)."""
    import base64
    s = requests.Session()
    out = []
    for u in _split_urls(list_url):
        r = _pget(u, s)
        out.append({"url": u, "b64": base64.b64encode(r.content).decode()})
    return json.dumps({"pdfs": out}).encode()


def _pdf_raws(raw: bytes) -> list[bytes]:
    import base64
    if raw[:4] == b"%PDF":
        return [raw]
    try:
        return [base64.b64decode(p["b64"]) for p in json.loads(raw)["pdfs"]]
    except (ValueError, KeyError, TypeError):
        return []


def _pdf_lines(raw: bytes, layout=True) -> list[str]:
    lines = []
    for pdf in _pdf_raws(raw):
        lines += [ZW_RX.sub("", l).rstrip() for l in _pdf_text(pdf, layout=layout).splitlines()]
    return lines


ITEM_LINE = re.compile(
    r"^(?P<body>\S.*?\S)\s+(?:(?P<year>(?:19|20)\d{2}|s\.\s?a\.?|n\.\s?v\.?|sa|nv)\s+)?(?:€\s*)?"
    r"(?P<price>\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?|\d{1,5}(?:[.,]\d{1,2})?)\s*(?:€|euro)?\s*$", re.I)
PRICE_ONLY = re.compile(r"^(?:€\s*)?(\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?|\d{1,5}(?:[.,]\d{1,2})?)\s*(?:€|euro)?$", re.I)
VINTAGE_ONLY = re.compile(r"^((?:19|20)\d{2}|s\.\s?a\.?)\s+(?:€\s*)?(\d{1,5}(?:[.,]\d{1,2})?)\s*€?$", re.I)
DESC_RX = re.compile(r"%|(?i:\d+[.,]?\d*\s*(?:l|lt|cl|ml)\b)|^\s*[a-zà-ÿ]|\(\s*\d|(?i:\bvol\b|\buve\b|vitign|grape)|·\s*\(")
SECTION_WORDS = re.compile(r"^(?:vini\s+)?(?:bollicine|spumanti|champagne|bianchi|rossi|rosati|rosé|orange|macerati|"
                           r"dolci|passiti|dessert|vini|sparkling|white|red|wines?|italian|italiane?|italia|francia|"
                           r"france|estero|esteri|mondo|world|grandi formati|magnum|mezze bottiglie|half bottles|"
                           r"selezione|carta)\b", re.I)


def _despace_caps(s: str) -> str:
    """'F E R R A R I · TRENTO' -> 'FERRARI · TRENTO' (letter-spaced headers)."""
    def fix(m):
        return m.group(0).replace(" ", "")
    s = re.sub(r"(?<![A-Za-zÀ-ÿ])(?:[A-ZÀ-Ý'’] ){2,}[A-ZÀ-Ý'’](?![A-Za-zÀ-ÿ])", fix, s)
    return re.sub(r"(?<=[A-ZÀ-Ý]) {2,}(?=[A-ZÀ-Ý])", " ", s)


def _is_section_line(s: str) -> bool:
    t = clean_space(s)
    return bool(SECTION_WORDS.match(t)) or _is_region(t.lower()) or _is_region(re.sub(r"\s*·.*$", "", t).lower())


def producer_header_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    return _producer_header(venue_id, raw, euro=False)


def producer_header_euro_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Same layout, but only amounts written with '€' are prices (Da Sacerno:
    '“Giulio” · Brut · 2010' has a year where other lists have a price)."""
    return _producer_header(venue_id, raw, euro=True)


def _producer_header(venue_id: str, raw: bytes, euro: bool) -> list[WineRow]:
    """Wine lists grouped by producer:

        PRODUCER (upper case, or less indented than its items)
          2020 Wine name DOC          € 18,00      <- item, year first or last
               grapes / place                      <- ignored
                              2013    550          <- another vintage, same wine
        Producer // Region (Staj)                  <- producer line AFTER the item

    Sections and regions (BOLLICINE, ROSSI, Toscana...) are recognised and
    not taken as producers; by-the-glass sections are skipped. Lines whose
    text is a description and whose price follows on another line (Da
    Sacerno) attach the price to the last item name.
    """
    lines = [_despace_caps(l) for l in _pdf_lines(raw)]
    rows: list[WineRow] = []
    producer, section, region = None, "", None
    pending = None             # item name waiting for its price
    last = None                # last item dict (for extra vintages / '//' producers)
    items = []

    def item_match(t):
        m = ITEM_LINE.match(t)
        if m and euro and "€" not in t[m.start("body") + len(m.group("body")):]:
            return None
        return m

    def is_item(i):
        return i < len(lines) and item_match(lines[i].strip() or "x") and not PRICE_ONLY.match(lines[i].strip())

    for i, line in enumerate(lines):
        s = line.strip()
        if not s or re.fullmatch(r"\d{1,3}", s) or re.match(r"(?:pagina|page)\s*:?\s*\d", s, re.I):
            continue
        indent = len(line) - len(line.lstrip())
        if "//" in s and not item_match(s):
            p = s.split("//")[0].strip()
            if last is not None and not last.get("producer_after"):
                last["producer"], last["producer_after"] = p, True
                last["region"] = s.split("//", 1)[1].strip()
            continue
        mv = VINTAGE_ONLY.match(s)
        if mv and last is not None and indent > 20:
            items.append(dict(last, year=mv.group(1), price=mv.group(2), raw=s))
            last = items[-1]
            continue
        mp = PRICE_ONLY.match(s)
        if mp and (not euro or "€" in s):
            if pending is not None:
                items.append(dict(pending, price=mp.group(1), raw=pending["raw"] + " | " + s))
                last, pending = items[-1], None
            continue
        m = item_match(s)
        if m and DESC_RX.search(m.group("body")) and pending is not None and not re.match(r"(?:19|20)\d{2}\s", s):
            items.append(dict(pending, price=m.group("price"), raw=pending["raw"] + " | " + s))
            last, pending = items[-1], None
            continue
        if m and euro and DESC_RX.search(m.group("body")):
            continue                                      # grapes line with a price but no name before it
        if m:
            body = m.group("body")
            year = m.group("year")
            ym = re.match(r"^((?:19|20)\d{2}|s\.\s?a\.?)\s+(.*)$", body, re.I)
            if ym:
                year, body = ym.group(1), ym.group(2)
            body = re.split(r"\s+\d{1,3}\s*%|\s{3,}", body)[0]
            if _is_section_line(body) or re.fullmatch(r"[\w’' -]{2,40}", body) and _is_region(body.lower()):
                continue                                          # table of contents: 'Puglia ..... 48'
            items.append(dict(name=body, year=year, price=m.group("price"), producer=producer, section=section,
                              region=region, raw=s))
            last, pending = items[-1], None
            continue
        # no price on the line: section, producer header, item name waiting for a price, or description
        if GLASS_RX.search(s) or (_is_section_line(s) and len(s) < 50):
            if _is_region(clean_space(re.sub(r"\s*·.*$", "", s)).lower()):
                region = clean_space(s).title()
            else:
                section = clean_space(s).title()
                if GLASS_RX.search(s):
                    section = "Calice"
            pending = None
            continue
        nxt = next((j for j in range(i + 1, min(i + 4, len(lines))) if lines[j].strip()), None)
        nxt_line = lines[nxt] if nxt is not None else ""
        nxt_indent = len(nxt_line) - len(nxt_line.lstrip())
        upper = _upper_ratio(s) > 0.8 and len(s) < 70 and not DESC_RX.search(s)
        less_indented = nxt is not None and is_item(nxt) and nxt_indent >= indent + 2 and not DESC_RX.search(s)
        if (upper or less_indented) and not re.match(r"^[“\"']", s):
            producer = clean_space(re.split(r"\s+·\s+|\s{3,}", s)[0])
            pending = None
            continue
        if not DESC_RX.search(s) and pending is None and (last is None or last.get("price") is not None):
            pending = dict(name=s, year=None, producer=producer, section=section, region=region, raw=s)
    for it in items:
        sec = it["section"] or ""
        if sec == "Calice" or not _bottle_section(sec):
            continue
        name = clean_space(re.sub(r"\s*·\s*", " · ", it["name"])).strip(" ·")
        if _is_not_wine(name):
            continue
        y = it.get("year")
        wine = name + (f" {y}" if y and not re.match(r"s\.?\s?a", y, re.I) and y not in name else "")
        prod = it.get("producer")
        if prod and re.match(r"(?:indice|index|sommario|contents)\b", prod, re.I):
            continue
        prod = _titlecase(prod) if prod else None
        rows.append(_row(venue_id, sec, wine, prod, it["raw"], price=parse_price(it["price"]),
                         region=it.get("region"), vintage_src=wine, fmt_src=it["raw"]))
    return rows


def dash_line_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """'Producer - Wine 2019     110' lines (Caruso, Grand Hotel Vesuvio).
    Producer before the first dash; sections from upper-case lines."""
    rows, section = [], ""
    for line in _pdf_lines(raw):
        s = line.strip()
        if not s:
            continue
        m = ITEM_LINE.match(s)
        if not m:
            if len(s) < 60 and _upper_ratio(s) > 0.8 and not re.search(r"\d", s):
                section = s.title()
            continue
        body = m.group("body")
        parts = re.split(r"\s+[-–]\s+", body, maxsplit=1)
        if len(parts) < 2 or not _bottle_section(section) or GLASS_RX.search(section):
            continue
        producer, wine = parts[0].strip(" –-"), parts[1]
        if _is_not_wine(wine) or not producer:
            continue
        y = m.group("year")
        rows.append(_row(venue_id, section, wine + (f" {y}" if y and y not in wine else ""), producer, s,
                         price=parse_price(m.group("price")), vintage_src=body + " " + (y or ""), fmt_src=s))
    return rows


def comma_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """'Producer, Wine     12' with '2022, 100% Grape' on the next line
    (Enoteca Violetta). Sections '... By the Glass' are skipped."""
    lines = [l for l in _pdf_lines(raw) if l.strip()]
    rows, section, glass = [], "", False
    for i, line in enumerate(lines):
        s = clean_space(line)
        if re.search(r"wines?\b|bollicine|champagne|sparkling", s, re.I) and not re.search(r"\d{2,}\s*$", s) and len(s) < 70:
            section, glass = re.sub(r"\s*by the (?:glass|bottle).*$", "", s, flags=re.I), bool(GLASS_RX.search(s))
            continue
        if re.search(r"by the (?:glass|bottle)", s, re.I) and len(s) < 70:
            glass = bool(GLASS_RX.search(s))
            continue
        m = re.match(r"^(?P<body>[^,]+,.+?)\s*(?P<price>\d{1,4})$", s)
        if not m or glass or not _bottle_section(section):
            continue
        producer, wine = [x.strip() for x in m.group("body").split(",", 1)]
        nxt = clean_space(lines[i + 1]) if i + 1 < len(lines) else ""
        ym = re.match(r"^((?:19|20)\d{2}|N\.?V\.?)\s*,\s*(.*)$", nxt, re.I)
        year = ym.group(1) if ym and ym.group(1)[0].isdigit() else None
        grapes = ym.group(2) if ym else None
        if _is_not_wine(wine):
            continue
        rows.append(_row(venue_id, section, wine + (f" {year}" if year else ""), producer, f"{s} | {nxt}",
                         price=float(m.group("price")), grapes=grapes))
    return rows


def upper_mid_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Upper-case catalogue lines 'APPELLATION PRODUCER LABEL 2021  € 11,00'
    (Bussotti), a year wrapped on the next line, region headings. The
    producer is the recurring run after the appellation (see _mid_producer)."""
    lines = _pdf_lines(raw)
    items, region = [], None
    for i, line in enumerate(lines):
        s = line.strip()
        if not s or re.match(r"(?:ENOTECA BUSSOTTI|Enoteca Storica|Prodotto\s+Prezzo|Vini d)", s):
            continue
        m = re.match(r"^(?P<body>.+?)\s+€\s*(?P<price>[\d.]+,\d{2})$", s)
        if m:
            items.append([m.group("body"), m.group("price"), region, s])
            continue
        if items and re.fullmatch(r"(?:19|20)\d{2}|[A-Z0-9' ]{2,30}", s) and len(line) - len(line.lstrip()) < 5 \
                and not _is_region(s.lower()):
            items[-1][0] += " " + s
            continue
        if _upper_ratio(s) > 0.9 and len(line) - len(line.lstrip()) > 20:
            region = s.title()
    split = _mid_producer([x[0] for x in items])
    rows = []
    for body, price, reg, rawl in items:
        if _is_not_wine(body) or _format(body) == 700:
            continue
        wine, producer = split.get(body, (body, None))
        r = _row(venue_id, _section_from_words(reg or "", body), wine.title(), _titlecase(producer), rawl,
                 price=parse_price(price), region=reg, vintage_src=body, fmt_src=body)
        rows.append(_guess_row(r, bool(producer)))
    return rows


def tail_line_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """'Appellation Label Producer 2020 € 35' lines (La Cantinella): producer
    at the end of the line, after the appellation and label."""
    rows, section = [], ""
    for line in _pdf_lines(raw):
        s = line.strip()
        if not s:
            continue
        m = ITEM_LINE.match(s)
        if not m or "€" not in s:
            if _upper_ratio(s) > 0.8 and len(s) < 70:
                section = re.sub(r"\s+[A-Z ]+ LIST$", "", s).title()
            continue
        body = m.group("body")
        if _is_not_wine(body) or GLASS_RX.search(section):
            continue
        wine, producer = _tail_producer(body)
        rows.append(_guess_row(_row(venue_id, section, wine, producer, s, price=parse_price(m.group("price")),
                                    vintage_src=body, fmt_src=body), bool(producer)))
    return rows


def footer_producer_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """'Wine "Appellation" 2022      30,00 €' then grapes, then
    'Producer // Region' (Staj): the producer line follows the item."""
    lines = [l.strip() for l in _pdf_lines(raw) if l.strip()]
    rows, section = [], ""
    for i, s in enumerate(lines):
        m = ITEM_LINE.match(s)
        if not m or "€" not in s:
            if len(s) < 40 and not re.search(r"//|\d", s) and (SECTION_WORDS.match(s) or GLASS_RX.search(s)
                                                                or re.match(r"(?:vini\s+)?(?:bollicin|bianc|ross|rosat|orange|dolc)", s, re.I)):
                section = s
            continue
        producer, region = None, None
        for j in range(i + 1, min(i + 5, len(lines))):
            if ITEM_LINE.match(lines[j]) and "€" in lines[j]:
                break
            if "//" in lines[j]:
                producer, region = [x.strip() for x in lines[j].split("//", 1)]
                break
        body = re.sub(r"\s{2,}.*$", "", m.group("body"))
        body = clean_space(re.sub(r'"?TRIPLE A"?|\*{2,}.*$', " ", body))
        if not producer or not _bottle_section(section) or GLASS_RX.search(section) or _is_not_wine(body):
            continue                       # every wine of these lists has its 'Producer // Region' line
        rows.append(_row(venue_id, section, body, producer, s, price=parse_price(m.group("price")), region=region,
                         vintage_src=body, fmt_src=body))
    return rows


# ==========================================================================
# 12. Venue-specific HTML wine lists and shops
# ==========================================================================
def tomkat_list(venue_id: str, raw: bytes) -> list[WineRow]:
    """Tomkat (Shopify theme section 'tk-list'): 'Producer – Wine 2023',
    price, grapes; tabs = colour, groups = country."""
    soup = _soup(raw)
    rows = []
    for panel in soup.select(".tk-list__panel") or [soup]:
        tab = None
        if panel.get("aria-labelledby"):
            t = soup.find(id=panel["aria-labelledby"])
            tab = clean_space(t.get_text(" ")) if t else None
        for grp in panel.select(".tk-list__group"):
            gt = grp.select_one(".tk-list__group-title")
            group = clean_space(gt.get_text(" ")) if gt else ""
            sec = clean_space(f"{tab or ''} {group}")
            if GLASS_RX.search(sec) or not _bottle_section(sec):
                continue
            for li in grp.select(".tk-list__item"):
                ne, pe = li.select_one(".tk-list__name"), li.select_one(".tk-list__price")
                if not ne or not pe:
                    continue
                name = clean_space(ne.get_text(" "))
                de = li.select_one(".tk-list__desc")
                grapes = clean_space(de.get_text(" ")) if de else None
                parts = re.split(r"\s+[–-]\s+", name, maxsplit=1)
                producer, wine = (parts[0], parts[1]) if len(parts) == 2 else (None, name)
                if _is_not_wine(wine):
                    continue
                rows.append(_row(venue_id, sec, wine, producer, f"{name} | {pe.get_text(strip=True)} | {grapes}",
                                 price=_price_any(pe.get_text()), grapes=grapes,
                                 fmt=1500 if re.search(r"magnum", name, re.I) else None))
    return rows


def year_price_name_lines(venue_id: str, raw: bytes) -> list[WineRow]:
    """Radicale: three lines per wine - vintage (or 'S.A.'), price,
    'PRODUCER – REGION – WINE' (producer = first dash part); a bracketed
    description follows."""
    lines = _lines(raw)
    rows, section = [], ""
    for i in range(len(lines) - 2):
        a, b, c = lines[i], lines[i + 1], lines[i + 2]
        if re.fullmatch(r"(?:19|20)\d{2}|s\.?\s?a\.?|n\.?\s?v\.?|-", a, re.I) and re.fullmatch(r"€?\s*\d{1,4}(?:[.,]\d{1,2})?\s*€?", b):
            parts = [x.strip() for x in re.split(r"\s+[–-]\s+", c) if x.strip()]
            if len(parts) < 2 or _is_not_wine(c):
                continue
            producer = parts[0]
            rest = [x for x in parts[1:] if not _is_region(x.lower())]
            wine = " – ".join(rest) or parts[1]
            sec = next((lines[j] for j in range(i, max(0, i - 60), -1) if len(lines[j]) < 40
                        and re.search(r"bollicin|spumant|champagne|bianch|ross[io]|rosat|orange|dolc|dessert|calice|bicchiere", lines[j], re.I)
                        and not re.search(r"[–]|\d", lines[j])), section)
            if GLASS_RX.search(sec):
                continue
            rows.append(_row(venue_id, sec.title(), wine + (f" {a}" if a[0].isdigit() else ""), _titlecase(producer),
                             f"{a} | {b} | {c}", price=_price_any(b), vintage_src=a))
    return rows


def dish_cards(venue_id: str, raw: bytes) -> list[WineRow]:
    """Trattoria del Golfo: <article class="dish vino" data-prezzo> with
    data-titolo 'Wine · Producer'."""
    soup = _soup(raw)
    rows = []
    for art in soup.select("article.vino"):
        et = art.select_one("[data-titolo]")
        title = clean_space(et["data-titolo"]) if et else ""
        name_el = art.select_one(".vino-nome, .dish-name, h3, h4")
        prod_el = art.select_one(".vino-prod")
        if " · " in title:
            wine, producer = title.split(" · ", 1)
        else:
            wine = clean_space(name_el.get_text(" ")) if name_el else title
            producer = clean_space(prod_el.get_text(" ").split("·")[0]) if prod_el else None
        sec = art.get("data-tipo") or ""
        price = parse_price(art.get("data-prezzo") or "")
        if not wine or _is_not_wine(wine) or GLASS_RX.search(sec):
            continue
        rows.append(_row(venue_id, sec.title(), wine, producer, f"{title} | {art.get('data-prezzo')} | {sec}",
                         price=price, fmt_src=wine))
    return rows


def label_dash_producer(venue_id: str, raw: bytes) -> list[WineRow]:
    """Veritas Napoli: '<b>Label</b> – Producer' then 'Grapes ... – € 145'
    paragraphs, sub-sections in <h5>, sections in accordion titles."""
    soup = _soup(raw)
    rows = []
    for p in soup.select("p"):
        b = p.find(["b", "strong"])
        txt = clean_space(p.get_text(" "))
        if not b or not re.match(r"^.+?\s+[–-]\s+\S", txt) or "€" in txt:
            continue
        nxt = p.find_next_sibling("p")
        ptxt = clean_space(nxt.get_text(" ")) if nxt else ""
        m = re.search(r"[–-]\s*€\s*(\d{1,4}(?:[.,]\d{1,2})?)\s*$", ptxt)
        if not m:
            continue
        label = clean_space(b.get_text(" "))
        producer = clean_space(re.sub(r"[^\w\s'’.&-]", " ", txt[len(label):]).strip(" –-"))
        det = p.find_parent("details")
        sec = clean_space(det.select_one("summary").get_text(" ")) if det is not None and det.select_one("summary") else ""
        if not _bottle_section(sec) or GLASS_RX.search(sec):
            continue
        desc = re.sub(r"\s*[–-]\s*€.*$", "", ptxt)
        desc = ABV_STRIP.sub("", desc)
        wine = clean_space(f"{label} {desc}")
        rows.append(_row(venue_id, sec, wine, producer or None, f"{txt} | {ptxt}", price=parse_price(m.group(1)),
                         vintage_src=wine, fmt_src=wine))
    return rows


ABV_STRIP = re.compile(r"\s*\d{1,2}(?:[.,]\d)?\s*%\s*vol\.?", re.I)


def name_meta_prices(venue_id: str, raw: bytes) -> list[WineRow]:
    """Camera con Vista (React list): <h3> wine, 'Producer · PLACE' line,
    one or two prices (glass, bottle): the last one is the bottle."""
    soup = _soup(raw)
    rows = []
    for h in soup.select("h3"):
        box = h.find_parent(class_=re.compile(r"\bgroup\b")) or h.parent.parent
        meta = box.select_one("p")
        prices = [clean_space(x.get_text("")) for x in box.select(".price-text")]
        if not meta or not prices:
            continue
        n = len(prices) // 2 if len(prices) % 2 == 0 and len(prices) >= 2 else len(prices)
        prices = prices[:n]                      # desktop and mobile copies
        name = clean_space(h.get_text(" "))
        producer, _, place = clean_space(meta.get_text(" ")).partition(" · ")
        sec_el = h.find_previous(["h2"])
        sec = clean_space(sec_el.get_text(" ")) if sec_el else ""
        if not _bottle_section(sec) or _is_not_wine(name):
            continue
        price = _price_any(prices[-1])
        if len(prices) == 1 and GLASS_RX.search(sec):
            continue
        rows.append(_row(venue_id, sec, name.title() if name.isupper() else name, producer or None,
                         f"{name} | {meta.get_text(' ', strip=True)} | {' / '.join(prices)}", price=price,
                         region=place.title() or None, fmt_src=name))
    return rows


def bullet_pipe_list(venue_id: str, raw: bytes) -> list[WineRow]:
    """Le Stanze: '• <strong>Label</strong> | Appellation Producer <i>[35,00€]</i>'
    lines under <h2> sections."""
    soup = _soup(raw)
    rows = []
    for p in soup.select("p"):
        h = p.find_previous("h2")
        sec = clean_space(h.get_text(" ")) if h else ""
        if not _bottle_section(sec) or GLASS_RX.search(sec):
            continue
        html = str(p)
        for chunk in re.split(r"<br\s*/?>", html):
            t = clean_space(BeautifulSoup(chunk, "lxml").get_text(" "))
            m = re.match(r"^•?\s*(?P<label>[^|]+?)\s*\|\s*(?P<rest>.+?)\s*\[(?P<price>[^\]]+)\]", t)
            if not m:
                continue
            label, rest = m.group("label"), m.group("rest")
            wine, producer = _tail_producer(rest)
            if _is_not_wine(label + " " + rest):
                continue
            rows.append(_guess_row(_row(venue_id, sec, f"{label} {wine}", producer, t, price=_price_any(m.group("price")),
                                        vintage_src=t, fmt_src=t), bool(producer)))
    return rows


def netflare_menu(venue_id: str, raw: bytes) -> list[WineRow]:
    """netflare.it menus (Alma): h2 colour, h3 region, .product-name
    'Label, Producer' or 'Producer' alone, .price, .desc 'Appellation - grapes - abv'."""
    soup = _soup(raw)
    rows = []
    for prod in soup.select("div.product"):
        ne, pe = prod.select_one(".product-name"), prod.select_one(".price")
        if not ne or not pe:
            continue
        name = clean_space(ne.get_text(" "))
        de = prod.select_one(".desc")
        desc = clean_space(de.get_text(" ")) if de else ""
        h2, h3 = prod.find_previous("h2"), prod.find_previous("h3")
        sec = clean_space(h2.get_text(" ")) if h2 else ""
        if not _bottle_section(sec) or GLASS_RX.search(sec) or _is_not_wine(name):
            continue
        appellation = clean_space(re.split(r"\s+[-–�]\s+", desc)[0]) if desc else ""
        guessed = False
        if "," in name:
            label, producer = [x.strip() for x in name.rsplit(",", 1)]
            wine = f"{label} {appellation}".strip()
        else:
            w, producer = _tail_producer(name)
            if producer and w and w != name:
                wine, guessed = f"{w} {appellation}".strip(), True
            else:                                   # 'Adanti' + 'Sagrantino di Montefalco DOCG'
                producer, wine, guessed = name, appellation or name, True
        rows.append(_guess_row(_row(venue_id, sec.title(), wine, producer, f"{name} | {pe.get_text(strip=True)} | {desc}",
                                    price=_price_any(pe.get_text()), region=clean_space(h3.get_text(" ")).title() if h3 else None,
                                    vintage_src=f"{name} {desc}", fmt_src=name), guessed))
    return rows


# --------------------------------------------------------------------------
# Paginated shops without a platform API: fetch every page (next links)
# --------------------------------------------------------------------------
NEXT_SEL = "a.next, a[rel=next], link[rel=next], li.next a, a.page-next, a[aria-label*=Next], a[aria-label*=Successiv], " \
           "a.next_page, .pagination a[title*=succ], a[title=Avanti]"


def paged_fetch(list_url: str) -> bytes:
    """Every page of each URL in list_url ('url1 | url2'), following the
    'next' link; '{page}' in a URL is a page-number template instead."""
    s = requests.Session()
    pages, seen_urls = [], set()
    for start in _split_urls(list_url):
        if "{page}" in start or "{page0}" in start:
            prev = None
            for n in range(1, MAX_PAGES + 1):
                url = start.replace("{page}", str(n)).replace("{page0}", str(n - 1))
                try:
                    html = _page_text(_pget(url, s))
                except requests.HTTPError:
                    if n == 1:
                        raise
                    break                       # past the last page some hosts answer 404/502
                sig = sorted(set(re.findall(r'href="([^"]+)"', html)))
                if sig == prev:
                    break
                prev = sig
                pages.append({"url": url, "html": html})
            continue
        url = start
        for _ in range(MAX_PAGES):
            if url in seen_urls:
                break
            seen_urls.add(url)
            html = _page_text(_pget(url, s))
            pages.append({"url": url, "html": html})
            nxt = _soup(html).select_one(NEXT_SEL)
            if not nxt or not nxt.get("href"):
                break
            url = urljoin(url, htmllib.unescape(nxt["href"]))
    return _blob(pages)


def div_table_shop(venue_id: str, raw: bytes) -> list[WineRow]:
    """Enoteca Vanni (WooCommerce, custom loop): divTableRow cells
    colour | producer | wine | price | region|appellation."""
    rows, seen = [], set()
    for pg in _pages(raw):
        for tr in _soup(pg["html"]).select(".divTableRow"):
            cells = tr.select(".divTableCell, .divTableCell-right")
            if len(cells) < 4:
                continue
            colour = clean_space(cells[0].get_text(" "))
            producer = clean_space(cells[1].get_text(" "))
            a = cells[2].select_one("a")
            wine = clean_space(cells[2].get_text(" "))
            key = a.get("href") if a else wine
            if key in seen:
                continue
            seen.add(key)
            price = _price_any(cells[3].get_text(" "))
            tag = clean_space(cells[4].get_text(" ")) if len(cells) > 4 else ""
            if not wine or _is_not_wine(wine, colour) or re.search(r"liquor|distill|grapp|birr|olio", colour, re.I):
                continue
            rows.append(_row(venue_id, colour.title(), wine, producer or None, f"{colour} | {producer} | {wine} | {price} | {tag}",
                             price=price, region=tag.split("|")[0].title() or None))
    return rows


def entry_cards_shop(venue_id: str, raw: bytes) -> list[WineRow]:
    """Obsequium: article.entry headers h3 appellation, h2 wine, h4 producer
    (link to the producer page) and a price."""
    rows, seen = [], set()
    for pg in _pages(raw):
        for art in _soup(pg["html"]).select("article.entry"):
            h2, h3, h4 = art.select_one("h2"), art.select_one("h3"), art.select_one("h4")
            if not h2 or not h4:
                continue
            a = h2.select_one("a")
            key = a.get("href") if a else h2.get_text()
            if key in seen:
                continue
            seen.add(key)
            name = clean_space(h2.get_text(" "))
            den = clean_space(h3.get_text(" ")) if h3 else ""
            producer = clean_space(h4.get_text(" "))
            txt = clean_space(art.get_text(" "))
            m = re.search(r"(\d{1,3}(?:\.\d{3})*(?:,\d{2})?|\d{1,5})\s*€", txt)
            if _is_not_wine(name, den) or re.search(r"servizio|accessori|pulltex|sciabol|bicchier", den + " " + name, re.I):
                continue
            wine = clean_space(re.sub(r"^" + re.escape(producer) + r"\b", "", name, flags=re.I)) or name
            rows.append(_row(venue_id, _section_from_words(den, name), (wine.title() if wine.isupper() else wine),
                             _titlecase(producer), f"{den} | {name} | {producer} | {m.group(0) if m else ''}",
                             price=parse_price(m.group(1)) if m else None, region=den.title() or None))
    return rows


def opencart_grid(venue_id: str, raw: bytes) -> list[WineRow]:
    """OpenCart product grid (Grotta del Brunello): '.product-block' name +
    price; names 'Appellation Producer' -> producer at the end."""
    rows, seen = [], set()
    for pg in _pages(raw):
        soup = _soup(pg["html"])
        h1 = soup.select_one("h1")
        cat = clean_space(h1.get_text(" ")) if h1 else ""
        for blk in soup.select(".product-block, .product-thumb, .product-layout"):
            ne = blk.select_one(".name a, h4 a, .caption a")
            if not ne:
                continue
            name = clean_space(ne.get_text(" "))
            if name in seen or _is_not_wine(name, cat):
                continue
            seen.add(name)
            pe = blk.select_one(".price-new, .price")
            price = _price_any(pe.get_text(" ")) if pe else None
            body = re.sub(r"\bD\.O\.C\.G\.|\bD\.O\.C\.|\bI\.G\.T\.", lambda m: m.group(0).replace(".", ""), name)
            body = re.sub(r"\s+di\s+(?=Azienda|Tenuta|Fattoria|Podere|Castello|Cantina)", " ", body)
            wine, producer = _tail_producer(body)
            rows.append(_guess_row(_row(venue_id, _section_from_words(cat, name), wine, producer, f"{name} | {price} | {cat}",
                                        price=price, vintage_src=name, fmt_src=name), bool(producer)))
    return rows


def brand_class_tiles(venue_id: str, raw: bytes) -> list[WineRow]:
    """Enoteca Marconcini: li.wdprd tiles; the producer is the tile's CSS
    class ('San-Giusto-a-Rentennano'), data-price the price."""
    rows, seen = [], set()
    for pg in _pages(raw):
        soup = _soup(pg["html"])
        h1 = soup.select_one("h1, h2")
        cat = clean_space(h1.get_text(" ")) if h1 else ""
        for li in soup.select("li.wdprd"):
            st = li.select_one("strong")
            if not st:
                continue
            name = clean_space(st.get_text(" "))
            if (name, li.get("data-id")) in seen:
                continue
            seen.add((name, li.get("data-id")))
            cls = [c for c in li.get("class", []) if c != "wdprd" and not c.startswith("filtro_")]
            producer = cls[0].replace("-", " ") if cls else None
            if producer and not re.search(re.escape(producer.split()[0]), name, re.I):
                # class slug lost accents/apostrophes: take the matching words from the title
                pass
            if producer:
                m = re.search(r"\b" + r"[\W_]+".join(map(re.escape, producer.split())) + r"\b", name, re.I)
                if m:
                    producer = m.group(0)
            if _is_not_wine(name) or li.get("data-brand", "Vino") not in ("Vino", "", None) and not _looks_like_wine(name):
                continue
            wine = clean_space(re.sub(r"^vino\s+(?:rosso|bianco|rosato|spumante|dolce)?\s*", "", name, flags=re.I))
            if producer:
                wine = clean_space(re.sub(re.escape(producer), " ", wine, flags=re.I)) or wine
            price = parse_price(li.get("data-price") or "") or None
            rows.append(_row(venue_id, _section_from_words(cat, name), wine, producer, f"{name} | {li.get('data-price')} | {' '.join(cls)}",
                             price=price, vintage_src=name, fmt_src=name.replace("cl.75", "75 cl").replace("cl 75", "75 cl")))
    return rows


def gridbox_store(venue_id: str, raw: bytes) -> list[WineRow]:
    """Joomla Gridbox store (Vineria Moderna): .ba-store-app-product with
    title, the producer as 'aziende' sub-category, price."""
    rows, seen = [], set()
    for pg in _pages(raw):
        soup = _soup(pg["html"])
        for p in soup.select(".ba-store-app-product"):
            te = p.select_one(".ba-blog-post-title, h3, h2")
            if not te:
                continue
            name = clean_space(te.get_text(" "))
            az = p.select_one('.ba-blog-post-category a[href*="/aziende/"], .ba-blog-post-category a')
            producer = clean_space(az.get_text(" ")) if az else None
            if not producer:
                subs = [clean_space(x.get_text(" ")) for x in p.select(".ba-app-sub-category")]
                producer = subs[0] if subs else None
            pe = p.select_one(".ba-blog-post-add-to-cart-price, .ba-store-app-price, [class*=price]")
            price = _price_any(pe.get_text(" ")) if pe else None
            if price is None:
                m = re.search(r"€\s*\|?\s*(\d{1,4}(?:[.,]\d{2})?)", clean_space(p.get_text(" | ")))
                price = parse_price(m.group(1)) if m else None
            key = (name, producer, price)
            if key in seen or _is_not_wine(name):
                continue
            seen.add(key)
            rows.append(_row(venue_id, _section_from_words(pg.get("url", "")), name, producer, f"{name} | {producer} | {price}",
                             price=price, vintage_src=name, fmt_src=name))
    return rows


def offer_cards(venue_id: str, raw: bytes) -> list[WineRow]:
    """Enoteca San Giorgio (Montalcino): cards 'Label 2020 Producer<br>Appellation',
    size subtitle, price (first amount; the second is the crossed-out one).
    When the label is the estate ('Cerbaiona 2020'), the label is the producer."""
    items = []
    for pg in _pages(raw):
        for h in _soup(pg["html"]).select("h3.card-title"):
            sp = h.select_one("span") or h
            parts = [clean_space(x) for x in sp.get_text("\n").split("\n") if clean_space(x)]
            if not parts:
                continue
            box = h.find_parent(class_=re.compile(r"row|card"))
            sub = box.select_one("h4") if box else None
            txt = box.get_text(" ") if box else ""
            m = re.search(r"(\d{1,3}(?:\.\d{3})*,\d{2})\s*(?:€|â)", txt)
            items.append((parts[0], parts[1] if len(parts) > 1 else "", clean_space(sub.get_text(" ")) if sub else "",
                          parse_price(m.group(1)) if m else None))
    rows, seen = [], set()
    for first, den, size, price in items:
        if (first, den, size, price) in seen:
            continue
        seen.add((first, den, size, price))
        if _is_not_wine(first, den):
            continue
        yr = YEAR_RX.search(first)
        label, after = (first[:yr.start()].strip(), first[yr.end():].strip()) if yr else (first, "")
        if after:
            producer, wine = after, f"{den} {label}"
        else:
            producer, wine = label, den
        wine = clean_space(wine + (f" {yr.group(0)}" if yr else ""))
        wine, producer = _fix_producer(wine, producer)
        r = _row(venue_id, _section_from_words(den), wine, producer, f"{first} | {den} | {size} | {price}",
                 price=price, fmt_src=size.replace("ml", " ml"))
        if not after:
            r.flags.append("producer_guess")
        rows.append(r)
    return rows


def region_price_lines(venue_id: str, raw: bytes) -> list[WineRow]:
    """Angolo Divino: one page per region, 'Wine “Label” Az. Producer 2019
    (nat) € 40,00' possibly split over several text nodes; 'non disponibile'
    lines are skipped."""
    rows = []
    for pg in _pages(raw):
        soup = _soup(pg["html"])
        h1 = soup.select_one("h1")
        region = clean_space(h1.get_text(" ")).title() if h1 else None
        content = soup.select_one(".et_pb_text_inner, .entry-content, article") or soup
        for x in content(["script", "style"]):
            x.decompose()
        blocks = [clean_space(b.get_text(" ")) for b in content.select("p, li")] or \
            [clean_space(x) for x in content.get_text("\n").split("\n")]
        buf = ""
        for b in blocks:
            buf = clean_space(f"{buf} {b}")
            if re.search(r"non disponib", buf, re.I):
                buf = ""
                continue
            m = re.search(r"(?:€|\be\b)\s*(\d{1,4}(?:[.,]\d{2})?)\s*$", buf)
            if not m:
                if len(buf) > 300:
                    buf = ""
                continue
            body = clean_space(buf[:m.start()])
            buf = ""
            body = re.sub(r"\(\s*[^)]*\)?\s*$", "", body).strip()
            mm = re.search(r"\b(?:Az\.?(?:\s*Agr\.?)?|Fatt\.|Fattoria|Tenuta|Cantina|Marchesi)\s*\.?\s*(.+)$", body)
            if mm:
                head = body[:mm.start()].strip()
                prod_part = mm.group(0)
                producer = re.sub(r"^Az\.?\s*(?:Agr\.?)?\s*\.?\s*", "", prod_part).strip()
                producer = clean_space(re.sub(r"\s*(?:\b(?:19|20)\d{2}\b|\b0\d{2}\b|Riserva|WA \d+).*$", "", producer))
                tail = prod_part[len(producer) + (len(prod_part) - len(prod_part.lstrip())):]
                yr = YEAR_RX.search(body)
                wine = clean_space(head + (" Riserva" if re.search(r"Riserva", tail) else "") + (f" {yr.group(0)}" if yr else ""))
            else:
                wine, producer = _tail_producer(body)
            if not wine or _is_not_wine(body):
                continue
            rows.append(_row(venue_id, _section_from_words(body), wine or body, producer or None,
                             f"{body} | {m.group(0)}", price=parse_price(m.group(1)), region=region,
                             vintage_src=body))
    return rows


def class_cells_table(venue_id: str, raw: bytes) -> list[WineRow]:
    """Molesini Market search pages: table rows whose cells carry classes
    'list text' (wine), 'price', 'product' (vintage) and 'prod' (producer);
    the type icon's title is the colour."""
    rows, seen = [], set()
    for pg in _pages(raw):
        for tr in _soup(pg["html"]).select("table tbody tr"):
            name_td = next((td for td in tr.select("td.list.text") if "mobile" not in td.get("class", [])), None)
            price_td, prod_td = tr.select_one("td.price"), tr.select_one("td.prod")
            year_td = next((td for td in tr.select("td.product") if YEAR_RX.fullmatch(clean_space(td.get_text()))), None)
            if not name_td or not price_td:
                continue
            img = tr.select_one("td.info img")
            colour = img.get("title", "") if img else ""
            name = clean_space(name_td.get_text(" "))
            producer = clean_space(prod_td.get_text(" ")) if prod_td else None
            year = clean_space(year_td.get_text()) if year_td else ""
            key = (name, producer, year)
            if key in seen or _is_not_wine(name, colour) or re.search(r"distillat|grappa|liquor", colour, re.I):
                continue
            seen.add(key)
            rows.append(_row(venue_id, _section_from_words(colour, name), name + (f" {year}" if year else ""),
                             _titlecase(producer), f"{colour} | {name} | {price_td.get_text(strip=True)} | {year} | {producer}",
                             price=_price_any(price_td.get_text())))
    return rows


# --------------------------------------------------------------------------
# Trimani (ASP catalogue): a search per type keeps its result list in the
# session; pages are 'elenco_articoli.asp?pag=N'. Names start with the
# producer ('Abbona Barolo docg 2022 cl. 150').
# --------------------------------------------------------------------------
TRIMANI_TYPES = ["Champagne", "Franciacorta", "Sauternes", "Spumante", "Spumante dessert", "Vino bianco",
                 "Vino dessert", "Vino novello", "Vino rosato", "Vino rosso"]


def trimani_fetch(list_url: str) -> bytes:
    base = list_url.rstrip("/") + "/"
    s = requests.Session()
    _pget(base, s)                                          # session cookie
    pages = []
    for t in TRIMANI_TYPES:
        q = f"{base}elenco_articoli.asp?ric=1&articolo=&tipologia={requests.utils.quote(t)}&nazione=&regione=&formato=&prezzo="
        html = _page_text(_pget(q, s))
        pages.append({"url": q, "cat": t, "html": html})
        last = max([int(x) for x in re.findall(r"elenco_articoli\.asp\?pag=(\d+)", html)] or [1])
        for n in range(2, min(last, 150) + 1):
            u = f"{base}elenco_articoli.asp?pag={n}&ordine=&s="
            pages.append({"url": u, "cat": t, "html": _page_text(_pget(u, s))})
    return _blob(pages)


def trimani(venue_id: str, raw: bytes) -> list[WineRow]:
    items, seen = [], set()
    for pg in _pages(raw):
        for tr in _soup(pg["html"]).select("tr.total"):
            a = tr.select_one('a[href*="scheda_articolo"]')
            tds = tr.find_all("td")
            if not a or len(tds) < 3:
                continue
            idart = re.search(r"idarticolo=(\d+)", a["href"])
            key = idart.group(1) if idart else a.get_text()
            if key in seen:
                continue
            seen.add(key)
            items.append((pg.get("cat", ""), clean_space(a.get_text(" ")), clean_space(tds[1].get_text(" ")),
                          clean_space(tds[2].get_text(" "))))
    splitter = ProducerSplitter([re.sub(r"\s+cl\.\s*[\d.]+$", "", n) for _, n, _, _ in items])
    rows = []
    for cat, name, fmt, price in items:
        if _is_not_wine(name):
            continue
        core = re.sub(r"\s+cl\.\s*[\d.,]+$", "", name)
        wine, producer, guessed = splitter.split(core)
        ml = None
        try:
            ml = int(round(float(fmt.replace(",", ".")) * 10)) if fmt else None
        except ValueError:
            ml = None
        rows.append(_guess_row(_row(venue_id, _section_from_words(cat), wine, producer, f"{name} | {fmt} | {price} | {cat}",
                                    price=_price_any(price), vintage_src=core, fmt=ml if ml and 180 <= ml <= 18000 else None),
                               guessed))
    return rows


def divi_links_fetch(list_url: str) -> bytes:
    """Divi pages whose region tiles are 'clickable modules' (links only in
    et_link_options_data): fetch every linked page under list_url's path,
    skipping spirits/oil/whisky pages."""
    s = requests.Session()
    html = _page_text(_pget(list_url, s))
    urls = []
    for u in re.findall(r'https?:\\\\?/\\\\?/[^"\s]+', html):
        u = u.replace("\\/", "/")
        if u.startswith(list_url) and u.rstrip("/") != list_url.rstrip("/") and u not in urls \
                and not re.search(r"grapp|acquavit|olio|aceto|whisk|distill|liquor|birr", u):
            urls.append(u)
    for a in _soup(html).select("a[href]"):
        u = urljoin(list_url, a["href"])
        if u.startswith(list_url) and u.rstrip("/") != list_url.rstrip("/") and u not in urls \
                and not re.search(r"grapp|acquavit|olio|aceto|whisk|distill|liquor|birr|#", u):
            urls.append(u)
    return _blob([{"url": u, "html": _page_text(_pget(u, s))} for u in urls])


# --------------------------------------------------------------------------
# VirtueMart with 'results,1-150' pager (Enoteca Vinarius): a parent
# category with no products of its own lists sub-categories (regions).
# --------------------------------------------------------------------------
def vm_results_fetch(list_url: str) -> bytes:
    s = requests.Session()
    pages = []
    queue = list(_split_urls(list_url))
    done = set()
    while queue:
        cat = queue.pop(0).rstrip("/")
        if cat in done:
            continue
        done.add(cat)
        seen = set()
        for start in range(1, 150 * MAX_PAGES, 150):
            url = f"{cat}/results,{start}-{start + 149}"
            html = _page_text(_pget(url, s))
            soup = _soup(html)
            items = soup.select("div.product-item")
            ids = {(i.select_one("[data-productid]") or {}).get("data-productid") for i in items}
            if not items:
                if start == 1:      # parent category: follow its sub-categories
                    path = urlparse(cat).path
                    for a in soup.select("a[href]"):
                        h = a["href"].split("?")[0].rstrip("/")
                        if re.fullmatch(re.escape(path) + r"/\d+-[\w-]+", h) and not h.endswith("altro"):
                            queue.append(urljoin(cat, h))
                break
            if ids <= seen:
                break
            seen |= ids
            pages.append({"url": url, "html": "".join(str(i) for i in items)})
            if len(items) < 150:
                break
    return _blob(pages)


def vm_products(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, seen = [], set()
    for pg in _pages(raw):
        for it in _soup(pg["html"]).select("div.product-item"):
            a = it.select_one(".product-name a")
            if not a:
                continue
            name = clean_space(a.get_text(" "))
            href = a.get("href", "")
            if href in seen:
                continue
            seen.add(href)
            cat = clean_space(it.select_one(".category-name").get_text(" ")) if it.select_one(".category-name") else ""
            pe = it.select_one(".PricesalesPrice span.PricesalesPrice, .PricesalesPrice")
            price = _price_any(pe.get_text(" ")) if pe else None
            if _is_not_wine(name, cat) or _format(name) == 700:
                continue
            body = re.sub(r"\b(?:cl|lt)\.?\s*\d+(?:[.,]\d+)?\b", " ", name, flags=re.I)
            wine, producer = _tail_producer(body)
            rows.append(_guess_row(_row(venue_id, _section_from_words(name), wine, producer, f"{name} | {cat} | {price}",
                                        price=price, region=cat or None, vintage_src=name,
                                        fmt_src=re.sub(r"\bcl\.?\s*(\d+)", r"\1 cl", href.replace("-", " "))),
                                   bool(producer)))
    return rows


# --------------------------------------------------------------------------
# Magento 2 product grids ('?p=N'; the last page repeats): name + price,
# producer at the end of 'Appellation Label Producer 2024' names.
# --------------------------------------------------------------------------
def magento2_fetch(list_url: str) -> bytes:
    s = requests.Session()
    pages, seen = [], set()
    for cat in _split_urls(list_url):
        for n in range(1, MAX_PAGES + 1):
            url = cat if n == 1 else f"{cat}{'&' if '?' in cat else '?'}p={n}"
            html = _page_text(_pget(url, s))
            items = _soup(html).select("li.product-item")
            ids = {(i.select_one("[data-product-id]") or {}).get("data-product-id") or i.get_text()[:80] for i in items}
            if not items or ids <= seen:
                break
            seen |= ids
            pages.append({"url": url, "html": "".join(str(i) for i in items)})
    return _blob(pages)


def magento2_grid(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, seen = [], set()
    for pg in _pages(raw):
        for it in _soup(pg["html"]).select("li.product-item"):
            a = it.select_one(".product-item-link")
            if not a:
                continue
            name = clean_space(a.get_text(" "))
            if name in seen or _is_not_wine(name) or _format(name) == 700:
                continue
            seen.add(name)
            pe = it.select_one("[data-price-type=finalPrice] .price, .price")
            price = _price_any(pe.get_text(" ")) if pe else None
            lines = [clean_space(x) for x in it.get_text("\n").split("\n") if clean_space(x)]
            region = next((l for l in lines if _is_region(l.lower())), None)
            wine, producer = _tail_producer(name)
            rows.append(_guess_row(_row(venue_id, _section_from_words(name), wine, producer, f"{name} | {region} | {price}",
                                        price=price, region=region, vintage_src=name, fmt_src=name), bool(producer)))
    return rows


def dash_blocks_lines(venue_id: str, raw: bytes) -> list[WineRow]:
    """Veritas Napoli: free text blocks closed by a price line ('... – € 130'
    or '€ 50'). 'Label' + '– Producer' (Champagne) or 'Producer – Wine 2023'
    (elsewhere, producer guessed as the part before the dash)."""
    lines = [re.sub(r"[\U0001F300-\U0001FAFF]", "", l).strip() for l in _lines(raw)]
    lines = [l for l in lines if l and l != "|"]
    rows, block, section = [], [], ""
    for ln in lines:
        m = re.search(r"€\s*(\d{1,4}(?:[.,]\d{1,2})?)\s*$", ln)
        if not m:
            if len(ln) < 30 and re.search(r"bollicin|champagne|bianch|ross[io]|rosat|orange|macerat|dolc|calice|spumant|"
                                          r"metodo classico|vini\b", ln, re.I) and "–" not in ln:
                section, block = ln, []
            else:
                block.append(ln)
            continue
        cand = block[-3:]
        block = []
        if GLASS_RX.search(section) or not _bottle_section(section):
            continue
        producer, wine, guessed = None, None, False
        for i, c in enumerate(cand):
            if c.startswith("–") and i > 0:
                producer, wine = c.strip("– ").strip(), cand[i - 1]
                break
        if not producer:
            dl = next((c for c in reversed(cand) if " – " in c and not re.search(r"\d{1,2}(?:[.,]\d)?\s*%|°", c)), None)
            if dl:
                a, b = [x.strip() for x in dl.split(" – ", 1)]
                producer, wine, guessed = a, b, True
        if not producer or not wine or _is_not_wine(wine):
            continue
        grape = re.sub(r"\s*[–-]?\s*€.*$", "", ln)
        grape = clean_space(re.sub(r"\d{1,2}(?:[.,]\d)?\s*(?:%|°)\s*(?:vol\.?)?|–", " ", grape))
        rows.append(_guess_row(_row(venue_id, section, wine, producer, " | ".join(cand + [ln]),
                                    price=parse_price(m.group(1)), grapes=grape or None, vintage_src=wine,
                                    fmt_src=wine), guessed))
    return rows


def data_cantina_cards(venue_id: str, raw: bytes) -> list[WineRow]:
    """Enoteca Cardèto: div.element cards with data-cantina (producer),
    data-tipologia, data-origine and the wine name in <h3>. No prices online."""
    rows, seen = [], set()
    for pg in _pages(raw):
        for el in _soup(pg["html"]).select("div.element[data-cantina]"):
            h = el.select_one("h3")
            if not h:
                continue
            name = clean_space(h.get_text(" "))
            producer = clean_space(el.get("data-cantina") or "") or None
            typ = el.get("data-tipologia") or ""
            if (name, producer) in seen or _is_not_wine(name, typ):
                continue
            seen.add((name, producer))
            if producer:
                name = clean_space(re.sub(r"\s*[–-]?\s*" + re.escape(producer) + r"\s*$", "", name, flags=re.I)) or name
            rows.append(_row(venue_id, _section_from_words(typ, name), name, producer,
                             f"{name} | {producer} | {typ} | {el.get('data-origine')}", region=el.get("data-origine") or None,
                             vintage_src=name, fmt_src=name))
    return rows


def card_body_shop(venue_id: str, raw: bytes) -> list[WineRow]:
    """Enoteca Sergio: Bootstrap cards - producer (hidden category line),
    'Wine 2024 Producer' + '<br>Bottiglia 0,75 lt', appellation, price."""
    rows, seen = [], set()
    for pg in _pages(raw):
        for card in _soup(pg["html"]).select("div.card"):
            body = card.select_one(".card-body")
            if not body:
                continue
            pe = body.select_one(".font-size-xs strong")
            title = body.select_one("a.text-body")
            if not title:
                continue
            st = title.select_one("strong")
            name = clean_space((st or title).get_text(" "))
            fmt = clean_space(title.get_text(" ").replace(name, ""))
            producer = clean_space(pe.get_text(" ")) if pe else None
            den_el = body.select_one(".text-muted:not(a)")
            den = clean_space(den_el.get_text(" ")) if den_el else ""
            m = re.search(r"€\s*([\d.,]+)", body.get_text(" "))
            key = (title.get("href"), name)
            if key in seen or _is_not_wine(name, den):
                continue
            seen.add(key)
            wine = name
            if producer:
                wine = clean_space(re.sub(r"\s*" + re.escape(producer) + r"\s*$", "", name, flags=re.I)) or name
            rows.append(_row(venue_id, _section_from_words(pg.get("url", ""), den), wine, producer,
                             f"{name} | {fmt} | {den} | {m.group(0) if m else ''}", price=_price_any(m.group(1)) if m else None,
                             fmt_src=fmt or name, region=None))
    return rows


def vino_shop_cards(venue_id: str, raw: bytes) -> list[WineRow]:
    """Enoteca Meucci: .vino_shop cards - name, p.cantina (producer, then
    appellation), p.prezzo with the size in font.formato."""
    rows, seen = [], set()
    for pg in _pages(raw):
        for v in _soup(pg["html"]).select(".vino_shop"):
            a = v.select_one(".vino_info p a")
            if not a:
                continue
            name = clean_space(a.get_text(" "))
            cps = [clean_space(x.get_text(" ")) for x in v.select("p.cantina")]
            pe = v.select_one("p.prezzo")
            fmt = clean_space(pe.select_one(".formato").get_text(" ")) if pe and pe.select_one(".formato") else ""
            href = a.get("href", "")
            if href in seen or _is_not_wine(name, " ".join(cps)) or re.search(r"amar[io]|liquor|distill|grapp", href):
                continue
            seen.add(href)
            producer = cps[0] if cps else None
            den = cps[1] if len(cps) > 1 else ""
            price = _price_any(re.sub(r"\(.*?\)", "", pe.get_text(" "))) if pe else None
            ml = None
            mf = re.search(r"([\d.]+)\s*l\b", fmt)
            if mf:
                ml = int(round(float(mf.group(1)) * 1000))
            rows.append(_row(venue_id, _section_from_words(href, den), name, _titlecase(producer),
                             f"{name} | {' | '.join(cps)} | {pe.get_text(' ', strip=True) if pe else ''}",
                             price=price, region=None, fmt=ml if ml and 180 <= ml <= 18000 else None))
    return rows


# ==========================================================================
# Registry
# ==========================================================================
REGION_IMPORTERS = {
    # generic / platform
    "woo_plus": woo_plus,
    "shopify_title": shopify_title,
    "woo_loop_cs": woo_loop,
    "ps16": _fixed(ps16),
    "html_table": html_table,
    "schema_menu": _fixed(schema_menu),
    "vinipad": vinipad,
    "hagakure_json": hagakure_json,
    "wines_json": wines_json,
    "leggimenu": _fixed(leggimenu),
    "wix_store_cs": _fixed(wix_store),
    "elementor_desc_producer": elementor_desc_producer,
    "elementor_title_producer": elementor_title_producer,
    "qode_pricing": qode_pricing,
    "nectar_menu": nectar_menu,
    "vm_products": _fixed(vm_products),
    "magento2_grid": _fixed(magento2_grid),
    "opencart_grid": _fixed(opencart_grid),
    "class_cells_table": class_cells_table,
    # text PDFs
    "producer_header_pdf": producer_header_pdf,
    "producer_header_euro_pdf": producer_header_euro_pdf,
    "footer_producer_pdf": footer_producer_pdf,
    "dash_line_pdf": dash_line_pdf,
    "comma_pdf": comma_pdf,
    "upper_mid_pdf": _fixed(upper_mid_pdf),
    "tail_line_pdf": _fixed(tail_line_pdf),
    # layouts seen at one venue so far
    "trimani": _fixed(trimani),
    "region_price_lines": region_price_lines,
    "data_cantina_cards": data_cantina_cards,
    "tomkat_list": tomkat_list,
    "year_price_name_lines": year_price_name_lines,
    "dish_cards": dish_cards,
    "dash_blocks_lines": dash_blocks_lines,
    "name_meta_prices": name_meta_prices,
    "bullet_pipe_list": _fixed(bullet_pipe_list),
    "netflare_menu": netflare_menu,
    "div_table_shop": div_table_shop,
    "entry_cards_shop": entry_cards_shop,
    "brand_class_tiles": brand_class_tiles,
    "gridbox_store": gridbox_store,
    "offer_cards": offer_cards,
    "card_body_shop": card_body_shop,
    "vino_shop_cards": vino_shop_cards,
}

# Sources that need more than one request (key = "fetcher" in sources_centro_sud.json).
REGION_FETCHERS = {
    "woo_loop_cs": woo_loop_fetch,
    "ps16": ps16_fetch,
    "trimani": trimani_fetch,
    "divi_links": divi_links_fetch,
    "paged": paged_fetch,
    "wix_store_cs": wix_store_fetch,
    "vinipad": vinipad_fetch,
    "hagakure": hagakure_fetch,
    "leggimenu": leggimenu_fetch,
    "pdf_list": pdf_list_fetch,
    "vm_results": vm_results_fetch,
    "magento2": magento2_fetch,
}
