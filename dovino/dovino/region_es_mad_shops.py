"""Madrid wine shops (vinotecas / tiendas de vino) with an online catalogue.

Sources are in sources_es_mad_shops.json (ids ``es_mad_``). Every importer and
fetcher here is registered under an ``es_mad_shop_`` name. Most shops run a
standard platform, so the importers wrap the generic ones (WooCommerce Store
API, Shopify, PrestaShop) and then fix what is Spanish-specific:

* section from the Spanish category names (Tintos, Blancos, Rosados,
  Espumosos/Cava/Champagne, Generosos, Dulces), which drives the
  red/white/sparkling filter (winecat.wine_cat reads Spanish section names);
* Spanish non-wine products (vermut, licores, ginebra, orujo, cerveza,
  aceite, lotes/packs, estuches de varias botellas...) are dropped.

Every request goes through ``shops._get`` (robots.txt checked, 401/403/429 ->
Blocked) with >= 1.5 s between pages (``roma._sleep_for``).
"""
from __future__ import annotations

import html as htmllib
import json
import re
from urllib.parse import urlparse

import requests

from .model import WineRow
from .roma import _sleep_for
from .shops import Blocked, _format, _get, _is_not_wine, _norm, _row, _soup, _text
from .textutil import clean_space, find_vintage, parse_price

# --------------------------------------------------------------------------
# Spanish helpers
# --------------------------------------------------------------------------
ES_NOT_WINE = re.compile(
    r"\b(vermut|vermouth|vermu|licor|licores|ginebra|gin|orujo|pachar[aá]n|cerveza|cervezas|sidra|anis|an[ií]s|"
    r"brandy|whisky|whiskey|ron|vodka|tequila|mezcal|co[nñ]ac|armagnac|calvados|aguardiente|sake|absenta|pisco|"
    r"aceite|vinagre|conserva|conservas|queso|jam[oó]n|chocolate|turr[oó]n|mosto|zumo|agua|refresco|"
    r"lote|lotes|pack|packs|surtido|cesta|cestas|tarjeta regalo|cheque regalo|suscripci[oó]n|"
    r"cata|catas|curso|evento|entrada|copa|copas|decantador|sacacorchos|accesorio|accesorios|"
    r"sin alcohol|0[,.]0\s*%?|sangr[ií]a|tinto de verano|extra fruit|pamplemousse|melocot[oó]n|sabor)\b", re.I)
ES_MULTI = re.compile(r"\b\d+\s*(?:botellas|bot\.|uds?\.?|unidades)\b|\b\d+\s*x\s*\d", re.I)

ES_SECTIONS = [  # (pattern on a category / title, section name); first match wins
    (r"champagne|champ[aá]n", "Champagne"),
    (r"espumos|\bcavas?\b|corpinnat|cl[aà]ssic penedes|sparkling|ancestral|pet.?nat|burbuja", "Espumosos"),
    (r"generos|jerez|sherry|\bfinos?\b|manzanilla|amontillado|oloroso|palo cortado|montilla", "Generosos"),
    (r"\bdulces?\b|pedro xim|\bpx\b|moscatel|oporto|\bporto\b|tokaj|sauternes|madeira|fortificad", "Dulces"),
    (r"naranja|orange|brisad", "Naranjas"),
    (r"rosados?\b|\bros[eé]\b|clarete", "Rosados"),
    (r"blancos?\b|\bblanc\b|white", "Blancos"),
    (r"tintos?\b|\bnegre\b|\bred\b", "Tintos"),
]
ES_SECTIONS = [(re.compile(p, re.I), s) for p, s in ES_SECTIONS]


def es_section(*texts: str) -> str | None:
    """First Spanish section found in the texts, tried one text at a time."""
    for t in texts:
        n = _norm(t or "")
        for rx, name in ES_SECTIONS:
            if rx.search(n):
                if name == "Champagne" and re.search(r"\bcavas?\b|espumos|burbuja|sparkling", n):
                    return "Espumosos"
                return name
    return None


def es_not_wine(*texts: str) -> bool:
    return any(ES_NOT_WINE.search(_norm(t or "")) or ES_MULTI.search(t or "") for t in texts)


def _fix_rows(rows: list[WineRow], cats_of=lambda r: [], keep=lambda r: True) -> list[WineRow]:
    """Spanish post-pass shared by the wrappers: drop non-wine, set the section."""
    out = []
    for r in rows:
        title = r.raw.split(" | ")[0]
        if es_not_wine(title) or not keep(r):
            continue
        cats = cats_of(r)
        sec = None
        for c in sorted(cats, key=lambda c: _cat_rank(c)):
            sec = es_section(c)
            if sec:
                break
        sec = sec or es_section(title)
        if sec:
            r.section = sec
        out.append(r)
    return out


def _cat_rank(c: str) -> int:
    """Try the specific categories (espumosos, generosos...) before the broad ones."""
    sec = es_section(c)
    order = ["Champagne", "Espumosos", "Generosos", "Dulces", "Naranjas", "Rosados", "Blancos", "Tintos"]
    if not sec:
        return 99
    if re.search(r"blancos? y rosados?|rosados? y blancos?", _norm(c)):
        return 50
    return order.index(sec)


# --------------------------------------------------------------------------
# Casing and producer helpers
# --------------------------------------------------------------------------
LOWER_WORDS = {"de", "del", "la", "las", "los", "el", "y", "en", "di", "da", "du", "des", "le", "et", "i", "a", "al", "o"}
KEEP_UPPER = re.compile(r"^(?:DOC|DOCG|DOP|DOCa|AOC|AOP|IGP|IGT|VT|VdT|PX|VORS|VOS|II|III|IV|VI|VII|VIII|IX|XI|XII|"
                        r"XO|NV|BdB|1ER|MG|CB|USA|AC|TT|IG|RS|GR|LCH|KK)$", re.I)


def smart_case(s: str) -> str:
    """'LUNA BEBERIDE GODELLO 2026' -> 'Luna Beberide Godello 2026' (only for all-caps text)."""
    s = clean_space(s)
    letters = [c for c in s if c.isalpha()]
    if not letters or sum(c.isupper() for c in letters) < 0.8 * len(letters):
        return s
    out = []
    for i, w in enumerate(s.split(" ")):
        lw = w.lower()
        if KEEP_UPPER.match(w.strip("().,")):
            out.append(w.upper() if w.strip("().,").upper() not in ("DOCA", "VDT", "BDB") else w)
        elif i and lw in LOWER_WORDS:
            out.append(lw)
        else:
            out.append(re.sub(r"(^|[\-/'’(\"“.])([^\W\d_])", lambda m: m.group(1) + m.group(2).upper(), lw))
    return " ".join(out)


PRODUCER_PREFIX = re.compile(r"^(?:bodegas?|cellers?|celler|vi[nñ]edos?|vinos|grupo|hermanos|hnos\.?)\s+", re.I)


def strip_producer(title: str, producer: str | None) -> str:
    """Take the producer (or its core, without 'Bodegas') out of the title."""
    if not producer:
        return title
    for cand in (producer, PRODUCER_PREFIX.sub("", producer)):
        if len(cand) < 3:
            continue
        rx = re.compile(r"(?<![\w])" + r"[\s\-]+".join(map(re.escape, re.split(r"[\s\-]+", _norm(cand).strip()))) + r"(?![\w])")
        n = strip_accents_keep(title)
        m = rx.search(n)
        if m:
            rest = clean_space(title[:m.start()] + " " + title[m.end():]).strip(" -–|,.:")
            # keep the title when only a vintage / format would remain
            if re.sub(r"(?:19|20)\d{2}|\d+[.,]?\d*\s*(?:cl|l|ml)\b|magnum|\W", "", rest, flags=re.I):
                return rest
            return title
    return title


def strip_accents_keep(s: str) -> str:
    """Lower-case, accent-free copy with the same length as s (for index mapping)."""
    out = []
    for c in s:
        n = _norm(c)
        out.append(n if len(n) == 1 else c.lower())
    return "".join(out)


# --------------------------------------------------------------------------
# 1. WooCommerce Store API
#    list_url: one or more category URLs ('url | url'); the category slug is
#    the last path segment. The fetcher also reads the category tree, so that
#    the importer can tell producer categories (children of 'Bodegas',
#    'Productores', 'Marcas'...) from wine types and regions.
# --------------------------------------------------------------------------
def es_mad_shop_woo_fetch(list_url: str) -> bytes:
    s = requests.Session()
    urls = [x.strip() for x in list_url.split("|") if x.strip()]
    p0 = urlparse(urls[0])
    root = f"{p0.scheme}://{p0.netloc}"
    api = root + "/wp-json/wc/store/v1/products"
    cats, n = [], 0
    for page in range(1, 40):
        url = f"{api}/categories?per_page=100&page={page}"
        if n:
            _sleep_for(url)
        n += 1
        r = _get(url, s)
        if r.status_code == 400:
            break
        r.raise_for_status()
        if "json" not in r.headers.get("content-type", ""):
            raise Blocked(f"Store API answered with {r.headers.get('content-type')}")
        got = r.json()
        cats += [{"id": c["id"], "parent": c.get("parent"), "name": htmllib.unescape(c["name"]), "slug": c["slug"]}
                 for c in got]
        if len(got) < 100:
            break
    out, seen = [], set()
    for u in urls:
        p = urlparse(u)
        slug = [x for x in p.path.split("/") if x]
        q = f"{api}?per_page=100" + (f"&category={slug[-1]}" if slug else "")
        for page in range(1, 60):
            url = f"{q}&page={page}"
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
                    "categories": [c["id"] for c in x.get("categories", [])],
                    "brands": [htmllib.unescape(b["name"]) for b in x.get("brands", []) or []],
                    "attributes": {a["name"]: [htmllib.unescape(t["name"]) for t in a.get("terms", [])]
                                   for a in x.get("attributes", [])},
                    "short": _text(x.get("short_description"))[:300],
                    "in_stock": x.get("is_in_stock"),
                })
            if len(prods) < 100:
                break
    return json.dumps({"source": list_url, "categories": cats, "products": out}, ensure_ascii=False).encode()


PRODUCER_ROOT = re.compile(r"^(?:bodegas?|bodegas de vino|productor(?:es)?|marcas?|elaborador(?:es)?|brands?|producers?|"
                           r"wineries|winery|viticultores|cellers|domaines)$", re.I)
PRODUCER_ATTR = re.compile(r"^(?:bodegas?|productor|elaborador|marca|producer|winery|brand|domaine|fabricante|"
                           r"pa_bodega|pa_productor|pa_marca)$", re.I)
PACK_CAT = re.compile(r"colecci|\bpacks?\b|\blotes?\b|regalar|\bcestas?\b|suscripci|estuches|\bcajas?\b|"
                      r"tarjeta|\bcatas?\b|curso|experienc|evento|accesori", re.I)
SPIRIT_CAT = re.compile(r"destilad|licor|vermut|vermouth|ginebra|whisk|\bron\b|cervez|gourmet|aliment|aceite|"
                        r"conserv|sake|\bgin\b|brandy|cognac|aguardiente|orujo|refresco|bebidas", re.I)
VINTAGE_ATTR = re.compile(r"a[nñ]ada|cosecha|vintage", re.I)
FORMAT_ATTR = re.compile(r"formato|capacidad|tama[nñ]o|volumen|botella", re.I)
TYPE_ATTR = re.compile(r"tipo|color|categor", re.I)


def es_mad_shop_woo(venue_id: str, raw: bytes) -> list[WineRow]:
    d = json.loads(raw)
    cats = {c["id"]: c for c in d.get("categories", [])}
    roots = {cid for cid, c in cats.items() if PRODUCER_ROOT.match(_norm(c["name"]).strip())
             or PRODUCER_ROOT.match(c["slug"].replace("-", " "))}

    def under_root(cid: int) -> bool:
        seen = set()
        while cid and cid not in seen:
            seen.add(cid)
            c = cats.get(cid)
            if not c:
                return False
            if c.get("parent") in roots:
                return True
            cid = c.get("parent")
        return False
    rows = []
    for p in d["products"]:
        if p.get("in_stock") is False:
            continue
        name = clean_space(p["name"])
        cnames = [cats[c]["name"] if c in cats else str(c) for c in p.get("categories", [])]
        if any(PACK_CAT.search(c) for c in cnames):
            continue
        if any(SPIRIT_CAT.search(c) and not re.search(r"\bvinos?\b", c, re.I) for c in cnames):
            continue
        if es_not_wine(name) or _is_not_wine(name) or _format(name) == 700:
            continue
        attrs = p.get("attributes") or {}
        producer = None
        for k, v in attrs.items():
            if PRODUCER_ATTR.match(_norm(k).strip()) and v:
                producer = v[0]
        if not producer and p.get("brands"):
            producer = p["brands"][0]
        if not producer:
            for c in p.get("categories", []):
                if c in cats and under_root(c):
                    producer = cats[c]["name"]
                    break
        if not producer:
            for c in cnames:
                if re.match(r"(?:bodegas?|celler|domaine|ch[aâ]teau|maison)\s", c, re.I) and \
                        strip_producer(name, c) != name:
                    producer = c
                    break
        wine = smart_case(wine_name(strip_producer(name, producer)))
        producer = smart_case(producer) if producer else None
        price = int(p["price"]) / (10 ** int(p.get("minor") or 2)) if p.get("price") else None
        sec = None
        for c in sorted(cnames, key=_cat_rank):
            sec = es_section(c)
            if sec:
                break
        type_attr = " ".join(v for k, vs in attrs.items() if TYPE_ATTR.search(k) for v in vs)
        sec = sec or es_section(type_attr) or es_section(name) or "Vinos"
        fmt_txt = name + " " + " ".join(v for k, vs in attrs.items() if FORMAT_ATTR.search(k) for v in vs)
        r = _row(venue_id, sec, wine, producer, f"{name} | {producer} | {', '.join(cnames)} | {p.get('price')}",
                 price=price, vintage_src=name, fmt=_es_format(fmt_txt))
        if r.vintage is None:
            for k, vs in attrs.items():
                if VINTAGE_ATTR.search(k) and vs:
                    r.vintage = find_vintage(vs[0])
        rows.append(r)
    return rows


def _es_format(s: str) -> int:
    """Bottle size: '1,5 L', '150 cl', 'Magnum', '37,5 cl', 'Media botella', 'Doble Magnum 3 L'."""
    if re.search(r"\bjeroboam\b|doble magnum|double magnum", s, re.I):
        return 3000
    ml = _format(s)
    if ml != 750:
        return ml
    if re.search(r"\bmagnum\b|\bmg\b", s, re.I):
        return 1500
    if re.search(r"media botella|\bbenjam[ií]n\b", s, re.I):
        return 375
    return 750


SIZE_WORDS = re.compile(r"\(?\b\d{1,3}(?:[.,]\d{1,2})?\s*(?:cl|cls|l|lt|lts|litros?|ml)\b\.?\)?|"
                        r"\b(?:doble |double )?magnum\b|\bmg\b|\bjeroboam\b|\bmedia botella\b", re.I)


def wine_name(s: str) -> str:
    """Wine name without bottle-size words (the size is in format_ml)."""
    w = clean_space(SIZE_WORDS.sub(" ", s)).strip(" -–|,.:()")
    return w or clean_space(s)


# --------------------------------------------------------------------------
# 2. Shopify (blob from shops.shopify_fetch: title, vendor, type, tags, variants)
#    Producer = vendor unless it is the shop itself or a placeholder; the
#    section comes from the product type / tags ('Tintos', 'Espumosos'...).
#    Variants such as '2025 / 75 cl' give vintage and size; sold-out variants
#    are skipped.
# --------------------------------------------------------------------------
SHOPIFY_WINE = re.compile(r"\bvinos?\b|wine|tinto|blanco|rosado|espumos|champagne|\bcavas?\b|generos|dulce|jerez|"
                          r"naranja|orange|sparkling|corpinnat", re.I)
VENDOR_SKIP = re.compile(r"^(?:varios|various|vendor|default|otros|n/?a|-)$", re.I)


def _shopify_es(venue_id: str, raw: bytes, shop_names: tuple[str, ...] = (), need_wine_tag: bool = True) -> list[WineRow]:
    d = json.loads(raw)
    rows = []
    shop_n = {_norm(x) for x in shop_names}
    for p in d.get("products", []):
        title = clean_space(p.get("title") or "")
        ptype = p.get("type") or p.get("product_type") or ""
        if ">" in ptype:                       # Google taxonomy ('Alimentación > Bebidas > ...'): no information
            ptype = ""
        tags = p.get("tags") or []
        if isinstance(tags, str):
            tags = [t.strip() for t in tags.split(",")]
        tagtxt = " ".join(tags)
        if es_not_wine(title, ptype) or _is_not_wine(title) or _format(title) == 700:
            continue
        if any(PACK_CAT.search(t) or (SPIRIT_CAT.search(t) and not SHOPIFY_WINE.search(t)) for t in tags + [ptype]):
            continue
        if need_wine_tag and not SHOPIFY_WINE.search(ptype + " " + tagtxt):
            continue
        vendor = clean_space(p.get("vendor") or "")
        producer = None
        if vendor and _norm(vendor) not in shop_n and not VENDOR_SKIP.match(vendor):
            producer = vendor
        wine = strip_producer(title, producer)
        sec = es_section(ptype) or None
        if not sec:
            for t in sorted(tags, key=_cat_rank):
                sec = es_section(t)
                if sec:
                    break
        sec = sec or es_section(title) or "Vinos"
        for v in p.get("variants") or []:
            if v.get("available") is False:
                continue
            vt = clean_space(v.get("title") or "")
            if vt.lower() in ("default title", "default"):
                vt = ""
            if es_not_wine(vt):
                continue
            price = parse_price(str(v.get("price") or "")) or None
            vint = find_vintage(vt) or find_vintage(title)
            r = _row(venue_id, sec, smart_case(wine_name(wine)), smart_case(producer) if producer else None,
                     f"{title} | {vendor} | {ptype} | {tagtxt[:80]} | {vt} | {v.get('price')}",
                     price=price, vintage_src=title, fmt=_es_format(f"{title} {vt}"))
            r.vintage = vint
            rows.append(r)
    return rows


def es_mad_shop_shopify(venue_id: str, raw: bytes) -> list[WineRow]:
    return _shopify_es(venue_id, raw, shop_names=("reserva y cata", "cuvee 3000", "cuvée 3000", "en copa de balon", "en copa de balón",
                                                      "vinum enoteca", "vinum"))


# --------------------------------------------------------------------------
# 3. PrestaShop category pages (blob from shops.prestashop_fetch:
#    <section data-cat="H1"> + the product miniatures of every page).
#    Title / price / brand selectors cover the classic theme and the
#    'transformer' theme (h4.s_title_block). Producer = brand when the shop
#    shows it, else none (the title keeps it). Section from the category
#    name, the product URL path ('/vino-tinto/123-...') or the title.
# --------------------------------------------------------------------------
SHORT_VINTAGE = re.compile(r"(?:\s|\.)(\d{2})$")   # 'Cvt Valtuille Cepas Centenar.23', 'Joblot Givry ... 24'


def es_mad_shop_presta(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows, seen = [], set()
    for blk in soup.select("section[data-cat]") or [soup]:
        cat = blk.get("data-cat") or ""
        for a in blk.select("article.js-product-miniature, article.product-miniature"):
            pid = a.get("data-id-product")
            if pid in seen:
                continue
            seen.add(pid)
            t = a.select_one(".product-title a, .product-title, .s_title_block a, h3 a, h4 a")
            if not t:
                continue
            title = clean_space(t.get_text())
            href = (t.get("href") or "") if t.name == "a" else ""
            if es_not_wine(title) or _is_not_wine(title) or _format(title) == 700 or PACK_CAT.search(title):
                continue
            if a.select_one(".out-of-stock, .product-unavailable, .label-out-of-stock"):
                continue
            b = a.select_one(".product-brand, .product-manufacturer, .manufacturer_name, .pro_list_manufacturer")
            producer = clean_space(b.get_text()) if b else None
            pe = a.select_one(".product-price-and-shipping .price, .price, .product-price")
            price = parse_price(pe.get("content") or pe.get_text()) if pe is not None else None
            path = re.sub(r"https?://[^/]+", "", href)
            path_cat = " ".join(x for x in path.split("/")[:-1] if x and len(x) > 2).replace("-", " ")
            if SPIRIT_CAT.search(path_cat) or PACK_CAT.search(path_cat):
                continue
            sec = es_section(cat) or es_section(path_cat) or es_section(title) or "Vinos"
            wine = smart_case(wine_name(strip_producer(title, producer)))
            r = _row(venue_id, sec, wine, smart_case(producer) if producer else None,
                     f"{title} | {producer} | {cat} | {path_cat} | {price}",
                     price=price, vintage_src=title, fmt=_es_format(title))
            if r.vintage is None:
                m = SHORT_VINTAGE.search(title)
                if m and int(m.group(1)) <= 30:
                    r.vintage = 2000 + int(m.group(1))
            rows.append(r)
    return rows


def es_mad_shop_presta_fetch(list_url: str) -> bytes:
    """PrestaShop categories ('url | url') walked through their rel=next links,
    exactly as given (some hosts refuse '?resultsPerPage=', so the URL says
    whether to ask for it). Same blob as shops.prestashop_fetch."""
    s = requests.Session()
    out, seen, n = [], set(), 0
    for cat_url in [x.strip() for x in list_url.split("|") if x.strip()]:
        url, visited = cat_url, set()
        while url and url not in visited and len(visited) < 90:
            visited.add(url)
            if n:
                _sleep_for(url)
            n += 1
            r = _get(url, s)
            r.raise_for_status()
            soup = _soup(r.text)
            arts = [a for a in soup.select("article.js-product-miniature, article.product-miniature")
                    if a.get("data-id-product") not in seen]
            if not arts:
                break
            seen.update(a.get("data-id-product") for a in arts)
            out.append(f'<section data-cat="{htmllib.escape(cat_url)}">' + "".join(str(a) for a in arts) + "</section>")
            nxt = soup.select_one(".pagination a.next, .pagination a[rel=next]")
            url = nxt.get("href") if nxt is not None and nxt.get("href") else None
    return ("<html><body>" + "".join(out) + "</body></html>").encode()


def es_mad_shop_shopify_cols_fetch(list_url: str) -> bytes:
    """Shopify collections ('…/collections/vino-tinto | …/collections/rosados'):
    every collection through shops.shopify_fetch, each product tagged with
    its collection handle ('col:vino-tinto') so the importer knows the type."""
    from .shops import shopify_fetch
    out, seen = [], {}
    for i, u in enumerate(x.strip() for x in list_url.split("|") if x.strip()):
        if i:
            _sleep_for(u)
        handle = urlparse(u).path.rstrip("/").split("/")[-1]
        for p in json.loads(shopify_fetch(u))["products"]:
            key = p.get("handle") or p.get("title")
            tags = p.get("tags") or []
            if isinstance(tags, str):
                tags = [t.strip() for t in tags.split(",")]
            if key in seen:
                seen[key]["tags"].append("col:" + handle)
                continue
            p["tags"] = tags + ["col:" + handle]
            seen[key] = p
            out.append(p)
    return json.dumps({"source": list_url, "products": out}, ensure_ascii=False).encode()


REGION_IMPORTERS = {
    "es_mad_shop_woo": es_mad_shop_woo,
    "es_mad_shop_shopify": es_mad_shop_shopify,
    "es_mad_shop_presta": es_mad_shop_presta,
}
REGION_FETCHERS = {
    "es_mad_shop_woo": es_mad_shop_woo_fetch,
    "es_mad_shop_presta": es_mad_shop_presta_fetch,
    "es_mad_shop_shopify_cols": es_mad_shop_shopify_cols_fetch,
}
