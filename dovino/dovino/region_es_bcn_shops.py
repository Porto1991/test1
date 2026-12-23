"""Barcelona wine shops (vinotecas / botigues de vi) with an online catalogue.

Sources are in sources_es_bcn_shops.json (ids ``es_bcn_``); every importer and
fetcher name here starts with ``es_bcn_shop_`` so nothing clashes with the other
region modules.

The generic importers in shops.py are tuned for Italian shops (section words,
wine hints, producer attributes). The Spanish/Catalan shops need:

* sections from Spanish/Catalan category names (Tintos/Negres, Blancos/Blancs,
  Espumosos/Cava/Corpinnat/Escumosos, Rosados/Rosats, Generosos, Dulces/Dolços),
  written as Spanish labels that winecat.wine_cat understands;
* a Spanish/Catalan "not a bottle of wine" filter (ginebra, ron, licor, cerveza,
  aceite, conservas, lotes, estuches, catas, tarjeta regalo ...);
* producer from attributes named Bodega / Celler / Productor / Elaborador.

Fetchers (polite: shops._get checks robots.txt for every URL; roma._sleep_for
waits >= 1.5 s, or the Crawl-delay, between requests):

* ``es_bcn_shop_woo``: WooCommerce Store API. ``list_url`` is the Store API
  products URL, optionally restricted to the wine categories, e.g.
  ``https://shop.es/wp-json/wc/store/v1/products?category=16,365`` (several
  URLs may be joined with `` | ``).
* the generic ``shopify`` fetcher (shops.shopify_fetch) for Shopify shops.
"""
from __future__ import annotations

import html as htmllib
import json
import re
from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse

import requests

from .model import WineRow
from .roma import _sleep_for
from .shops import (Blocked, _get, _is_not_wine, _row, _shopify_products,
                    _soup, _split_urls, _text, _format)
from .textutil import clean_space, parse_price, strip_accents

MAX_PAGES = 60


def _n(s: str | None) -> str:
    return strip_accents((s or "").lower())


# --------------------------------------------------------------------------
# Spanish / Catalan wine words
# --------------------------------------------------------------------------
SECTIONS = [  # order matters: "cava rosado" -> sparkling, "dulce blanco" -> sweet
    ("Espumosos", r"espumos|escumos|\bcavas?\b|champagne|corpinnat|cremant|sparkling|ancestral|pet.?nat|"
                  r"classic penedes|bombolle|burbuja|bubbl|franciacorta|prosecco|spumant"),
    ("Generosos y dulces", r"generos|\bdulces?\b|\bdolc|\bjerez|sherry|fortificad|\boporto|\bporto\b|madeira|"
                           r"\branci\b|rancio|\bport\b|sauternes|oxidativ|vino de licor|vi de licor|tokaj|\bpx\b|"
                           r"pedro ximenez|moscatel|\bmistela|\bfino\b|manzanilla|amontillado|oloroso|palo cortado|\bcream\b"),
    ("Rosados", r"rosad|rosat|\brose\b|\brosé|clarete"),
    ("Orange", r"orange|naranja|taronja|brisat|macerac|maceracio|pell\b|skin contact"),
    ("Tintos", r"tinto|\bnegres?\b|\bnegre\b|\bred\b|\brouge|\brosso"),
    ("Blancos", r"blanco|\bblancs?\b|\bwhite|\bbianco"),
]
SECTIONS = [(lab, re.compile(rx)) for lab, rx in SECTIONS]


def section_es(*texts: str) -> str:
    t = _n(" ".join(x or "" for x in texts))
    for lab, rx in SECTIONS:
        if rx.search(t):
            return lab
    return ""


NOT_WINE_ES = re.compile(
    r"\b(ginebra|ginebras|gin|ron|rones|rum|whisk(?:e)?y|bourbon|vodka|licor|licores|licors|crema de|cremas|"
    r"brandy|cognac|armagnac|calvados|orujo|aguardiente|pacharan|patxaran|anis|anisado|absenta|tequila|mezcal|"
    r"grappa|vermut|vermouth|vermu|bitter|aperitivos?|sake|soju|cerveza|cervezas|cervesa|cerveses|sidra|sidras|"
    r"sidre|sangria|tinto de verano|kombucha|mosto|zumo|suc|agua|aigua|refresco|tonica|sin alcohol|sense alcohol|0[.,]0|desalcoholizad\w*|"
    r"aceite|oli|vinagre|conserva|conservas|embutido|jamon|queso|formatge|chocolate|xocolata|galletas|turron|"
    r"lote|lotes|lot|estuche|estuches|cesta|cestas|caja|cajas|capsa|pack|tarjeta regalo|targeta regal|"
    r"targetes regal|gift ?card|bono regalo|cheque regalo|regalo|regal|"
    r"cata|catas|tast|tasting|curso|curs|taller|workshop|entrada|entradas|ticket|dinner|cena|sopar|evento|"
    r"suscripcion|subscripcio|club|copa|copas|sacacorchos|decantador|descorchador|abridor|accesorios?|"
    r"tote|bolsa|camiseta|t-shirt|merch|libro|llibre|botellero|nevera|glass|glasses)\b", re.I)

# Categories that are only wine even when the name says "caja" / "lote" is not there.
WINE_CAT = re.compile(r"\bvin|\bvi\b|\bvins\b|tinto|negre|blanc|rosad|rosat|espumos|escumos|\bcava|champagne|"
                      r"corpinnat|generos|dulce|dolc|orange|brisat|jerez|sherry", re.I)


def not_wine_es(*texts: str) -> bool:
    return any(NOT_WINE_ES.search(_n(t)) for t in texts if t) or _is_not_wine(*texts)


FORMAT_TOKEN = re.compile(
    r"\(?\s*\b(?:\d{1,3}(?:[.,]\d{1,3})?\s*(?:cl|ml|l|lt|ltr|litros?)\b\.?|magnum|jeroboam|doble magnum|"
    r"mitja ampolla|media botella|half bottle)\s*\)?", re.I)


def strip_format(name: str) -> str:
    """'AS SORTES 2025 75cl' -> 'AS SORTES 2025' (the size goes to format_ml)."""
    out = clean_space(FORMAT_TOKEN.sub(" ", name))
    out = clean_space(re.sub(r"\b\d{1,2}(?:[.,]\d)?\s*[º°](?!\w)", " ", out))     # alcohol '15º
    out = re.sub(r"[\s,\-–|·]+$", "", out)
    return out or name


def fmt_ml(*texts: str) -> int:
    t = " ".join(x or "" for x in texts)
    tn = _n(t)
    if re.search(r"doble magnum|double magnum", tn):
        return 3000
    if "jeroboam" in tn:
        return 3000
    if "magnum" in tn:
        return 1500
    if re.search(r"media botella|mitja ampolla|half bottle", tn):
        return 375
    return _format(t)


PRODUCER_ATTR = re.compile(r"bodega|celler|productor|prodcutor|porductor|producer|elaborador|winery|marca|brand|cantina|domaine|"
                           r"maison|viticultor|fabricante", re.I)
FORMAT_ATTR = re.compile(r"volum|cantidad|formato|format|capacidad|capacitat|tamano|tamaño|size|botella|ampolla|cl\b", re.I)


def _attr_format(attrs: dict) -> int | None:
    for k, v in (attrs or {}).items():
        if FORMAT_ATTR.search(k) and v:
            s = _n(str(v[0]))
            m = re.search(r"(\d+(?:[.,]\d+)?)\s*(cl|ml|l|lt|litros?)?\b", s)
            if not m:
                continue
            n = float(m.group(1).replace(",", "."))
            unit = m.group(2) or ("l" if n < 10 else "ml" if n >= 180 else "cl")
            ml = n * (10 if unit == "cl" else 1 if unit == "ml" else 1000)
            if 180 <= ml <= 18000:
                return int(round(ml))
    return None


def _smart_case(s: str) -> str:
    """Producer written in capitals ('LOXAREL') -> 'Loxarel' (short acronyms stay)."""
    if s and s.isupper() and len(re.sub(r"\W", "", s)) > 4:
        return " ".join(w if len(w) <= 2 and w.isalpha() and w not in ("DE", "LA", "EL", "DI") else w.capitalize()
                        for w in s.split())
    return s


def _remove_producer(name: str, producer: str) -> str:
    w = re.sub(r"(?i)(?<!\w)" + re.escape(producer) + r"(?!\w)", " ", name)
    w = clean_space(re.sub(r"^[\s,\-–|·]+|[\s,\-–|·]+$", "", clean_space(w)))
    if len(re.sub(r"[^\w]|\d", "", w)) < 2:          # only a year or a size was left ('Petrus 2018')
        return name
    return w


# ==========================================================================
# 1. WooCommerce Store API
# ==========================================================================
def _with_params(url: str, **params) -> str:
    p = urlparse(url)
    q = dict(parse_qsl(p.query))
    q.update({k: str(v) for k, v in params.items()})
    return urlunparse(p._replace(query=urlencode(q, safe=",")))


def es_bcn_shop_woo_fetch(list_url: str) -> bytes:
    """Products of a WooCommerce shop through the public Store API (wine categories only when given)."""
    s = requests.Session()
    out, seen = [], set()
    for url in _split_urls(list_url):
        if "/wp-json/" not in url:
            p = urlparse(url)
            url = f"{p.scheme}://{p.netloc}/wp-json/wc/store/v1/products"
        for page in range(1, MAX_PAGES + 1):
            u = _with_params(url, per_page=100, page=page)
            if out or page > 1:
                _sleep_for(u)
            r = _get(u, s)
            if r.status_code == 400:            # past the last page
                break
            r.raise_for_status()
            if "json" not in r.headers.get("content-type", ""):
                raise Blocked(f"Store API answered with {r.headers.get('content-type')} (bot challenge?)")
            prods = r.json()
            if not prods:
                break
            for x in prods:
                if x.get("id") in seen:
                    continue
                seen.add(x.get("id"))
                pr = x.get("prices") or {}
                out.append({
                    "name": htmllib.unescape(x.get("name") or ""),
                    "permalink": x.get("permalink"),
                    "price": pr.get("price"),
                    "minor": pr.get("currency_minor_unit", 2),
                    "range": [(pr.get("price_range") or {}).get("min_amount"),
                              (pr.get("price_range") or {}).get("max_amount")] if pr.get("price_range") else None,
                    "categories": [clean_space(htmllib.unescape(c["name"])) for c in x.get("categories", [])],
                    "tags": [htmllib.unescape(t["name"]) for t in x.get("tags", [])],
                    "brands": [htmllib.unescape(b["name"]) for b in x.get("brands", []) or []],
                    "attributes": {htmllib.unescape(a["name"]): [htmllib.unescape(t["name"]) for t in a.get("terms", [])]
                                   for a in x.get("attributes", [])},
                    "short": _text(x.get("short_description"))[:400],
                    "desc": _text(x.get("description"))[:600],
                    "in_stock": x.get("is_in_stock"),
                })
            if len(prods) < 100:
                break
    return json.dumps({"source": list_url, "products": out}, ensure_ascii=False).encode()


def es_bcn_shop_woo(venue_id: str, raw: bytes) -> list[WineRow]:
    """WooCommerce Store API blob -> wine rows (Spanish/Catalan categories and attributes).

    Producer from the shop's brand, else from an attribute named Bodega / Productor / Celler ...; without
    either it stays empty (guessing it from shared title words picked grapes and wine names in these shops).
    Vintage from the name, else from an Añada / Año attribute."""
    prods = json.loads(raw)["products"]
    rows: list[WineRow] = []
    for p in prods:
        name = clean_space(re.sub(r"\s*<br\s*/?>\s*", " - ", p["name"]))
        name = clean_space(re.sub(r"<[^>]+>", " ", name))
        cats = p.get("categories") or []
        cat_txt = " ".join(cats)
        if not_wine_es(name):
            continue
        if not any(WINE_CAT.search(_n(c)) for c in cats) and not section_es(name):
            continue
        if any(NOT_WINE_ES.search(_n(c)) for c in cats) and not any(WINE_CAT.search(_n(c)) for c in cats):
            continue
        attrs = p.get("attributes") or {}
        fmt = _attr_format(attrs) or fmt_ml(name)
        wine = strip_format(name)
        wine = re.sub(r"(?i)^vin[oi]\s+(?=\S)", "", wine)          # 'VINO NUALA SAUVIGNON BLANC'
        producer = p["brands"][0] if p.get("brands") else None
        if not producer:
            for k, v in attrs.items():
                if PRODUCER_ATTR.search(k) and v and v[0].strip() and not re.search(r"\d{5}", v[0]):
                    producer = v[0].strip()
                    break
        if producer:
            wine = _remove_producer(wine, producer)
            producer = _smart_case(producer)
        price = None
        if p.get("price"):
            price = int(p["price"]) / (10 ** int(p.get("minor") or 2)) or None
        style = " ".join(" ".join(v) for k, v in attrs.items() if re.search(r"estilo|estil|tipo|tipus|color|type", _n(k)))
        section = section_es(style + " " + cat_txt) or section_es(name)
        grapes = None
        for k, v in attrs.items():
            if re.search(r"variedad|varietat|uva|raim|grape|cepa|composici", _n(k)) and v:
                grapes = ", ".join(v)
        region = None
        for k, v in attrs.items():
            if re.search(r"\bd\.?o\b|denomina|region|regio|zona", _n(k)) and v:
                region = v[0]
        year = next((v[0] for k, v in attrs.items() if re.search(r"anada|any\b|ano\b|vintage|cosecha", _n(k)) and v), "")
        r = _row(venue_id, section, wine, producer, f"{name} | {', '.join(cats)} | {p.get('price')}",
                 price=price, vintage_src=f"{name} {year}", fmt=fmt, region=region, grapes=grapes)
        rows.append(r)
    return rows


# ==========================================================================
# 2. Shopify (blob from shops.shopify_fetch, fetcher "shopify")
# ==========================================================================
def _shopify_es(venue_id: str, raw: bytes, shop_vendors: tuple[str, ...] = (), skip_rx: re.Pattern | None = None,
                need_type: bool = False, wine_types: bool = False) -> list[WineRow]:
    """wine_types: a product type that is set must name a wine (Vino Tinto, Cava, Fino ...)."""
    rows: list[WineRow] = []
    shopv = {_n(v) for v in shop_vendors}
    for p in _shopify_products(raw):
        title = clean_space(p.get("title") or "")
        ptype = p.get("type") or ""
        tags = p.get("tags") or []
        if isinstance(tags, str):
            tags = [t.strip() for t in tags.split(",")]
        tag_txt = " ".join(tags)
        if not_wine_es(title, ptype):
            continue
        if skip_rx and (skip_rx.search(title) or skip_rx.search(ptype) or skip_rx.search(tag_txt)):
            continue
        if need_type and not ptype:
            continue
        if wine_types and ptype and not (WINE_CAT.search(_n(ptype)) or section_es(ptype)):
            continue
        vendor = clean_space(p.get("vendor") or "")
        producer = _smart_case(vendor) if vendor and _n(vendor) not in shopv else None
        wine = strip_format(title)
        if producer:
            wine = _remove_producer(wine, producer)
        elif vendor and _n(vendor) in shopv:
            producer = _smart_case(vendor)   # the shop's own label wine (e.g. La Natural)
        section = section_es(ptype) or section_es(tag_txt) or section_es(title)
        variants = p.get("variants") or [{"title": "Default Title", "price": None}]
        for v in variants:
            vt = clean_space(v.get("title") or "")
            if re.search(r"caja|case|pack|\bx\s?\d|\d\s?x\b|box", _n(vt)):
                continue                  # cases of 6 / 12
            price = parse_price(str(v.get("price") or "")) or None
            extra = "" if _n(vt) in ("default title", "") else vt
            rows.append(_row(venue_id, section, wine, producer,
                             f"{title} | {vendor} | {ptype} | {vt} | {v.get('price')}",
                             price=price, vintage_src=title, fmt=fmt_ml(title, extra)))
    return rows


def es_bcn_shop_lanatural(venue_id: str, raw: bytes) -> list[WineRow]:
    """LaNatural (Travessera de Gràcia): own label 'LA NATURAL' plus guest producers; type = colour."""
    return _shopify_es(venue_id, raw, shop_vendors=("LA NATURAL",), need_type=True,
                       skip_rx=re.compile(r"(?i)\b(sidra|mosto|merch)\b"))


def es_bcn_shop_catedral(venue_id: str, raw: bytes) -> list[WineRow]:
    """Bodegas La Catedral: vendor = bodega (the shop's own name on a few), type = Vino Tinto / Champagne / Fino ..."""
    return _shopify_es(venue_id, raw, shop_vendors=("Bodegas La Catedral",), wine_types=True)


# ==========================================================================
# 3. PrestaShop (blob from the generic "prestashop" fetcher)
# ==========================================================================
def es_bcn_shop_presta(venue_id: str, raw: bytes) -> list[WineRow]:
    """PrestaShop 1.7+ miniatures with Spanish names: colour from the title, image alt, DO line or blurb."""
    soup = _soup(raw)
    rows: list[WineRow] = []
    seen = set()
    for blk in soup.select("section[data-cat]") or [soup]:
        cat = blk.get("data-cat") or ""
        for a in blk.select("article.js-product-miniature, article.product-miniature"):
            pid = a.get("data-id-product")
            if pid in seen:
                continue
            seen.add(pid)
            t = a.select_one(".product-title")
            if not t:
                continue
            title = clean_space(t.get_text())
            catname = a.select_one(".product-category-name")
            catname = clean_space(catname.get_text()) if catname else ""
            img = a.select_one("img")
            alt = clean_space(img.get("alt") or "") if img else ""
            short = a.select_one(".product-description-short")
            short = clean_space(short.get_text(" "))[:200] if short else ""
            if not_wine_es(title) or (catname and NOT_WINE_ES.search(_n(catname)) and not WINE_CAT.search(_n(catname))):
                continue
            b = a.select_one(".product-brand")
            producer = clean_space(b.get_text()) if b else None
            pe = a.select_one(".product-price")
            price = parse_price(pe.get("content") or pe.get_text()) if pe is not None else None
            wine = strip_format(title)
            if producer:
                wine = _remove_producer(wine, producer)
            section = (section_es(title) or section_es(catname) or section_es(cat) or section_es(alt)
                       or section_es(short))
            rows.append(_row(venue_id, section, wine, producer, f"{title} | {catname} | {price}",
                             price=price, vintage_src=title, fmt=fmt_ml(title), region=catname or None))
    return rows


VARIANT_BOTTLE = re.compile(r"(?:19|20)\d{2}|\d\s*(?:cl|ml|l)\b|magnum", re.I)
BODY_EVENT = re.compile(r"tasting|dinner|we.re hosting|join us|bundle|six bottles|five bottles|party|\d{1,2}:\d{2}|"
                        r"\b\d{1,2}\s?(?:am|pm)\b", re.I)


def _first_sentence(body: str) -> str:
    return re.split(r"(?<=[.!?])\s", body or "", maxsplit=1)[0][:300]


def es_bcn_shop_antihype(venue_id: str, raw: bytes) -> list[WineRow]:
    """Antihype Wine (Bruc 150): Shopify, vendor = producer, variants '2024 / 75CL' (vintage / size).

    The shop's own products (vendor 'Antihype Wine': tastings, bundles, gift card) and every product whose
    variants carry no vintage or size are skipped. No product type or tags: the colour comes from the first
    sentence of the English description ('... is a dry red wine from ...')."""
    rows: list[WineRow] = []
    for p in _shopify_products(raw):
        title = clean_space(p.get("title") or "")
        vendor = clean_space(p.get("vendor") or "")
        body = p.get("body") or ""
        if _n(vendor) in ("antihype wine", "antihype") or not_wine_es(title):
            continue
        variants = [v for v in p.get("variants") or [] if VARIANT_BOTTLE.search(v.get("title") or "")]
        if not variants or BODY_EVENT.search(body[:200]):
            continue
        first = _first_sentence(body)
        section = section_es(title) or section_es(first)
        wine = _remove_producer(strip_format(title), vendor) if vendor else strip_format(title)
        for v in variants:
            vt = clean_space(v.get("title") or "")
            price = parse_price(str(v.get("price") or "")) or None
            r = _row(venue_id, section, wine, vendor or None, f"{title} | {vendor} | {vt} | {v.get('price')}",
                     price=price, vintage_src=vt + " " + title, fmt=fmt_ml(vt))
            rows.append(r)
    return rows


def es_bcn_shop_vinusbrindis(venue_id: str, raw: bytes) -> list[WineRow]:
    """Vinus & Brindis (Calaf 46): Shopify, vendor is the shop, no type or tags. The description starts
    'Name [vintage] Grapes Zone/DO 12,5% vol. ...': grapes and zone go to `grapes` so the colour can be read."""
    rows: list[WineRow] = []
    for p in _shopify_products(raw):
        title = clean_space(p.get("title") or "")
        body = clean_space(p.get("body") or "")
        if not_wine_es(title):
            continue
        m = re.search(r"\d{1,2}(?:[.,]\d{1,2})?\s*%\s*vol", body, re.I)
        if not m:
            continue                       # every bottle states its alcohol: no '% vol', not a bottle
        head = body[:m.start()]
        head = clean_space(re.sub(r"^" + re.escape(title) + r"\s*(?:(?:19|20)\d{2})?", "", head, flags=re.I))
        for v in p.get("variants") or []:
            vt = clean_space(v.get("title") or "")
            if re.search(r"caja|capsa|pack|\bx\s?\d", _n(vt)):
                continue
            price = parse_price(str(v.get("price") or "")) or None
            rows.append(_row(venue_id, section_es(title), strip_format(title), None,
                             f"{title} | {head[:120]} | {vt} | {v.get('price')}", price=price,
                             vintage_src=title + " " + body[:len(title) + 6], fmt=fmt_ml(title, vt),
                             grapes=head[:120] or None))
    return rows


REGION_IMPORTERS = {
    "es_bcn_shop_vinusbrindis": es_bcn_shop_vinusbrindis,
    "es_bcn_shop_antihype": es_bcn_shop_antihype,
    "es_bcn_shop_catedral": es_bcn_shop_catedral,
    "es_bcn_shop_presta": es_bcn_shop_presta,
    "es_bcn_shop_woo": es_bcn_shop_woo,
    "es_bcn_shop_lanatural": es_bcn_shop_lanatural,
}

REGION_FETCHERS = {
    "es_bcn_shop_woo": es_bcn_shop_woo_fetch,
}
