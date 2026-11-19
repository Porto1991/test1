"""Importers for Piedmont (Turin included) and Verona venues (owner's list, Nov 2026).

Same contract as the other importer modules: ``fn(venue_id, raw) -> list[WineRow]``
registered in ``REGION_IMPORTERS``; sources that need several requests have a
fetcher ``fn(list_url) -> bytes`` in ``REGION_FETCHERS`` (UA from fetch.py,
robots.txt checked for every URL, >= 1.5 s between requests to the same host,
or the site's Crawl-delay when it asks for more).

Generic parsers first (usable by any venue on the same platform), then the
few venue-specific ones. Wine only: spirits, beer, food, gift boxes, events and
by-the-glass offers are skipped.
"""
from __future__ import annotations

import base64
import html as htmllib
import json
import re
import time
from collections import Counter
from urllib.parse import urljoin, urlparse

import requests

from .model import WineRow
from .roma import ZW_RX, ProducerSplitter, _fmt_fix, _guess_row, _lines, _pages_html, _sleep_for, _z
from .shops import (CHALLENGE_RX, DASH_SPLIT, PRODUCER_ATTRS, YEAR_ONLY, Blocked, _format, _get,
                    _is_not_wine, _is_region, _looks_like_wine, _norm, _pdf_text, _row, _section_from_words,
                    _shopify_products, _soup, _split_title_producer, _text)
from .textutil import clean_space, find_vintage, parse_price, strip_accents


def _alnum(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", _norm(s or ""))


def _words(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{3,}", _norm(s or ""))} - {
        "the", "and", "vini", "vino", "cantina", "cantine", "azienda", "agricola", "tenuta", "domaine", "societa",
        "agr", "figli", "fratelli", "poderi", "castello", "chateau", "maison", "champagne", "winery", "estate"}


FMT_TAIL = re.compile(r"\s*[-–|]?\s*\(?\b\d{1,2}(?:[.,]\d{1,3})?\s*(?:cl|lt?|ml|litri)\b\.?\)?\s*$", re.I)
MAGNUM_TOKEN = re.compile(r"\b(?:MG|MAGNUM)\b")


def _fmt_with_mg(title: str) -> int:
    """_format() plus the shop shorthand 'MG' (magnum)."""
    ml = _format(title)
    if ml == 750 and MAGNUM_TOKEN.search(title):
        return 1500
    return ml


def _section(*texts: str) -> str:
    """_section_from_words over the texts in order of trust; 'Dolcetto' is red, not a dessert wine."""
    for t in texts:
        t2 = re.sub(r"dolcetto", "rosso", t or "", flags=re.I)
        sec = _section_from_words(t2)
        if sec != "Vini":
            return sec
    t = _norm(" ".join(x or "" for x in texts))
    if RED_HINT.search(t):
        return "Rossi"
    if WHITE_HINT.search(t):
        return "Bianchi"
    return "Vini"


RED_HINT = re.compile(r"barolo|barbaresco|nebbiolo|barbera|amarone|brunello|chianti|valpolicella|gattinara|ghemme|"
                      r"grignolino|freisa|ruch[eè]|pelaverga|pinot nero|pinot noir|merlot|cabernet|syrah|sangiovese|"
                      r"bramaterra|lessona|boca|sizzano|\bfara\b|aglianico|primitivo|montepulciano|lagrein|bordeaux|"
                      r"bourgogne rouge|teroldego|refosco|sagrantino|taurasi|nizza|albarossa|bonarda")
WHITE_HINT = re.compile(r"arneis|timorasso|derthona|chardonnay|sauvignon|riesling|vermentino|soave|lugana|gavi\b|cortese|"
                        r"erbaluce|nascetta|favorita|gewurz|traminer|pinot (?:bianco|grigio)|friulano|ribolla|"
                        r"verdicchio|fiano|greco|falanghina|chablis|garganega|kerner|sylvaner|muller|pecorino")


# ==========================================================================
# 1. Shopify, any shop: vendor = producer unless the vendor is the shop
#    itself; the producer is then taken from a dash/bar-separated title part
#    or, failing that, guessed from the start of the title (flagged).
#    Sold-out variants are skipped. Fetcher: shops.shopify_fetch ("shopify").
# ==========================================================================
def _shop_vendors(prods: list[dict], source: str) -> set[str]:
    host = _alnum(urlparse(source).netloc.replace("www.", "").split(".")[0])
    cnt = Counter(_alnum(p.get("vendor")) for p in prods if p.get("vendor"))
    shop = set()
    for v, k in cnt.items():
        if not v:
            continue
        if k >= 0.4 * len(prods) or (len(v) >= 5 and (v in host or host in v)) \
                or re.search(r"enoteca|wineshop|vinoteca|negozio", v):
            shop.add(v)
    return shop


def _strip_producer(title: str, producer: str) -> str:
    """Remove the producer from 'Wine - Producer' / 'Producer – Wine' / 'Wine | Producer'.

    The first or last separated part goes when all its significant words belong
    to the producer ('Prunotto' for vendor 'Prunotto', 'Oddero' for 'Oddero
    Poderi e Cantine'); other words of that part ('Champagne') stay."""
    pw = _words(producer)
    parts = [p.strip() for p in re.split(r"\s+\|\s+|\s+-\s+|\s*[–—]\s*", title) if p.strip()]
    if len(parts) >= 2 and pw:
        ends = [0, len(parts) - 1]
        if FMT_TAIL.fullmatch(" " + parts[-1]) and len(parts) > 2:
            ends.append(len(parts) - 2)
        for i in ends:
            w = _words(parts[i])
            if w and w <= pw:
                rest = clean_space(re.sub(r"\b(?:" + "|".join(map(re.escape, sorted(producer.split(), key=len, reverse=True)))
                                          + r")\b", " ", parts[i], flags=re.I))
                rest = rest if re.search(r"[A-Za-zÀ-ÿ]{3,}", rest) and not set(_norm(rest).split()) <= {"e", "di", "de", "&", "(", ")"} else ""
                parts = parts[:i] + ([rest] if rest else []) + parts[i + 1:]
                return " - ".join(parts)
    w = re.sub(r"\s*\b" + re.escape(producer) + r"\b\s*", " ", title, flags=re.I)
    return clean_space(w) or title


def shopify_smart(venue_id: str, raw: bytes) -> list[WineRow]:
    d = json.loads(raw)
    prods = _shopify_products(raw)
    shop = _shop_vendors(prods, d.get("source", ""))
    titles = []
    for p in prods:
        if _alnum(p.get("vendor")) in shop and not DASH_SPLIT.search(p["title"] or ""):
            titles.append(clean_space(p["title"]))
    splitter = ProducerSplitter(titles)
    # shops that type their products ('Vino Rosso', 'Salse e sughi'...): a typed
    # product whose type is not wine is skipped even if its text mentions wine
    typed = sum(1 for p in prods if _looks_like_wine(p.get("type") or "")) >= 0.3 * max(1, len(prods))
    rows: list[WineRow] = []
    for p in prods:
        title = clean_space(p.get("title"))
        ptype = p.get("type") or ""
        tags = p.get("tags") or []
        if isinstance(tags, str):
            tags = [t.strip() for t in tags.split(",")]
        if not title or _is_not_wine(title, ptype) or _format(title) == 700:
            continue
        if not _looks_like_wine(ptype, " ".join(tags), title, p.get("body", "")[:300]):
            continue
        if typed and ptype and not _looks_like_wine(ptype, title):
            continue
        vendor = clean_space(p.get("vendor") or "")
        guessed = False
        if vendor and _alnum(vendor) not in shop:
            producer = vendor.title() if vendor.isupper() and len(vendor) > 4 else vendor
            wine = _strip_producer(title, vendor)
        else:
            wine, producer = _split_title_producer(title)
            if producer and FMT_TAIL.fullmatch(" " + producer):
                producer = None
            if not producer:
                wine, producer, guessed = splitter.split(re.sub(r"\s+\|\s+", " ", title))
        wine = FMT_TAIL.sub("", wine).strip(" -–|") or wine
        section = _section(ptype, title, " ".join(tags))
        for v in p.get("variants") or [{"title": "Default Title", "price": None, "available": True}]:
            if v.get("available") is False:
                continue
            vt = (v.get("title") or "").strip()
            extra = "" if vt.lower() in ("default title", "") else vt
            price = parse_price(v.get("price") or "") or None
            vsrc = extra if find_vintage(extra) else title
            r = _row(venue_id, section, wine + (f" ({extra})" if extra and not find_vintage(extra) else ""),
                     producer, f"{title} | {vendor} | {ptype} | {vt} | {v.get('price')}",
                     price=price, vintage_src=vsrc, fmt=_fmt_with_mg(f"{title} {extra}"))
            rows.append(_guess_row(r, guessed))
    return rows


# ==========================================================================
# 2. WooCommerce Store API, any shop (blob from woo_cat_fetch or
#    shops.woo_store_fetch). Producer, in order of trust: a producer
#    attribute / brand; a product category whose name is in the title
#    (shops that file wines under their producer); the title part on the
#    side ('Producer – Wine' or 'Wine – Producer') that repeats across the
#    shop; else shops._producer_from_text (flagged producer_guess).
#    Out-of-stock products are skipped.
# ==========================================================================
WOO_CAT_PATH = re.compile(r"/(?:categoria-prodotto|categoria|product-category|categorie|prodotti|collections?)/(?:[^/?#]+/)*?([^/?#]+)/?(?:[?#].*)?$")


def woo_cat_fetch(list_url: str) -> bytes:
    """Store API products of the categories in list_url ('url | url'; the
    category slug is the last path segment), or of the whole shop."""
    out, seen = [], set()
    s = requests.Session()
    for u in [x.strip() for x in list_url.split("|") if x.strip()]:
        p = urlparse(u)
        m = WOO_CAT_PATH.search(p.path)
        base = f"{p.scheme}://{p.netloc}/wp-json/wc/store/v1/products?per_page=100"
        if m:
            base += f"&category={m.group(1)}"
        for page in range(1, 100):
            url = f"{base}&page={page}"
            if out or page > 1:
                _sleep_for(url)
            r = _get(url, s)
            if r.status_code == 400:
                break
            r.raise_for_status()
            if "json" not in r.headers.get("content-type", ""):
                raise Blocked(f"Store API answered with {r.headers.get('content-type')}")
            prods = r.json()
            for x in prods:
                if x.get("id") in seen:
                    continue
                seen.add(x.get("id"))
                out.append({
                    "name": htmllib.unescape(x.get("name") or ""),
                    "permalink": x.get("permalink"),
                    "price": (x.get("prices") or {}).get("price"),
                    "minor": (x.get("prices") or {}).get("currency_minor_unit", 2),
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
    return json.dumps({"source": list_url, "products": out}, ensure_ascii=False).encode()


SEP_RX = re.compile(r"\s+[|–—-]\s+|\s*[–—|]\s*")
CAT_STOP = {"cantina", "cantine", "tenuta", "tenute", "azienda", "agricola", "az", "agr", "vini", "vino", "di", "del",
            "della", "dei", "la", "il", "le", "e", "&", "societa", "agricola", "poderi", "podere", "f.lli", "fratelli"}


def _cat_producer(name: str, cats: list[str]) -> str | None:
    nw = set(re.findall(r"[a-z0-9']+", _norm(name)))
    best = None
    for c in cats:
        if _looks_like_wine(c) or _is_not_wine(c) or _is_region(c) or len(c) < 3:
            continue
        if re.search(r"metodo|classic|charmat|bollicin|spumant|frizzant|derthona|produttor|offert|promo|novit|natale|regal|bio|top|storic|perdere|festa|uncategor|categorizz|sconto|"
                     r"italia|francia|estero|mondo|selezion|magnum|formati|annate|ultimi|arrivi", _norm(c)):
            continue
        cw = set(re.findall(r"[a-z0-9']+", _norm(c))) - CAT_STOP
        if cw and cw <= nw and (best is None or len(c) > len(best)):
            best = c
    return best


def _sides(names: list[str]) -> str | None:
    """'first' when the first separated part repeats across the shop more than the last."""
    first, last = Counter(), Counter()
    for n in names:
        parts = [x for x in SEP_RX.split(n) if x.strip() and not YEAR_ONLY.match(x.strip()) and not FMT_TAIL.fullmatch(" " + x)]
        if len(parts) >= 2:
            first[_norm(parts[0].strip())] += 1
            last[_norm(parts[-1].strip())] += 1
    f = sum(k for k in first.values() if k > 1)
    la = sum(k for k in last.values() if k > 1)
    if not f and not la:
        return None
    return "first" if f >= la else "last"


def _tidy(w: str) -> str:
    w = re.sub(r"\s*[|–—]\s*", " - ", w)
    w = re.sub(r"(\s+-\s+)+", " - ", w)
    return clean_space(w).strip(" -–|,")


EXTRA_SKIP_CATS = re.compile(r"esperienz|visit[ae]|\btour\b|\bbox\b|confezion|degustaz|abbonament|gift|regal", re.I)
FMT_WORDS = re.compile(r"\b(?:magnum|mg|jeroboam|doppio magnum|cassetta(?: legno)?|astucciat[oa]|in astuccio|0[.,]\d{2,3}|"
                       r"\d{1,2}(?:[.,]\d{1,3})?\s*(?:l|lt|cl|ml)\.?)(?=\s|$)", re.I)


def _tail_after_year(name: str) -> str | None:
    """'Barbaresco “Mondino” 2023 Piero Busso' -> 'Piero Busso' (words after a mid-title vintage)."""
    m = list(re.finditer(r"(?<!\d)(?:19|20)\d{2}(?!\d)", name))
    if not m:
        return None
    tail = clean_space(FMT_WORDS.sub(" ", name[m[-1].end():])).strip(" -–|,")
    if not tail or len(tail.split()) > 5 or _looks_like_wine(tail) and not re.search(r"\b(?:cantina|tenuta|castello|"
                                                                                       r"azienda|poderi|marchesi)\b", tail, re.I):
        return None
    return tail


def _clean_producer(p: str) -> str:
    p = htmllib.unescape(p or "")
    p = clean_space(re.sub(r"\s+-[^-]+-\s*$", "", p))            # 'PRODUTTORI DEL BARBARESCO -Barbaresco-'
    return p.title() if p.isupper() and len(p) > 4 else p


def woo_smart(venue_id: str, raw: bytes) -> list[WineRow]:
    from .shops import WOO_SKIP_CATS, _producer_from_text, _producer_lexicon
    prods = json.loads(raw)["products"]
    lex = _producer_lexicon([p["name"] for p in prods])
    side = _sides([p["name"] for p in prods])
    rows = []
    for p in prods:
        name = clean_space(p["name"])
        cats = p.get("categories") or []
        if p.get("in_stock") is False:
            continue
        if any(WOO_SKIP_CATS.search(c) for c in cats) and not any(
                re.search(r"\bvin|champagne|spumant|bollicin|franciacorta|trento", c, re.I) for c in cats):
            continue
        if any(EXTRA_SKIP_CATS.search(c) for c in cats) or re.search(r"\bselection\b|offerta|\bselezione\b.*\bbottiglie\b",
                                                                     name, re.I):
            continue
        attrs = p.get("attributes") or {}
        attr_txt = " ".join(str(v) for vs in attrs.values() for v in vs)
        if _is_not_wine(name) or _format(name) == 700 or re.search(r"\b70\s*cl\b|\b0[.,]70?\s*l", attr_txt, re.I):
            continue
        if not _looks_like_wine(" ".join(cats), name, p.get("short", ""), attr_txt):
            continue
        producer, guessed = None, False
        for k, v in attrs.items():
            if (PRODUCER_ATTRS.search(k) or re.search(r"fornitore", k, re.I)) and v and isinstance(v[0], str) \
                    and not v[0].isdigit():
                producer = _clean_producer(v[0])
        if not producer and p.get("brands"):
            producer = p["brands"][0]
        if not producer:
            producer = _cat_producer(name, cats)
            tail = _tail_after_year(name)
            if producer and tail and set(_norm(producer).split()) <= set(_norm(tail).split()):
                producer = tail
        wine = name
        if producer:
            wine = _strip_producer(name, producer) if SEP_RX.search(name) else \
                clean_space(re.sub(r"\s*\b" + re.escape(producer) + r"\b\s*", " ", name, flags=re.I)) or name
        elif side and SEP_RX.search(name):
            parts = [x.strip() for x in SEP_RX.split(name) if x.strip()]
            idx = [i for i, x in enumerate(parts) if not YEAR_ONLY.match(x) and not FMT_TAIL.fullmatch(" " + x)]
            if len(idx) >= 2:
                i = idx[0] if side == "first" else idx[-1]
                producer = parts[i]
                wine = " - ".join(parts[:i] + parts[i + 1:])
        if not producer:
            tail = _tail_after_year(name)
            if tail and re.search(r"(?:19|20)\d{2}\s+\S", name):
                # 'DENOMINAZIONE 2019 ETICHETTA PRODUTTORE': the producer is the
                # longest suffix shared with other products, else the short tail
                toks = tail.split()
                cand = next((" ".join(toks[-n:]) for n in range(min(4, len(toks)), 0, -1)
                             if " ".join(toks[-n:]) in lex[1]), None)
                producer = cand or (tail if len(toks) <= 3 else None)
                if producer:
                    wine = clean_space(re.sub(r"\s*\b" + re.escape(producer) + r"\b\s*$", " ", name))
                    guessed = True
        if not producer:
            wine, producer = _producer_from_text(name, p.get("short", "") + " " + p.get("desc", ""), lex)
            guessed = bool(producer)
        if producer:
            producer = _clean_producer(producer)
            if _norm(producer) == _norm(name):
                producer = None
        wine = _tidy(wine) or name
        price = None
        if p.get("price"):
            price = int(p["price"]) / (10 ** int(p.get("minor") or 2)) or None
        fmt_attr = " ".join(attrs.get("Formato", []) + attrs.get("Confezione", []))
        if re.fullmatch(r"\d(?:[.,]\d{1,3})?", fmt_attr.strip()):
            fmt_attr += " l"                                      # Formato '1,5' = litres
        r = _row(venue_id, _section(" ".join(cats), name, p.get("short", "")), wine, producer,
                 f"{name} | {producer} | {', '.join(cats)} | {p.get('price')}", price=price, vintage_src=name,
                 fmt=_fmt_with_mg(_fmt_fix(f"{name} {fmt_attr}")))
        if r.vintage is None:
            for k, v in attrs.items():
                if re.search(r"anno|annata|vintage", k, re.I) and v:
                    r.vintage = find_vintage(str(v[0]))
        rows.append(_guess_row(r, guessed))
    return rows


# ==========================================================================
# 3. WooCommerce product loop in HTML (Store API closed by robots.txt or
#    broken, or the producer only shown in the page: brand / vendor /
#    'produttori' taxonomy links). Fetcher follows the pager of each
#    'url | url'; importer reads title, producer link, price, stock.
# ==========================================================================
LOOP_ITEM = "li.product, div.product.type-product, div.fwpl-result, div.product-grid-item"
PRODUCER_HREF = re.compile(r"/(?:produttori|produttore|producer|product_producer|brand|brands|marchio|marchi|cantine|"
                           r"cantina|store|vendor|manufacturer)/", re.I)


def woo_loop_fetch(list_url: str) -> bytes:
    s = requests.Session()
    pages, n = [], 0
    for start in [x.strip() for x in list_url.split("|") if x.strip()]:
        url, seen = start, set()
        while url and url not in seen and len(seen) < 120:
            seen.add(url)
            if n:
                _sleep_for(url)
            n += 1
            r = _get(url, s)
            if r.status_code == 404:
                break
            r.raise_for_status()
            if CHALLENGE_RX.search(r.text[:20000]) and len(r.text) < 60000:
                raise Blocked(f"bot challenge page at {url}")
            soup = _soup(r.text)
            items = soup.select(LOOP_ITEM)
            if not items:
                break
            pages.append({"url": url, "html": "".join(str(i) for i in items)})
            nxt = soup.select_one("a.next.page-numbers, link[rel=next], a[rel=next]")
            url = urljoin(url, nxt["href"]) if nxt and nxt.get("href") else None
    return json.dumps({"pages": pages}, ensure_ascii=False).encode()


def woo_loop(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, seen = [], set()
    for html in _pages_html(raw):
        soup = _soup(html)
        for it in soup.select(LOOP_ITEM):
            cls = " ".join(it.get("class", []))
            if "outofstock" in cls or it.select_one(".out-of-stock, .outofstock"):
                continue
            t = it.select_one(".woocommerce-loop-product__title, .wd-entities-title, .product-title, "
                              ".wd_product_title, .fwp-nomeProdotto, h2, h3")
            if not t:
                continue
            title = _z(t.get_text(" "))
            producer = None
            for a in it.select("a[href]"):
                if PRODUCER_HREF.search(a["href"]) and _z(a.get_text()):
                    producer = _z(a.get_text())
                    break
            if not producer:
                b = it.select_one(".wd-product-brands-links, .vendor, .product-brand, .brand")
                producer = _z(b.get_text(" ")) if b else None
            denom = None
            for a in it.select("a[href]"):
                if re.search(r"/(?:product_appellation|denominazion\w*)/", a["href"], re.I):
                    denom = _z(a.get_text())
            cats = " ".join(_z(a.get_text()) for a in it.select(".wd-product-cats a, .fwpl-tax-vitigni a"))
            key = (title, producer)
            if key in seen or _is_not_wine(title, cats) or re.search(r"product_cat-[\w-]*(?:distillat|liquor|grapp|"
                                                                     r"gin|whisk|rum|birr|gastronom|olio|aceto|regal)", cls):
                continue
            seen.add(key)
            pe = it.select_one(".price ins .amount, .price .amount, .amount")
            price = parse_price(pe.get_text()) if pe else None
            wine = title
            if producer:
                if _norm(producer) in _norm(title):
                    wine = clean_space(re.sub(r"\s*\b" + re.escape(producer) + r"\b\s*", " ", title, flags=re.I)) or title
                producer = producer.title() if producer.isupper() and len(producer) > 4 else producer
            if denom and _norm(denom.split(" D")[0]) not in _norm(wine):
                wine = f"{denom} {wine}"
            elif cats and not _looks_like_wine(wine):
                wine = f"{cats} {wine.title() if wine.isupper() else wine}"      # 'Barbera' + label 'BRICCO SAN GIULIANO'
            wine = _tidy(wine)
            rows.append(_row(venue_id, _section(cls.replace("-", " "), title, cats), wine, producer,
                             f"{title} | {producer} | {denom} | {price}", price=price, vintage_src=_z(it.get_text(" ")),
                             fmt=_fmt_with_mg(title)))
    return rows


# ==========================================================================
# 4. Text PDFs laid out in columns (pdftotext -layout): one wine per line,
#    'Wine | Producer | [label] | [vintage] | [format] | [€] price', fields
#    separated by 2+ spaces. Lines with only the wine name take the
#    producer from the last producer heading ('JACQUESSON – Dizy'); upper-
#    case headings that read as a wine type / region set the section.
#    Lines without a price are kept when they end with a vintage (lists
#    without prices). Glass, spirits, beer and food sections are skipped.
#    Used by several Verona lists (Ostinati, Cafè Carducci, L'Oste Scuro,
#    Al Pompiere, Monte Baldo, Yard).
# ==========================================================================
COL_SPLIT = re.compile(r"\s{2,}")
COL_PRICE = re.compile(r"^(?:€\s*)?(\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d{1,5}(?:[.,]\d{1,2})?)\s*(?:[.,]\s?-|,-|€|euro)?$", re.I)
COL_YEAR = re.compile(r"^(?:(?:19|20)\d{2}(?:\s*/\s*\d{2,4})*\**|[’'‘]\d{2}|s\.?\s?a\.?|n\.?\s?v\.?|m\.?\s?a\.?)$", re.I)
COL_FMT = re.compile(r"^(?:\d{1,2}(?:[.,]\d{1,3})?\s*(?:l|lt|cl|ml)\.?|magnum|jeroboam|mathusalem|mezza|0[.,]375)$", re.I)
COL_SKIP_SECTION = re.compile(r"calice|bicchiere|glass|mescita|distillat|grapp|whisk|\brum\b|\bgin\b|cognac|armagnac|"
                              r"liquor|amar[oi]\b|birr|beer|cocktail|analcol|soft drink|caff[eè]|acqua|menu\b|dessert menu|"
                              r"\bsak[eè]\b|vermouth", re.I)
DETAIL_LINE = re.compile(r"\d\s*%|\bg/l\b|gr/l|zuccheri|sboccatur|uve\b|vitign|affinament|mesi\b|^\(", re.I)
PAGE_NO = re.compile(r"^(?:pag(?:ina|\.)?\s*)?\d{1,3}$", re.I)


def _price_tail(fields: list[str]) -> tuple[list[str], float | None]:
    if fields and fields[-1] == "€":
        fields = fields[:-1]
    if not fields:
        return fields, None
    last = fields[-1].replace("€ ", "€").strip()
    m = COL_PRICE.match(last)
    if m and re.fullmatch(r"(?:19[5-9]\d|20[0-3]\d)\**", last):
        m = None                                   # a bare vintage, not a price
    if m and (len(fields) > 1 or "€" in fields[-1]):
        val = parse_price(m.group(1))
        rest = fields[:-1]
        if rest and rest[-1] == "€":
            rest = rest[:-1]
        if rest and re.fullmatch(r"(.*?)\s*€", rest[-1]):
            rest[-1] = rest[-1].rstrip(" €")
        return rest, val
    return fields, None


def _is_heading(s: str) -> bool:
    letters = [c for c in s if c.isalpha()]
    return bool(letters) and sum(c.isupper() for c in letters) >= 0.75 * len(letters) and len(s) <= 70


def _producer_heading(s: str) -> str | None:
    """'JACQUESSON – Dizy' / 'POL ROGER' / 'ROGER-CONSTANT LEMAIRE' -> producer; None for a section heading."""
    core = re.split(r"\s+[–—-]\s+", s.strip())[0].strip(" ♦•*")
    if not core or _looks_like_wine(core) or _is_region(core) or COL_SKIP_SECTION.search(core) \
            or re.search(r"\b(?:vini|vino|wine|wines|bollicine|rossi|bianchi|rosati|dolci|carta|lista|selezione|"
                         r"italia|francia|estero|magnum|formati|nostra|importazione|annate|maison|maisons|"
                         r"grandi|piccoli|vignaioli|cru|metodo)\b", core, re.I) or len(core.split()) > 5:
        return None
    return core.title() if core.isupper() else core


ITEM_CODE = re.compile(r"^[A-Z]{1,3}-?\d{3,6}$")
CODE_SKIP = re.compile(r"^(?:DI|LI|FR|SL|GR|BE|AC|OL)-")          # distillati, liquori, birre... (Enoteca Di Somma)
BROKEN_YEAR = re.compile(r"(?<!\d)(19|20)\s?(\d)\s?(\d)(?!\d)(?=\s|$)")


def columns_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    text = _pdf_text(raw)
    firsts = [COL_SPLIT.split(l.strip())[0] for l in text.splitlines() if l.strip()]
    splitter = ProducerSplitter(firsts)
    # a first column repeated on many lines in upper case ('BAROLO   Barolo Fossati ...') is a category
    cat_col = {f for f, k in Counter(firsts).items() if k >= 5 and _is_heading(f) and len(f) <= 30}
    rows, section, skip, head_prod = [], "", False, None
    for line in text.splitlines():
        line = ZW_RX.sub("", line).replace("\xa0", " ").rstrip()
        s = line.strip()
        if not s or PAGE_NO.match(s):
            continue
        fields = [f.strip(" *") for f in COL_SPLIT.split(s) if f.strip(" *")]
        code = None
        if fields and ITEM_CODE.match(fields[0]):
            code = fields.pop(0)
            if CODE_SKIP.match(code):
                continue
        fields, price = _price_tail(fields)
        if len(fields) >= 3 and fields[0] in cat_col:
            section = fields.pop(0).title()
        year, year_pos = None, None
        fmt_txt = ""
        rest = []
        for f in fields:
            f = BROKEN_YEAR.sub(lambda m: m.group(1) + m.group(2) + m.group(3), f)
            if COL_YEAR.match(f):
                year, year_pos = f, len(rest)
            elif COL_FMT.match(f):
                fmt_txt += " " + f
            else:
                m = re.match(r"^(.*?)\s+((?:19|20)\d{2}|[’'‘]\d{2}|S\.?A\.?)$", f)
                m2 = re.match(r"^((?:19|20)\d{2}|s\.\s?a\.?|n\.\s?v\.?)\s+(\S.*)$", f, re.I)
                if m and len(fields) > 1 and price is not None:
                    rest.append(m.group(1))
                    year, year_pos = m.group(2), len(rest)
                elif m2 and rest:
                    year, year_pos = m2.group(1), len(rest)
                    rest.append(m2.group(2))
                else:
                    rest.append(f)
        is_record = rest and (price is not None or ((year or code) and len(rest) >= 2))
        if not is_record:
            if len(fields) == 1 and _is_heading(re.split(r"\s+[–—-]\s+", s)[0]) and not DETAIL_LINE.search(s):
                hp = _producer_heading(s)
                if hp:
                    head_prod = hp
                else:
                    section, skip, head_prod = s.strip(" ♦•*").title(), bool(COL_SKIP_SECTION.search(s)), None
            continue
        if skip or DETAIL_LINE.search(rest[0]) and len(rest) == 1:
            continue
        wine, producer, guessed = rest[0], None, False
        if len(rest) >= 2 and year_pos == 1 and splitter is not None and not re.search(r"\d", rest[1]) \
                and len(rest[1].split()) <= 2 and re.match(r"^[A-ZÀ-Ý]", rest[1]) and not rest[1].isupper() \
                and head_prod is None \
                and re.search(r"champagne", section, re.I):
            # 'Marguet Shaman | 2021 | Ambonnay | Nature': producer opens the first column
            wine, producer, guessed = splitter.split(" ".join([rest[0]] + rest[2:]))
        elif len(rest) >= 2:
            producer = rest[1]
            if len(rest) > 2 and not (year_pos is not None and year_pos <= 1):
                wine = " ".join([wine] + rest[2:])          # extra label column ('Wine | Producer | Label | 2021')
            # 'Wine | 2018 | PRODUCER | Zone': the column after the producer is a zone, dropped
        elif head_prod:
            producer = head_prod
        if re.search(r"su richiesta|esaurit", " ".join(rest), re.I) or _is_not_wine(wine):
            continue
        if producer and (COL_PRICE.match(producer) or len(producer) > 45):
            continue
        for c in cat_col:
            if wine.startswith(c) and len(wine) > len(c) + 3:
                wine = wine[len(c):].strip()
        if cat_col:
            # a category glued to the wine ('ROSSI IT. UMBRIA Montefalco', 'BIANCHI FR. LOIRAAnjou Litus')
            gm = re.match(r"^([A-ZÀ-Ý][A-ZÀ-Ý.' ]{3,}?)(?=[A-ZÀ-Ý][a-zà-ÿ])", wine)
            if gm and (" " in gm.group(1).strip() or gm.group(1).strip() in cat_col):
                wine = wine[gm.end():].strip()
        name = clean_space(f"{wine} {year}" if year and not find_vintage(wine) else wine)
        rows.append(_guess_row(_row(venue_id, section or _section(wine), name, producer, s, price=price,
                                    vintage_src=year or wine, fmt=_fmt_with_mg(_fmt_fix(f"{wine} {fmt_txt}"))), guessed))
    return rows


# ==========================================================================
# 5. Text PDFs with the producer in a left column (upper-case surname,
#    optional first name / estate word) and its wines on the right, one per
#    line; continuation lines carry only the wine (Enoteca Lombardi
#    'Ultimi arrivi'). Vintage as ‘22. No prices in that list.
# ==========================================================================
LEFT_PROD = re.compile(r"^(?P<prod>[A-ZÀ-Ý][A-ZÀ-Ý'’.\- ]{2,}(?:\s+[A-Z][a-zà-ÿ]+)*)(?:\s+EL)?\s{2,}(?P<wine>\S.*)$")


def producer_left_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    text = _pdf_text(raw)
    rows, prod, section, skip = [], None, "", False
    for line in text.splitlines():
        line = line.replace("\xa0", " ").rstrip()
        s = line.strip()
        if not s or PAGE_NO.match(s) or re.match(r"^(?:gennaio|febbraio|marzo|aprile|maggio|giugno|luglio|agosto|"
                                                   r"settembre|ottobre|novembre|dicembre)\s+\d{4}$", s, re.I):
            continue
        if re.search(r"importazione diretta", s, re.I):
            continue
        m = LEFT_PROD.match(s)
        indent = len(line) - len(line.lstrip())
        if m and len(line) - len(line.lstrip()) < 4:
            p = re.sub(r"\s+EL$", "", m.group("prod").strip())
            prod = p.title() if p.isupper() else " ".join(w.title() if w.isupper() else w for w in p.split())
            wine = m.group("wine")
        elif indent >= 15 and prod and not re.search(r"\b(?:vini|spumanti|distillati|specialit|salato|dolce)\b", s, re.I) \
                and (find_vintage(s) or _looks_like_wine(s)) and len(s.split()) >= 2:
            wine = s
        else:
            # centred headings: wine type (section) or region / area (ignored)
            if re.search(r"\b(?:vini|spumanti|distillati|specialit|champagne|magnum|grappa|liquori|birr)", s, re.I):
                section, skip = s, bool(re.search(r"distillat|specialit|grapp|liquor|birr|salato|dolce$", s, re.I))
            if indent >= 15:
                prod = prod if re.search(r"\b(?:champagne|montagne|c[oô]te|vall[ée]e)\b", s, re.I) else None
            continue
        if skip or _is_not_wine(wine):
            continue
        rows.append(_row(venue_id, _section(section, wine), wine, prod, s,
                         fmt=1500 if re.search(r"magnum", section, re.I) else None))
    return rows


# ==========================================================================
# 6. Text PDFs whose columns are named by a header line repeated on each
#    page ('Vitigno Nome Anno Produttore Denominazione Euro' / 'PRODUTTORE
#    Nome Cuveé Dosaggio Vitigni Annata Zona Euro'). Each field is put in
#    the column whose header is nearest; an entry runs over several lines
#    (name above, then grape / vintage / producer / price on the line that
#    ends with '€ N'). When the producer is not a column it is the upper-
#    case heading above the entries. Scannabue (two lists: Italy, France).
# ==========================================================================
HDR_WORDS = re.compile(r"\b(produttore|nome(?: cuve[eé]+)?|anno|annata|euro|denominazione|vitign[oi]|zona|dosaggio)\b", re.I)
FIELD_RX = re.compile(r"\S(?:.*?\S)?(?=\s{2,}|$)")
END_PRICE = re.compile(r"(?:€\s*|\s{2,})(?!(?:19|20)\d{2}\s*$)(\d{1,4}(?:[.,]\d{1,2})?)\s*$")


def _col_key(name: str) -> str:
    n = _norm(name)
    if n.startswith("nome") or n.startswith("vitign"):
        return "grape" if n.startswith("vitign") else "name"
    return {"annata": "anno", "zona": "denominazione"}.get(n, n)


def header_columns_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    text = _pdf_text(raw)
    cols: list[tuple[str, float]] = []
    rows, buf, head_prod, section, glass = [], [], None, "", False
    for line in text.splitlines():
        line = line.replace("\xa0", " ").rstrip()
        if not line.strip():
            continue
        hw = list(HDR_WORDS.finditer(line))
        if len(hw) >= 4 and re.search(r"euro", line, re.I):
            cols = [(_col_key(m.group(1)), (m.start() + m.end()) / 2) for m in hw]
            buf = []
            continue
        if not cols or re.match(r"^\s*(?:Pg\.|Pag\.)\s*\d+\s*$", line):
            continue
        s = line.strip()
        if re.search(r"al bicchiere|calice", s, re.I):
            glass = True
        pm = END_PRICE.search(line)
        body = line[:pm.start()] if pm else line
        fields = [(m.group(0), (m.start() + m.end()) / 2, m.start()) for m in FIELD_RX.finditer(body)]
        first_x = min(c for _, c in cols)
        if not pm:
            if len(fields) == 1 and _is_heading(s) and not re.search(r"\d|%", s):
                if re.search(r"\b(?:spumant|bianch|ross|rosat|dolc|champagne|vini|orange|macerat|calice|magnum|"
                             r"bollicin|passit|frizzant|selezione)\w*\b", s, re.I) and len(s.split()) <= 4:
                    section, glass, buf, head_prod = s.title(), bool(re.search(r"calice|bicchier", s, re.I)), [], None
                    continue
                if "produttore" in [c for c, _ in cols] and fields[0][2] <= first_x + 5:
                    # producer heading of the French list ('BROCHET JULIEN'); estate notes 'R.M. - ...' are skipped
                    head_prod = s.title() if "R ARE" not in s else head_prod
                    buf = []
                    continue
            if re.match(r"^\s*(?:R\.M\.|N\.M\.|R\.C\.|S\.R\.|C\.M\.)", s):
                continue
            buf.append(fields)
            continue
        price = parse_price(pm.group(1))
        cells: dict[str, list[str]] = {}
        above: list[str] = []                     # name lines above the priced line (Italian list)
        for i, fl in enumerate(buf + [fields]):
            for txt, cx, sx in fl:
                txt = clean_space(txt.replace("°", " "))
                if not txt or re.fullmatch(r"R ARE SELECTION", txt):
                    continue
                txt = re.sub(r"^R ARE SELECTION\s+", "", txt)
                if cx < first_x - 12 and len(cols) > 3:
                    continue                                   # region / marks in the left margin
                key = min(cols, key=lambda c: abs(c[1] - cx))[0]
                if key in ("name", "grape") and i < len(buf) and "grape" in dict(cols) and "produttore" in dict(cols) \
                        and abs(dict(cols)["grape"] - dict(cols)["name"]) < 12:
                    above.append(txt)
                    continue
                cells.setdefault(key, []).append(txt)
        if above:
            cells["grape"] = cells.get("name", []) + cells.get("grape", [])
            cells["name"] = above[:1] + [a for a in above[1:2] if not re.search(r"\d|%|,", a) and len(a) < 25]
        buf = []
        if glass:
            continue
        name = clean_space(" ".join(cells.get("name", [])[:3]))
        grape = clean_space(" ".join(cells.get("grape", [])))
        if not name and grape:
            name, grape = grape, ""
        producer = clean_space(" ".join(cells.get("produttore", []))) or head_prod
        year = " ".join(cells.get("anno", []))
        denom = clean_space(" ".join(cells.get("denominazione", [])))
        dosage = clean_space(" ".join(cells.get("dosaggio", [])))
        if not name or _is_not_wine(name):
            continue
        wine = name
        if denom and not re.fullmatch(r"(?i)vdt|vspqr|vsq|igt|doc|aoc|vin de france|champagne aoc", denom) \
                and _norm(denom.split()[0]) not in _norm(name):
            wine = f"{denom} {name}"
        if dosage:
            wine = f"{wine} {dosage}"
        if "champagne" in _norm(section + " " + denom) and "champagne" not in _norm(wine):
            wine = f"Champagne {wine}"
        sec = _section(name, denom, dosage)
        rows.append(_row(venue_id, sec if sec != "Vini" else (section or _section(grape)), wine, producer, f"{s} || {cells}",
                         price=price, vintage_src=year or wine, grapes=grape or None, fmt=_fmt_with_mg(_fmt_fix(name))))
    return rows


# ==========================================================================
# 7. PrestaShop without a brand on the miniature: the producer is the
#    dash-separated title part that repeats across the shop ('Albino Rocca -
#    Barbaresco DOCG Montersino 2020 0,75 lt.'). Fetcher: shops.prestashop_fetch.
# ==========================================================================
def prestashop_smart(venue_id: str, raw: bytes) -> list[WineRow]:
    from .shops import prestashop
    rows = prestashop(venue_id, raw)
    prices = {}
    for a in _soup(raw).select("article.js-product-miniature, article.product-miniature"):
        t, pe = a.select_one(".product-title"), a.select_one(".price, .product-price")
        if pe is None:
            pe = next((x for x in a.find_all("span") if re.fullmatch(r"\s*\d{1,4}[.,]\d{2}\s*€?\s*", x.get_text())), None)
        if t and pe:
            prices[clean_space(t.get_text())] = parse_price(pe.get("content") or pe.get_text())
    side = _sides([r.wine for r in rows if not r.producer])
    commas = sum(r.wine.count(", ") >= 2 for r in rows) > 0.5 * max(1, len(rows))
    for r in rows:
        if commas and not r.producer:
            # 'PRODUTTORI DEL BARBARESCO, BARBARESCO DOCG, 2021, 14% Vol., 75 cl'
            parts = [x.strip() for x in re.split(r",\s+", r.wine) if x.strip()]
            keep = [x for x in parts[1:] if not re.search(r"%|\bvol\b|^\d+(?:[.,]\d+)?\s*(?:cl|lt?|ml)$", x, re.I)]
            r.producer = parts[0].title() if parts[0].isupper() else parts[0]
            r.wine = " ".join(x.title() if x.isupper() else x for x in keep) or r.wine
            r.flags = [f for f in r.flags if f != "producer_missing"]
        if r.price_bottle is None:
            r.price_bottle = prices.get(r.raw.split(" | ")[0])
            if r.price_bottle:
                r.flags = [f for f in r.flags if f != "price_missing"]
        r.wine = FMT_TAIL.sub("", r.wine).strip(" -–") or r.wine
        if r.producer or not side:
            continue
        parts = [x.strip() for x in SEP_RX.split(r.wine) if x.strip()]
        if len(parts) >= 2:
            i = 0 if side == "first" else len(parts) - 1
            r.producer = parts[i]
            r.wine = " - ".join(parts[:i] + parts[i + 1:])
            r.flags = [f for f in r.flags if f != "producer_missing"]
    return rows


# ==========================================================================
# 8. Fetchers shared by the venue parsers below
# ==========================================================================
def _get_retry(url: str, s: requests.Session) -> requests.Response:
    """GET; a host answering with a short 'One moment, please' page (timed JS
    check, no captcha) is asked once more after 20 s, as shops._get_page does."""
    r = _get(url, s)
    if r.status_code == 200 and r.content[:4] != b"%PDF" and len(r.content) < 60000 \
            and CHALLENGE_RX.search(r.text[:20000]):
        time.sleep(20)
        r = _get(url, s)
        if CHALLENGE_RX.search(r.text[:20000]) and len(r.content) < 60000:
            raise Blocked(f"bot challenge page at {url}")
    r.raise_for_status()
    return r


def retry_fetch(list_url: str) -> bytes:
    """One page or file, through _get_retry (SiteGround 'One moment' hosts)."""
    return _get_retry(list_url.strip(), requests.Session()).content


def pages_crawl_fetch(list_url: str) -> bytes:
    """Every URL of 'url | url' (Crawl-delay honoured) as one JSON blob."""
    s, pages = requests.Session(), []
    for i, u in enumerate(x.strip() for x in list_url.split("|") if x.strip()):
        if i:
            _sleep_for(u)
        pages.append({"url": u, "html": _get_retry(u, s).content.decode("utf-8", errors="replace")})
    return json.dumps({"pages": pages}, ensure_ascii=False).encode()


def _all_lines(raw: bytes) -> list[str]:
    out = []
    for html in _pages_html(raw):
        out += _lines(html)
    return out


# ==========================================================================
# 9. Catalogue exports
# ==========================================================================
def catalog_csv(venue_id: str, raw: bytes) -> list[WineRow]:
    """Enoteca Parlapà carta_vini.csv: code, category, denomination, producer,
    wine, vintage, region, grapes, 'NN.00 EUR', ... (no header)."""
    import csv
    import io
    rows = []
    for rec in csv.reader(io.StringIO(raw.decode("utf-8", errors="replace"), newline="")):
        if len(rec) < 9:
            continue
        code, cat, denom, prod, name, vint, region, grapes, price = rec[:9]
        if re.search(r"distillat|liquor|birr|grapp", cat, re.I) or _is_not_wine(name) or _format(name) == 700:
            continue
        wine = name if _norm(denom.split()[0] if denom else "") in _norm(name) else f"{denom} {name}".strip()
        rows.append(_row(venue_id, _section(cat, wine), wine, prod, " | ".join(rec[:9]), price=parse_price(price),
                         vintage_src=vint, region=region or None, grapes=None if grapes == "N.D." else grapes,
                         fmt=_fmt_with_mg(_fmt_fix(name))))
    return rows


def catalog_json(venue_id: str, raw: bytes) -> list[WineRow]:
    """Shop catalogue JSON {'products': [{name, producer, cat, price, avail}]}
    (Antiche Cantine d'Alba data/catalog.json). Wine = products filed under a
    winery ('Cant. ...'); bulk wine, bag-in-box, beer, spirits, food skipped."""
    d = json.loads(raw)
    rows = []
    for p in d.get("products", []):
        cat, name = p.get("cat") or "", clean_space(p.get("name") or "")
        if not re.match(r"cant(?:\.|ina\b|ine\b)", cat, re.I) or p.get("avail") is False:
            continue
        if re.search(r"baladin|bonollo|spiriti|birr", cat, re.I) or _is_not_wine(name, p.get("type") or "") \
                or _format(name) == 700 or re.search(r"\b(?:33|50)\s*cl\b", name, re.I):
            continue
        producer = clean_space(p.get("producer") or re.sub(r"^cant(?:\.|ina|ine)\s*", "", cat, flags=re.I))
        wine = clean_space(re.sub(r"\s*\b" + re.escape(producer) + r"\b\s*", " ", name, flags=re.I)) or name if producer else name
        sec = "Bollicine" if p.get("spark") and re.search(r"spumant|champagne", p.get("spark"), re.I) else \
            {"R": "Rossi", "B": "Bianchi", "RS": "Rosati", "D": "Dolci"}.get(p.get("type") or "", "")
        rows.append(_row(venue_id, sec or _section(name, p.get("note") or ""), wine, producer,
                         f'{p.get("cod")} | {name} | {producer} | {cat} | {p.get("price")}',
                         price=parse_price(str(p.get("price") or "")) or None, fmt=_fmt_with_mg(_fmt_fix(name))))
    return rows


def wine_data_json(venue_id: str, raw: bytes) -> list[WineRow]:
    """Wine list embedded as <script id="wine-data" type="application/json">
    [{producer, name, category, region, grape, price_tavolo, price_asporto,
    sold_out, magnum}] (Vinòmio). The take-away price is used."""
    html = raw.decode("utf-8", errors="replace")
    m = re.search(r'<script[^>]+id="wine-data"[^>]*>(.*?)</script>', html, re.S)
    rows = []
    for w in json.loads(m.group(1)) if m else []:
        if w.get("sold_out") or _is_not_wine(w.get("name") or "", w.get("category") or ""):
            continue
        if re.search(r"calice|distillat|liquor|birr", w.get("category") or "", re.I):
            continue
        prod = clean_space(w.get("producer") or "")
        prod = prod.title() if prod.isupper() and len(prod) > 4 else prod
        rows.append(_row(venue_id, _section(w.get("famiglia") or "", w.get("category") or "", w.get("name") or ""),
                         w.get("name") or "", prod, json.dumps(w, ensure_ascii=False)[:300],
                         price=w.get("price_asporto") or w.get("price_tavolo"), region=(w.get("region") or "").title() or None,
                         grapes=w.get("grape") or None, fmt=1500 if w.get("magnum") else _fmt_with_mg(w.get("name") or "")))
    return rows


# ==========================================================================
# 10. Small HTML lists, one layout each (text lines of the page)
# ==========================================================================
PRICE_ONLY = re.compile(r"^(?:€\s*)?(\d{1,4}(?:[.,]\d{1,2})?)\s*(?:€|euro)?$", re.I)
COLOUR_HEAD = re.compile(r"^(?:vini\s+)?(?:rossi|bianchi|rosati?|ros[eéè]|bollicine|spumanti|champagne|orange|macerati|"
                         r"dolci|passiti|frizzanti|al calice|calici)\b", re.I)


def dash_card_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """Cards 'Wine – Producer' / 'grapes - 2020 - 13% vol' / tasting / '24,00' (Tut Vin)."""
    lines = _all_lines(raw)
    rows, section, block = [], "", []
    for ln in lines:
        if PRICE_ONLY.match(ln) and "," in ln:
            title = next((b for b in block if re.search(r"\s[-–]\s", b) and not re.search(r"%\s*vol|\d+\s*%", b)), None)
            detail = next((b for b in block if re.search(r"\d\s*%\s*vol", b)), "")
            for b in block:
                if COLOUR_HEAD.match(b) and len(b) < 25:
                    section = b
            block = []
            if not title or re.search(r"calic", section, re.I):
                continue
            wine, producer = [x.strip() for x in re.split(r"\s[-–]\s(?=[^-–]*$)", title, maxsplit=1)]
            if _is_not_wine(wine):
                continue
            m = re.search(r"\b((?:19|20)\d{2})\b", detail)
            grapes = detail.split(" - ")[0] if " - " in detail else None
            rows.append(_row(venue_id, _section(section, wine, grapes or ""), wine, producer, f"{title} | {detail} | {ln}",
                             price=parse_price(ln), vintage_src=m.group(1) if m else wine, grapes=grapes,
                             fmt=_fmt_with_mg(_fmt_fix(wine))))
        else:
            block.append(ln)
    return rows


def slash_card_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """Cards 'TITLE' / 'category > PRODUCER/2024' / '€ 24.00' (Il Giusto Grado)."""
    lines = _all_lines(raw)
    rows, seen = [], set()
    for i in range(1, len(lines) - 1):
        m = re.match(r"^(?P<cat>[\wàèéìòù' ]+?)\s*>\s*(?P<prod>[^/]*?)\s*/\s*(?P<year>(?:19|20)\d{2})?\s*$", lines[i])
        pm = re.match(r"^€\s*(\d+(?:[.,]\d{1,2})?)", lines[i + 1])
        if not m or not pm:
            continue
        title, cat = lines[i - 1], m.group("cat")
        prod = clean_space(m.group("prod")) or None
        if re.search(r"aperitivo|box", cat, re.I) or _is_not_wine(title) or (title, prod) in seen:
            continue
        seen.add((title, prod))
        wine = title
        if prod:
            core = re.sub(r"^(?:az\.?\s*agricola|azienda agricola|f\.lli|g\.d)\s+", "", prod, flags=re.I)
            words = [w for w in re.findall(r"[\w’']+", core) if len(w) > 2]
            for w in words:
                wine = re.sub(r"\b" + re.escape(w) + r"\b", " ", wine, flags=re.I)
            wine = clean_space(wine) or title
            prod = prod.title() if prod.isupper() else prod
        wine = wine.title() if wine.isupper() else wine
        rows.append(_row(venue_id, _section(cat, title), wine, prod, f"{title} | {lines[i]} | {lines[i + 1]}",
                         price=parse_price(pm.group(1)), vintage_src=m.group("year") or title, fmt=_fmt_with_mg(title)))
    return rows


def gattinara_cards(venue_id: str, raw: bytes) -> list[WineRow]:
    """Cards '🍷' / [image note] / denomination / producer / wine / [vintage] / '65.00 €' / button."""
    lines = _all_lines(raw)
    rows, card = [], None
    for ln in lines:
        if ln == "🍷":
            card = []
            continue
        if card is None:
            continue
        if re.match(r"^metti nella cassetta", ln, re.I):
            c = [x for x in card if not re.match(r"^immagine non disponibile", x, re.I)]
            card = None
            pi = next((i for i, x in enumerate(c) if re.match(r"^\d+(?:[.,]\d{2})?\s*€$", x)), None)
            if pi is None or pi < 3:
                continue
            year = c[pi - 1] if re.fullmatch(r"(?:19|20)\d{2}", c[pi - 1]) else None
            j = pi - 1 if year else pi
            denom, prod, name = c[j - 3] if j >= 3 else "", c[j - 2], c[j - 1]
            wine = name if _norm(denom.split()[0]) in _norm(name) or re.search(r"senza|comuni|spumanti|passiti", denom, re.I) \
                else f"{denom} {name}"
            if _is_not_wine(wine):
                continue
            rows.append(_row(venue_id, _section(denom, name), wine, prod, " | ".join(c), price=parse_price(c[pi]),
                             vintage_src=year or name))
        else:
            card.append(ln)
    return rows


def plusminus_cards_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """Cards 'Wine' / 'Producer' / '-' / '+' / '€ 19' (Cantina Comunale di Novello)."""
    lines = _all_lines(raw)
    rows, seen = [], set()
    for i, ln in enumerate(lines):
        m = re.match(r"^€\s*(\d+(?:[.,]\d{1,2})?|ND)\b", ln)
        if not m or i < 4 or lines[i - 1] != "+" or lines[i - 2] != "-":
            continue
        before = [x for x in lines[max(0, i - 6):i - 2] if not re.fullmatch(r"\d+(?:[.,]\d+)?\s*(?:cl|l|lt|ml)", x, re.I)]
        if len(before) < 2:
            continue
        wine, prod = before[-2], before[-1]
        if re.fullmatch(r"(?:19|20)\d{2}", wine) or re.fullmatch(r"(?i)rosso|bianco|rosato|spumante", prod):
            continue                                       # detail panel: vintage / colour, not a card
        if _is_not_wine(wine) or (wine, prod, m.group(1)) in seen:
            continue
        seen.add((wine, prod, m.group(1)))
        rows.append(_row(venue_id, _section(wine), wine, prod, f"{wine} | {prod} | {ln}",
                         price=parse_price(m.group(1)) if m.group(1) != "ND" else None, fmt=_fmt_with_mg(wine)))
    return rows


def grape_heading_list_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """Lines 'Producer | Label – 21€' (or 'Producer – 21€') under an upper-case
    grape / wine heading ('BARBERA'); '[ESAURITO]' lines are dropped
    (Enoteca Regionale del Monferrato)."""
    lines = _all_lines(raw)
    rows, head = [], ""
    for i, ln in enumerate(lines):
        m = re.match(r"^(?P<body>.+?)\s*[–-]?\s*(?P<price>\d{1,4}(?:[.,]\d{1,2})?)\s*€\s*\[?\s*(?P<tail>.*)$", ln)
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        if not m:
            if ln.isupper() and 3 <= len(ln) <= 40 and not re.search(r"\d|esaurit|\[|\]", ln, re.I):
                head = ln.title()
            continue
        if re.search(r"esaurit", m.group("tail") + " " + nxt, re.I):
            continue
        body = m.group("body").strip(" –-")
        prod, _, label = [x.strip() for x in body.partition("|")]
        generic = re.search(r"\b(?:vini|spumanti|bollicine|altri|dopo|pasto|rosati|dolci|passiti)\b", head, re.I)
        wine = clean_space(f"{head} {label}") if head and not generic else label or head or body
        if _is_not_wine(wine) or not prod:
            continue
        rows.append(_row(venue_id, _section(head, label), wine, prod, ln, price=parse_price(m.group("price")),
                         fmt=_fmt_with_mg(_fmt_fix(label))))
    return rows


DETAIL_ABV = re.compile(r"^\d{1,2}(?:[.,]\d{1,2})?\s*%\s*,\s*(?:(?P<year>(?:19|20)\d{2})\s*,\s*)?(?P<prod>[^,].*?)\.?\s*$")


def abv_detail_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """Entries 'Wine (1-2 lines)' / '12.5%, 2019, Producer.' / '35' (Griglia22).
    A short line right after a price is a section heading."""
    lines = _all_lines(raw)
    rows, block, section = [], [], ""
    for i, ln in enumerate(lines):
        m = DETAIL_ABV.match(ln)
        if m and i + 1 < len(lines) and PRICE_ONLY.match(lines[i + 1]):
            name_lines = block[-3:]
            while len(name_lines) > 1 and len(name_lines[0].split()) <= 3 and not re.search(r"[“\"\d]|doc", name_lines[0], re.I):
                section = name_lines.pop(0)
            block = []
            wine = clean_space(" ".join(name_lines))
            if not wine or _is_not_wine(wine) or re.search(r"calic|birr|cocktail", section, re.I):
                continue
            rows.append(_row(venue_id, _section(section, wine), wine, m.group("prod").strip(),
                             f"{wine} | {ln} | {lines[i + 1]}", price=parse_price(lines[i + 1]),
                             vintage_src=m.group("year") or wine, fmt=_fmt_with_mg(_fmt_fix(wine))))
        elif PRICE_ONLY.match(ln):
            block = []
        else:
            block.append(ln)
    return rows


def ratafia_cards_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """Entries 'Wine' / '– Producer' / region / grapes / '’21 – 13,5%' / '34/29'
    (table / take-away price; the take-away price is kept). Osteria Ratafià."""
    lines = _all_lines(raw)
    rows = []
    for i, ln in enumerate(lines):
        if not ln.startswith("– ") or i < 1:
            continue
        prod, wine = ln[2:].strip(), lines[i - 1]
        year, price = None, None
        for x in lines[i + 1:i + 6]:
            ym = re.match(r"^[’'‘](\d{2})\s*[–-]", x)
            if ym:
                year = f"’{ym.group(1)}"
            pm = re.match(r"^(\d{1,4})\s*/\s*(\d{1,4})$", x)
            if pm:
                price = float(pm.group(2))
                break
        if not prod or _is_not_wine(wine) or wine.startswith("– "):
            continue
        rows.append(_row(venue_id, _section(wine, " ".join(lines[i + 1:i + 4])), wine, prod,
                         " | ".join(lines[i - 1:i + 6]), price=price, vintage_src=year or wine))
    return rows


def name_producer_zone_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """Entries 'Wine 2024' / 'Producer, Zone' / '14' '/' '24' (take-away /
    table price; take-away kept) / grapes (Maddalene)."""
    lines = _all_lines(raw)
    rows, seen = [], set()
    for i in range(2, len(lines) - 2):
        if lines[i] != "/" or not re.fullmatch(r"\d{1,4}", lines[i - 1]) or not re.fullmatch(r"\d{1,4}", lines[i + 1]):
            continue
        pl, nl = lines[i - 2], lines[i - 3] if i >= 3 else ""
        if "," not in pl or re.fullmatch(r"\d{1,4}", nl) or nl == "/":
            continue
        prod = pl.split(",")[0].strip()
        if (nl, prod) in seen or _is_not_wine(nl):
            continue
        seen.add((nl, prod))
        rows.append(_row(venue_id, _section(nl, lines[i + 2]), nl, prod, f"{nl} | {pl} | {lines[i - 1]}/{lines[i + 1]}",
                         price=float(lines[i - 1]), grapes=lines[i + 2] if not re.fullmatch(r"\d+", lines[i + 2]) else None))
    return rows


def span_pair_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """Headings <h3><span>Wine</span><span>Producer</span></h3> followed by a
    heading with the price ('140€') (Filia)."""
    soup = _soup(raw)
    rows = []
    for h in soup.select("h1, h2, h3, h4"):
        sp = [_z(x.get_text(" ")) for x in h.find_all("span", recursive=True)]
        sp = [x for x in sp if x]
        if len(sp) != 2:
            continue
        nx = h.find_next(["h1", "h2", "h3", "h4"])
        pm = re.match(r"^\s*(\d{1,4}(?:[.,]\d{1,2})?)\s*€", nx.get_text(" ", strip=True)) if nx else None
        if not pm:
            continue
        wine, prod = sp[0], sp[1].strip('"“” ')
        if _is_not_wine(wine, prod) or re.search(r"\b(?:rum|tequila|mezcal|gin|whisky|vodka)\b", wine, re.I):
            continue
        rows.append(_row(venue_id, _section(wine), wine, prod, f"{wine} | {prod} | {pm.group(0)}",
                         price=parse_price(pm.group(1))))
    return rows


# ==========================================================================
# 11. 'Wine Producer' written on one line with no separator and no price
#     column marker (Osteria al Duca, Giulietta e Romeo, Verona Antica, La
#     Fregola PDF). Producers are learnt from the list (word runs that close
#     or open several lines); otherwise the producer is the run of words after
#     the last wine word. Every split carries the flag producer_guess.
# ==========================================================================
def _tok_wine(t: str) -> bool:
    from .roma import _is_wine_word
    return _is_wine_word(t) or _k(t) in {"ripasso", "ripassa", "ris", "ris.", "riserva", "superiore", "classico", "cl.",
                                         "brut", "rose", "rosè", "rosé", "saten", "satèn", "dosage", "zero", "extra",
                                         "docg", "doc", "igt", "dogc", "metodo", "classico", "millesimato", "bianco",
                                         "rosso", "nero", "grigio", "chiaretto", "spumante", "frizzante", "passito"}


class SuffixSplitter:
    def __init__(self, texts: list[str]):
        cnt = Counter()
        for t in texts:
            toks = t.split()
            for n in (1, 2, 3):
                if len(toks) > n:
                    cnt[" ".join(toks[-n:])] += 1
                    cnt[" ".join(toks[:n])] += 1
        self.known = {c for c, k in cnt.items() if k >= 2 and c[:1].isupper() and not any(_tok_wine(w) for w in c.split())
                      and not re.search(r"\d", c)}

    def split(self, text: str) -> tuple[str, str | None]:
        toks = text.split()
        for n in (3, 2, 1):                                   # a learnt producer anywhere (longest first)
            for i in range(len(toks) - n, -1, -1):
                cand = " ".join(toks[i:i + n])
                if cand in self.known and (i > 0 or n < len(toks)):
                    rest = " ".join(toks[:i] + toks[i + n:])
                    if rest:
                        return rest, cand
        last = max((i for i, t in enumerate(toks) if _tok_wine(t)), default=None)
        if last is not None and last < len(toks) - 1:
            tail = toks[last + 1:]
            if tail[0][:1].isupper() and len(tail) <= 4:
                return " ".join(toks[:last + 1]), " ".join(tail)
        first = next((i for i, t in enumerate(toks) if _tok_wine(t)), None)
        if first and first <= 3 and toks[0][:1].isupper():
            return " ".join(toks[first:]), " ".join(toks[:first])
        return text, None


def _k(t: str) -> str:
    return strip_accents(t.lower()).strip("“”\"«»,.;:()")


def _wine_lines(lines: list[str]) -> list[str]:
    return [x for x in lines if any(_tok_wine(t) for t in x.split()) and 2 <= len(x.split()) <= 14
            and not re.search(r"[@©]|https?:|\b(?:prezzo|tappo|bottiglie|acquistat|applicato|cookie|privacy)\b", x, re.I)]


def name_producer_lines_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """Wine list as plain lines 'Barolo Castiglione Vietti 17' (no prices)."""
    lines = _wine_lines(_all_lines(raw))
    cleaned = [re.sub(r"\s+\d{2}$", "", x) for x in lines]
    sp = SuffixSplitter(cleaned)
    rows = []
    for raw_ln, ln in zip(lines, cleaned):
        if _is_not_wine(ln):
            continue
        wine, prod = sp.split(ln)
        if not prod:
            continue
        yy = re.search(r"\s(\d{2})$", raw_ln)
        rows.append(_guess_row(_row(venue_id, _section(ln), wine, prod, raw_ln,
                                    vintage_src=f"’{yy.group(1)}" if yy else wine), True))
    return rows


def price_after_lines_html(venue_id: str, raw: bytes) -> list[WineRow]:
    """Lines 'WINE TEXT with producer' / ['producer line'] / '36,00€' (Osteria Verona Antica)."""
    lines = _all_lines(raw)
    items, block = [], []
    for ln in lines:
        m = re.match(r"^(\d{1,4}[.,]\d{2})\s*€$", ln)
        if m:
            if block:
                items.append((block[-2:] if len(block) >= 2 and not _tok_wine(block[-1].split()[0]) and len(block[-1].split()) <= 4
                              else block[-1:], parse_price(m.group(1))))
            block = []
        elif ln.isupper() and re.search(r"BOLLICINE|VINI|ROSSI|BIANCHI|DOLCI|ROSATI", ln):
            block = []
        else:
            block.append(ln)
    texts = [" ".join(b) for b, _ in items]
    sp = SuffixSplitter(texts)
    rows = []
    for (b, price), text in zip(items, texts):
        text_n = re.sub(r"\b(?:Az\.?\s*(?:ag\w*\.?)?|Azienda agricola|Cantina|Tenuta)\s+", lambda m: m.group(0), text)
        m = re.search(r"\b(?:Az\.?\s*ag(?:r|ricola)?\.?|Azienda agricola|Az agricola)\s+([A-Z][\w’']+(?:\s+[A-Z][\w’']+){0,2})", text_n)
        if m:
            prod, wine = m.group(1), clean_space(text_n.replace(m.group(0), " "))
        else:
            first = text.split()[0]
            if first.isupper() and len(first) > 3 and not _tok_wine(first):
                prod, wine = first.title(), " ".join(text.split()[1:])
            else:
                wine, prod = sp.split(text)
        if not prod or _is_not_wine(text):
            continue
        rows.append(_guess_row(_row(venue_id, _section(text), wine, prod, f"{text} | {price}", price=price), True))
    return rows


def suffix_price_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Text PDF 'Wine Producer   40,00 €' with the producer sometimes wrapped
    onto the next line (Osteria La Fregola)."""
    text = _pdf_text(raw)
    items = []
    for line in text.splitlines():
        s = clean_space(line)
        if not s:
            continue
        m = re.match(r"^(?P<body>.+?)\s+(?P<price>\d{1,4}[.,]\d{2})\s*€$", s)
        if m:
            items.append([m.group("body"), parse_price(m.group("price")), s])
        elif items and len(s.split()) <= 3 and not _is_heading(s) and not PRICE_ONLY.match(s) \
                and s[:1].isupper() and not items[-1][2].endswith("+"):
            items[-1][0] += " " + s
            items[-1][2] += " +"
    sp = SuffixSplitter([b for b, _, _ in items])
    rows = []
    for body, price, src in items:
        if _is_not_wine(body) or re.search(r"\bprova\b|calice", body, re.I):
            continue
        wine, prod = sp.split(body)
        if not prod:
            continue
        rows.append(_guess_row(_row(venue_id, _section(body), wine, prod, src, price=price), True))
    return rows


# ==========================================================================
# 12. Shop platforms seen once in this list
# ==========================================================================
def opencart_fetch(list_url: str) -> bytes:
    """OpenCart categories 'url | url', following '?page=N' (no '&limit=', disallowed by robots.txt)."""
    s, pages = requests.Session(), []
    for start in [x.strip() for x in list_url.split("|") if x.strip()]:
        url, seen = start, set()
        while url and url not in seen and len(seen) < 60:
            seen.add(url)
            if pages:
                _sleep_for(url)
            r = _get_retry(url, s)
            pages.append({"url": url, "html": r.text})
            nxt = _soup(r.text).select_one(".pagination li.active + li a, .pagination a[rel=next]")
            url = urljoin(url, nxt["href"]) if nxt and nxt.get("href") else None
    return json.dumps({"pages": pages}, ensure_ascii=False).encode()


def opencart_tiles(venue_id: str, raw: bytes) -> list[WineRow]:
    """OpenCart product-layout tiles: brand line (producer), 'Wine - Producer' title, price."""
    rows, seen = [], set()
    for html in _pages_html(raw):
        for it in _soup(html).select(".product-layout"):
            t = it.select_one("h4 a, .caption a, .name a")
            if not t:
                continue
            title = _z(t.get_text(" "))
            b = it.select_one(".product-extra-details strong, .product-extra-details, .brand")
            prod = _z(b.get_text(" ")) if b else None
            if title in seen or _is_not_wine(title) or _format(title) == 700:
                continue
            seen.add(title)
            wine = title
            parts = [x.strip() for x in re.split(r"\s+-\s+", title)]
            if len(parts) >= 2:
                wine = " - ".join(parts[:-1])
                prod = prod or parts[-1]
            if prod:
                prod = prod.title() if prod.isupper() and len(prod) > 4 else prod
            pe = it.select_one(".price-new, .price")
            rows.append(_row(venue_id, _section(title), wine, prod, f"{title} | {prod} | {pe.get_text(' ', strip=True) if pe else ''}",
                             price=parse_price(pe.get_text()) if pe else None, fmt=_fmt_with_mg(_fmt_fix(title))))
    return rows


def passweb_fetch(list_url: str) -> bytes:
    """Passweb catalogue: the grid pages with '?p<ID>=N&ep<ID>=64' (ID of the
    ecCatalog component on the page) until a page adds no new product."""
    s, pages, seen = requests.Session(), [], set()
    first = _get_retry(list_url, s).text
    m = re.search(r'id="ecCatalog_(\d+)"', first)
    if not m:
        return json.dumps({"pages": [{"url": list_url, "html": first}]}).encode()
    cid = m.group(1)
    for n in range(1, MAX_PASSWEB_PAGES):
        url = f"{list_url}{'&' if '?' in list_url else '?'}p{cid}={n}&ep{cid}=64"
        _sleep_for(url)
        html = _get_retry(url, s).text
        codes = set(re.findall(r"Codice:\s*</[^>]+>\s*<[^>]+>\s*([\w-]+)", html)) or set(re.findall(r'data-id="(\d+)"', html))
        titles = set(re.findall(r'alt="([^"]{6,120})"', html))
        key = codes or titles
        if not key or key <= seen:
            break
        seen |= key
        pages.append({"url": url, "html": html})
    return json.dumps({"pages": pages}, ensure_ascii=False).encode()


MAX_PASSWEB_PAGES = 40


def passweb_tiles(venue_id: str, raw: bytes) -> list[WineRow]:
    """Passweb tiles '€ 25,00' / 'VINO ZENATO RIPASSA DOC SUPERIORE 75 CL' / 'Codice:'.
    Titles carry producer and wine with no separator: the producer is guessed
    (flag producer_guess)."""
    titles = []
    for html in _pages_html(raw):
        ls = _lines(html)
        for i in range(1, len(ls) - 1):
            if ls[i + 1].startswith("Codice") and ls[i - 1].startswith("€"):
                titles.append((ls[i], parse_price(ls[i - 1])))
    seen, items = set(), []
    for t, p in titles:
        if t in seen:
            continue
        seen.add(t)
        m = re.match(r"^(?:VINO|SPUMANTE|CHAMPAGNE|PROSECCO|FRANCIACORTA|TRENTO)\s+(.*)$", t)
        if not m or _is_not_wine(t):
            continue
        body = re.sub(r"\s+\d{2,3}\s*CL\.?$", "", m.group(1)).strip()
        items.append((t, body, p))
    sp = ProducerSplitter([b for _, b, _ in items])
    rows = []
    for t, body, p in items:
        wine, prod, guessed = sp.split(body)
        prod = prod.title() if prod else None
        rows.append(_guess_row(_row(venue_id, _section(t), wine.title(), prod, f"{t} | {p}", price=p,
                                    fmt=_fmt_with_mg(_fmt_fix(t))), guessed))
    return rows


def wix_store_fetch(list_url: str) -> bytes:
    """Wix Stores gallery pages '?page=N' (server-rendered) until no new product."""
    s, pages, seen = requests.Session(), [], set()
    for n in range(1, 30):
        url = list_url if n == 1 else f"{list_url}{'&' if '?' in list_url else '?'}page={n}"
        if n > 1:
            _sleep_for(url)
        html = _get_retry(url, s).text
        names = set(re.findall(r'data-hook="product-item-name"[^>]*>([^<]+)<', html))
        if not names or names <= seen:
            break
        seen |= names
        pages.append({"url": url, "html": html})
    return json.dumps({"pages": pages}, ensure_ascii=False).encode()


def wix_store(venue_id: str, raw: bytes) -> list[WineRow]:
    """Wix Stores tiles 'Wine 2022 | Producer' + price; without the bar the
    producer is matched against the shop's 'Produttore' filter list."""
    known, rows, seen = set(), [], set()
    for html in _pages_html(raw):
        ls = _lines(html)
        if "Produttore" in ls:
            i = ls.index("Produttore") + 1
            while i < len(ls) and ls[i] not in ("Ordina per", "Prezzo", "Formato bottiglia", "Tipologia Vino"):
                known.add(ls[i])
                i += 1
    for html in _pages_html(raw):
        soup = _soup(html)
        for it in soup.select('[data-hook="product-list-grid-item"], li[data-hook="product-list-grid-item"]'):
            ne = it.select_one('[data-hook="product-item-name"]')
            pe = it.select_one('[data-hook="product-item-price-to-pay"], [data-hook="product-item-price"]')
            if not ne:
                continue
            title = _z(ne.get_text(" "))
            if title in seen or _is_not_wine(title):
                continue
            seen.add(title)
            if "|" in title:
                wine, prod = [x.strip() for x in title.rsplit("|", 1)]
            else:
                prod = max((k for k in known if _norm(k) in _norm(title)), key=len, default=None)
                wine = clean_space(re.sub(re.escape(prod), " ", title, flags=re.I)) if prod else title
            rows.append(_row(venue_id, _section(title), wine, prod, f"{title} | {pe.get_text(' ', strip=True) if pe else ''}",
                             price=parse_price(pe.get_text()) if pe else None, fmt=_fmt_with_mg(_fmt_fix(title))))
    return rows


def fb3d_pdf_fetch(list_url: str) -> bytes:
    """The PDF behind a WordPress '3D FlipBook' page (base64 FB3D_CLIENT_DATA -> data.guid)."""
    s = requests.Session()
    html = _get_retry(list_url, s).text
    for b64 in re.findall(r"FB3D_CLIENT_DATA\.push\('([^']+)'\)", html):
        try:
            d = json.loads(base64.b64decode(b64))
        except ValueError:
            continue
        for post in (d.get("posts") or {}).values():
            pdf = (post.get("data") or {}).get("guid")
            if pdf and pdf.lower().endswith(".pdf"):
                _sleep_for(pdf)
                return _get_retry(pdf, s).content
    raise Blocked(f"no flipbook PDF found at {list_url}")


def flazio_fetch(list_url: str) -> bytes:
    """Flazio e-commerce categories 'url | url': pages '?page=N&_escaped_fragment_='
    up to the highest page linked (Crawl-delay honoured: 30 s on Piacere DiVino)."""
    s, pages = requests.Session(), []
    for start in [x.strip() for x in list_url.split("|") if x.strip()]:
        if pages:
            _sleep_for(start)
        html = _get_retry(start, s).text
        pages.append({"url": start, "html": html})
        nums = [int(n) for n in re.findall(r"\?page=(\d+)&(?:amp;)?_escaped_fragment_=", html)]
        for n in range(2, min(max(nums, default=1), 40) + 1):
            url = f"{start}?page={n}&_escaped_fragment_="
            _sleep_for(url)
            pages.append({"url": url, "html": _get_retry(url, s).text})
    return json.dumps({"pages": pages}, ensure_ascii=False).encode()


def flazio_lines(venue_id: str, raw: bytes) -> list[WineRow]:
    """Flazio list lines 'CODE - Wine - Label - Producer' / 'NewCondition' / '€' / '16.00' / 'In Stock'."""
    rows, seen = [], set()
    for html in _pages_html(raw):
        ls = _lines(html)
        for i, ln in enumerate(ls):
            m = re.match(r"^(\d{5,8})\s+-\s+(.+)$", ln)
            if not m or m.group(1) in seen or i + 4 >= len(ls) or not ls[i + 1].endswith("Condition"):
                continue
            seen.add(m.group(1))
            price = parse_price(ls[i + 3]) if ls[i + 2] == "€" else None
            stock = ls[i + 4] if ls[i + 2] == "€" else ""
            if re.search(r"out of stock|esaurit|non disponibile", stock, re.I):
                continue
            title = re.sub(r"^Sconti\s+", "", m.group(2))
            parts = [x.strip() for x in re.split(r"\s+-\s+", title) if x.strip()
                     and not YEAR_ONLY.match(x.strip()) and not FMT_TAIL.fullmatch(" " + x.strip())]
            if len(parts) < 2 or _is_not_wine(title):
                continue
            # 'Wine - Label - Producer' is the usual order; 'Producer - Wine ...' when only the last part reads as wine
            if _looks_like_wine(parts[-1]) and not _looks_like_wine(parts[0]):
                prod, wine = parts[0], " - ".join(parts[1:])
            else:
                wine, prod = " - ".join(parts[:-1]), parts[-1]
            wine = clean_space(re.sub(r"\s*\b\d(?:[.,]\d{1,3})?\s*l\b\.?", " ", wine, flags=re.I))
            rows.append(_row(venue_id, _section(wine), wine, prod, f"{ln} | {price} | {stock}", price=price,
                             vintage_src=title, fmt=_fmt_with_mg(_fmt_fix(title))))
    return rows


def two_column_heading_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Text PDF printed in two columns per page (Enoteca Parola catalogue):
    each half is read on its own; upper-case lines are producer headings
    ('CONTRATTO (Canelli - AT)'), regions or sections; a wine may span two
    lines and ends with its price ('Pas Dosé 2018      39')."""
    from .shops import _pdf_pages
    rows = []
    n = _pdf_pages(raw)
    size = re.search(r"Page size:\s+([\d.]+) x ([\d.]+)", subprocess_pdfinfo(raw))
    w, h = (float(size.group(1)), float(size.group(2))) if size else (421.0, 595.0)
    prod, section, pending = None, "", []
    for page in range(1, n + 1):
        for x0 in (0, w / 2):
            text = _pdf_text(raw, first=page, last=page, crop=(x0, 0, w / 2, h))
            for line in text.splitlines():
                s = line.replace("\xa0", " ").strip()
                if not s or PAGE_NO.match(s):
                    continue
                m = re.match(r"^(?P<body>.*?)\s{2,}(?P<price>\d{1,3}(?:\.\d{3})+|\d{1,4}(?:,\d{1,2})?)$", s)
                if m:
                    body = clean_space(" ".join(pending + [m.group("body")]))
                    pending = []
                    if not body or re.search(r"confezion|cassetta|astuccio|box", body, re.I) or _is_not_wine(body) \
                            or re.search(r"distillat|grapp|whisk|rum\b|gin\b|liquor|birr|cognac", section, re.I):
                        continue
                    rows.append(_row(venue_id, _section(section, body), body, prod, f"{prod} | {s}",
                                     price=parse_price(m.group("price")), fmt=_fmt_with_mg(_fmt_fix(body))))
                    continue
                if re.match(r"^\(.*\)?$", s):
                    continue                                 # '(S. Martino Alfieri - AT)'
                core = re.sub(r"\s*\(.*$", "", s).strip()
                if core and _is_heading(core) and len(core) >= 3:
                    pending = []
                    if _is_region(core) or re.search(r"\b(?:metodo|classico|bianch|ross|rosat|champagne|spumant|dolci|"
                                                     r"passit|magnum|distillat|grapp|liquor|vini|vino|italia|francia)\w*",
                                                     core, re.I) and "(" not in s:
                        if not _is_region(core):
                            section, prod = core.title(), None
                        continue
                    prod = core.title()
                    continue
                pending.append(s)
                pending = pending[-2:]
    return rows


def subprocess_pdfinfo(raw: bytes) -> str:
    import subprocess
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(raw)
        f.flush()
        return subprocess.run(["pdfinfo", f.name], capture_output=True).stdout.decode(errors="replace")


YEAR_SPLIT = re.compile(r"^(?P<wine>.+?)\s+(?P<year>(?:19|20)\d{2}|s\.\s?a\.?|n\.\s?v\.?)\s+(?P<prod>\S.*?)\s+"
                        r"(?P<price>\d{1,2}\s\d{2}|\d{1,4}(?:[.,]\d{1,2})?)\s*€?$", re.I)


def year_split_pdf(venue_id: str, raw: bytes) -> list[WineRow]:
    """Text PDF lines 'Wine  Vintage Producer  Price' where the vintage (or
    s.a.) separates the wine from the producer (IRIS, whose text layer also
    splits words and vintages: '20 22' is repaired). A wine name wrapped on
    the line above ('Valpolicella Superiore' / '2016 Producer 75') is joined.
    Grape lines '(corvina, ...)' and glass / spirits sections are skipped."""
    text = _pdf_text(raw)
    rows, section, skip, prev = [], "", False, ""
    for line in text.splitlines():
        s = clean_space(ZW_RX.sub("", line.replace("\xa0", " ")))
        if not s or PAGE_NO.match(s):
            continue
        s = BROKEN_YEAR.sub(lambda m: m.group(1) + m.group(2) + m.group(3), s)
        s = re.sub(r"\b0[.,]\s?(\d)\s?(\d)\s?(\d)?\s?l\b", lambda m: "0." + "".join(x or "" for x in m.groups()) + "l", s)
        m = YEAR_SPLIT.match(s)
        if not m:
            m2 = re.match(r"^(?P<year>(?:19|20)\d{2}|s\.\s?a\.?)\s+(?P<prod>\S.*?)\s+(?P<price>\d{1,4})$", s, re.I)
            if m2 and prev:
                m, s = YEAR_SPLIT.match(f"{prev} {s}"), f"{prev} {s}"
        if not m:
            if s.startswith("("):
                continue
            if _is_heading(s) and len(s) < 50:
                section, skip = s.title(), bool(COL_SKIP_SECTION.search(s))
                prev = ""
            else:
                prev = s if len(s) < 80 else ""
            continue
        prev = ""
        if skip:
            continue
        wine, prod = clean_space(m.group("wine")), clean_space(m.group("prod"))
        if _is_not_wine(wine) or len(prod) > 45:
            continue
        rows.append(_row(venue_id, _section(section, wine), f"{wine} {m.group('year')}", prod, s,
                         price=parse_price(m.group("price").replace(" ", "")), vintage_src=m.group("year"),
                         fmt=_fmt_with_mg(_fmt_fix(wine))))
    return rows


REGION_IMPORTERS = {
    "shopify_smart": shopify_smart,
    "woo_smart": woo_smart,
    "woo_loop": woo_loop,
    "columns_pdf": columns_pdf,
    "producer_left_pdf": producer_left_pdf,
    "header_columns_pdf": header_columns_pdf,
    "prestashop_smart": prestashop_smart,
    "catalog_csv": catalog_csv,
    "catalog_json": catalog_json,
    "wine_data_json": wine_data_json,
    "dash_card_html": dash_card_html,
    "slash_card_html": slash_card_html,
    "gattinara_cards": gattinara_cards,
    "plusminus_cards_html": plusminus_cards_html,
    "grape_heading_list_html": grape_heading_list_html,
    "abv_detail_html": abv_detail_html,
    "ratafia_cards_html": ratafia_cards_html,
    "name_producer_zone_html": name_producer_zone_html,
    "span_pair_html": span_pair_html,
    "name_producer_lines_html": name_producer_lines_html,
    "price_after_lines_html": price_after_lines_html,
    "suffix_price_pdf": suffix_price_pdf,
    "opencart_tiles": opencart_tiles,
    "passweb_tiles": passweb_tiles,
    "wix_store": wix_store,
    "flazio_lines": flazio_lines,
    "two_column_heading_pdf": two_column_heading_pdf,
    "year_split_pdf": year_split_pdf,
}

REGION_FETCHERS: dict = {
    "woo_cat": woo_cat_fetch,
    "woo_loop": woo_loop_fetch,
    "retry": retry_fetch,
    "pages_crawl": pages_crawl_fetch,
    "opencart": opencart_fetch,
    "passweb": passweb_fetch,
    "wix_store": wix_store_fetch,
    "fb3d_pdf": fb3d_pdf_fetch,
    "flazio": flazio_fetch,
}
