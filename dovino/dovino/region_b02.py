"""Importers for Paolo's batch 02 (London: wine shops and restaurant lists).
Sources are in sources_b02.json (ids ``n<census>_<slug>``).

Every importer has the usual signature ``fn(venue_id, raw) -> list[WineRow]``
and is registered in ``REGION_IMPORTERS`` under a ``b02_`` name. Prices stay
in GBP as printed (the sources carry "currency": "GBP").

Shops (Shopify /products.json through shops.shopify_fetch, WooCommerce Store
API through shops.woo_store_fetch, Wix pages through the wix_store_cs fetcher,
plain HTML pages): sold-out products, mixed cases, gift cards, subscriptions,
events, beer, cider, spirits and alcohol-free drinks are skipped.

Restaurant PDFs: one configurable line parser (``_line_pdf``) reads
"vintage / wine / producer / price" lines of pdftotext -layout output, with
the section taken from headings (Champagne, White, Red ...). Paolo's notes are
applied per venue: by-the-glass, Coravin, half bottles, magnums and large
formats, fortified wines, sake, beer, cider and soft drinks are skipped.
"""
from __future__ import annotations

import json
import re

from bs4 import BeautifulSoup

from .importers import pdf_to_text
from .model import WineRow
from .producers import guess as _guess_producer
from .shops import _is_not_wine, _row, _section_from_words, _shopify_products, _soup
from .textutil import clean_space, find_format, find_vintage, strip_accents

YEAR = r"(?:19[4-9]\d|20[0-3]\d)"
YEAR_RX = re.compile(rf"(?<!\d){YEAR}(?!\d)")
NV_RX = re.compile(r"(?i)^(?:n\.?\s?v\.?|m\.?\s?v\.?|s\.?a\.?)$")


def _n(s: str) -> str:
    return strip_accents((s or "").lower())


def _tidy(s: str | None) -> str:
    return clean_space(re.sub(r"^[\s,;:–—\-|·•*●]+|[\s,;:–—\-|·•*●]+$", "", s or ""))


# Countries and wine regions: trailing title parts that are not the producer.
GEO = {
    "france", "italy", "spain", "portugal", "germany", "austria", "england", "uk", "wales", "scotland", "greece",
    "hungary", "slovenia", "croatia", "georgia", "lebanon", "usa", "california", "oregon", "washington",
    "new zealand", "australia", "south africa", "argentina", "chile", "uruguay", "canada", "chezia", "czechia",
    "czech republic", "switzerland", "romania", "moldova", "bulgaria", "israel", "japan", "china", "cyprus",
    "fra", "ita", "spa", "esp", "por", "ger", "aut", "aus", "sa", "nz", "usa", "eng", "arg", "chi", "gre", "hun",
    "burgundy", "bourgogne", "bordeaux", "champagne", "loire", "loire valley", "rhone", "rhone valley",
    "northern rhone", "southern rhone", "alsace", "jura", "savoie", "languedoc", "roussillon", "languedoc roussillon",
    "languedoc-roussillon", "provence", "beaujolais", "south west", "south-west france", "south west france",
    "sud ouest", "corsica", "ardeche", "auvergne", "gascony", "cahors", "jurancon",
    "piedmont", "piemonte", "tuscany", "toscana", "veneto", "sicily", "sicilia", "sardinia", "sardegna",
    "campania", "puglia", "abruzzo", "marche", "umbria", "lazio", "liguria", "lombardy", "lombardia",
    "friuli", "friuli-venezia giulia", "friuli venezia giulia", "alto adige", "trentino", "trentino-alto adige",
    "emilia-romagna", "emilia romagna", "calabria", "basilicata", "molise",
    "rioja", "ribera del duero", "priorat", "catalonia", "catalunya", "galicia", "rias baixas", "jerez",
    "andalucia", "castilla y leon", "navarra", "douro", "dao", "alentejo", "lisbon", "vinho verde", "bairrada",
    "mosel", "rheinhessen", "pfalz", "nahe", "rheingau", "baden", "franken", "wachau", "kamptal", "kremstal",
    "burgenland", "steiermark", "niederosterreich", "weinviertel", "tokaj", "santorini", "crete",
    "kent", "sussex", "east sussex", "west sussex", "hampshire", "south downs", "surrey", "essex", "cornwall",
    "marlborough", "central otago", "hawkes bay", "martinborough", "barossa", "barossa valley", "mclaren vale",
    "margaret river", "yarra valley", "adelaide hills", "clare valley", "tasmania", "hunter valley",
    "stellenbosch", "swartland", "western cape", "franschhoek", "paarl", "elgin", "walker bay", "coastal region",
    "mendoza", "napa", "napa valley", "sonoma", "sonoma coast", "willamette valley", "maipo", "colchagua",
    "medoc", "haut-medoc", "pauillac", "margaux", "saint-emilion", "st emilion", "pomerol", "pessac-leognan",
    "sauternes", "graves", "mâconnais", "maconnais", "chablis", "cote de nuits", "cote de beaune",
    "lodi", "cape town", "paphos", "szekszard", "thessaloniki", "maule valley", "itata valley", "paso robles",
    "minho", "rueda", "lisboa", "santa cruz", "santa cruz mountains", "sonoma county", "russian river valley",
    "alexander valley", "napa county", "central coast", "santa barbara", "oakville", "rutherford", "howell mountain",
    "columbia valley", "finger lakes", "okanagan valley", "douro valley", "western australia", "south australia",
    "victoria", "new south wales", "hawke's bay", "hawkes bay", "gisborne", "waipara", "nelson", "canterbury", "setubal", "texas", "new york", "sicily, italy", "tokaji", "madeira",
}


GEO_SUFFIX = re.compile(r"(?i)^valle\s|^(?:[A-Z][\w'’.-]*\s){0,3}(?:valley|hills|mountains?|peak|ranges|coast|county|highlands|"
                        r"river|vale|creek|heights|bench|plateau|downs)$")
GEO_EXTRA = {"valdeorras", "bierzo", "toro", "rueda", "jumilla", "montsant", "penedes", "calatayud", "campo de borja",
             "ribeira sacra", "ribeiro", "mendoza", "salta", "patagonia", "maipo valley", "colares", "sta rita hills",
             "santa rita hills", "atlas peak", "spring mountain", "mount veeder", "macedon ranges", "beechworth",
             "heathcote", "geelong", "mornington peninsula", "swan valley", "constantia", "hemel-en-aarde",
             "epanomi", "naoussa", "nemea", "etna", "langhe", "montalcino", "bolgheri", "chianti classico",
             "barolo", "barbaresco", "brunello di montalcino", "rioja", "rioja alta", "rioja alavesa", "montagne de reims",
             "cote des blancs", "côte des blancs", "vallee de la marne", "aube", "cote des bar", "reims", "epernay",
             "ay", "piedmont", "tuscany", "veneto", "sicily", "mosel", "wachau", "kamptal", "douro", "central otago",
             "marlborough", "barossa", "mclaren vale", "margaret river", "napa", "napa valley", "sonoma",
             "cote rotie", "hermitage", "chateauneuf-du-pape", "cornas", "condrieu", "sancerre", "chablis",
             "valpolicella", "amarone", "alto adige", "friuli", "collio", "jerez", "priorat", "ribera del duero",
             "arbois", "savennieres", "vouvray", "saumur", "chinon", "pouilly-fume", "meursault", "pomerol",
             "saint-emilion", "pauillac", "margaux", "saint-julien", "st julien", "pessac-leognan", "sauternes",
             "tasmania", "yarra valley", "swartland", "stellenbosch", "willamette valley", "santa barbara county",
             "mendoza", "uco valley", "valle de uco", "paarl", "elgin", "okanagan"}


def _is_geo(part: str) -> bool:
    p = re.sub(r"[^a-z\- ]", "", _n(part)).strip()
    return p in GEO or p in GEO_EXTRA or bool(GEO_SUFFIX.match(part.strip())) and not PROD_WORDS.search(part)


# Words that mark a producer ("Domaine X", "X Winery").
PROD_WORDS = re.compile(
    r"(?i)\b(?:domaine|dom\.|ch[aâ]teau|ch\.|chateau|clos|maison|cave|caves|cantina|cantine|tenuta|fattoria|podere|"
    r"azienda|bodega|bodegas|celler|quinta|herdade|weingut|winery|wines|vineyards?|estate|famille|familia|"
    r"family|vignobles?|vignerons|freres|fr[eè]res|fils|union|mas|agricola|cascina|schloss|hof|cellars?)\b")


def _vintage(s: str) -> int | None:
    m = YEAR_RX.search(s or "")
    return int(m.group(0)) if m else find_vintage(s or "")


# ==========================================================================
# 1. Shops
# ==========================================================================
SHOP_SKIP = re.compile(
    r"(?i)\b(?:mixed|case|cases|selection pack|gift|voucher|subscription|sub club|pre-paid|hamper|box of|"
    r"\d+\s*x\s*\d+\s*(?:ml|cl)|\d+\s*bottle|tasting|event|reservation|reserve a table|delivery|courier|"
    r"alcohol[- ]free|non[- ]alcoholic|0\.0%|0\.\d+%|low & no|beer|cider|lager|ipa|vermouth|spirits?|"
    r"stocking stuffer|whisky|gin|brandy|liqueur|limoncello|kombucha|soft drink|snack|crisps|chocolate|"
    r"bottle bag|glassware|corkscrew|club)\b")


def _avail(p: dict) -> list[dict]:
    return [v for v in p.get("variants") or [] if v.get("available") is not False]


def _tags(p: dict) -> list[str]:
    tags = p.get("tags") or []
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",")]
    return tags


def _fmt(s: str) -> int:
    t = _n(s)
    if re.search(r"\bmag(?:num)?\b", t):
        return 1500
    m = re.search(r"\b(\d{3,4})\s?ml\b", t)
    if m:
        return int(m.group(1))
    m = re.search(r"\b(\d{2,3})\s?cl\b", t)
    if m:
        return int(m.group(1)) * 10
    return find_format(s)


def _shop_row(venue_id: str, section: str, wine: str, producer: str | None, raw: str, price, src: str) -> WineRow:
    wine = _strip_vintage(wine) or _tidy(wine)
    producer = _tidy(producer) or None
    r = _row(venue_id, section, wine, producer, raw, price=price, vintage_src=src, fmt_src=src)
    r.vintage = _vintage(src)
    r.format_ml = _fmt(src)
    return r


def _strip_vintage(s: str) -> str:
    s = re.sub(r"(?<!\d)\d{2}/\d{2}(?!\d)", " ", s)
    s = re.sub(rf"(?<!\d){YEAR}(?:\s*/\s*\d{{2,4}})?(?!\d)", " ", s)
    s = re.sub(r"(?i)\b(?:n\.?v\.?|m\.?v\.?)(?=\s|$|,)", " ", s)
    return _tidy(s)


def _price(v: dict) -> float | None:
    try:
        x = float(v.get("price") or 0)
    except ValueError:
        return None
    return x or None


def _shopify_rows(venue_id: str, raw: bytes, split, section_fn, skip=None) -> list[WineRow]:
    """Available Shopify products -> rows; split(p, title) -> (wine, producer)."""
    rows = []
    for p in _shopify_products(raw):
        title = clean_space(p.get("title") or "")
        vs = _avail(p)
        if not vs or SHOP_SKIP.search(title) or SHOP_SKIP.search(p.get("type") or "") or _is_not_wine(title):
            continue
        if skip and skip(p, title):
            continue
        wine, producer = split(p, title)
        if not producer:
            producer = _guess_producer(title)
            if producer:
                w = re.sub(r"\s+".join(map(re.escape, producer.split())), " ", wine, flags=re.I)
                wine = _tidy(w) or wine
        if not wine:
            continue
        section = section_fn(p, title)
        for v in vs[:1]:
            rows.append(_shop_row(venue_id, section, wine, producer,
                                  f"{title} | {p.get('vendor')} | {p.get('type')} | {v.get('price')}", _price(v), title))
    return rows


def _sec_tags(p: dict, title: str) -> str:
    if re.search(r"(?i)sweet|fortified|dessert", p.get("type") or ""):
        return "Dolci"
    s = _section_from_words(p.get("type") or "", " ".join(_tags(p)))
    return s if s != "Vini" else _section_from_words(title)


# --- La Cave de Bruno: "Cuvée, Producer, Appellation, 2023 (organic)" ------
def _bruno_split(p: dict, title: str):
    t = re.sub(r"\((?:organic|biodynamic|natural|vegan)\)", " ", title, flags=re.I)
    parts = [_tidy(x) for x in t.split(",")]
    parts = [x for x in parts if x and not YEAR_RX.fullmatch(x) and not NV_RX.match(x)]
    parts = [_strip_vintage(x) for x in parts]
    parts = [x for x in parts if x]
    if len(parts) < 2:
        return parts[0] if parts else title, None
    idx = next((i for i, x in enumerate(parts) if PROD_WORDS.search(x) and not re.match(r"(?i)(?:aoc|aop|igp)\b", x)), None)
    if idx is None:
        idx = 1 if len(parts) >= 3 else None
    if idx is None:
        return ", ".join(parts), None
    prod = re.split(r"\s+(?=(?:AOC|AOP|IGP)\b)", parts[idx])
    rest = parts[:idx] + ([prod[1]] if len(prod) > 1 else []) + parts[idx + 1:]
    return ", ".join(rest) or parts[idx], prod[0]


def b02_cavedebruno(venue_id: str, raw: bytes) -> list[WineRow]:
    return _shopify_rows(venue_id, raw, _bruno_split, _sec_tags)


# --- Forest Wines: titles 'Producer Wine' or 'Wine, Producer' ---------------
FOREST_SHOP = {"forest wines"}


def _comma_producer(title: str) -> tuple[str, str | None]:
    parts = [_tidy(x) for x in title.split(",") if _tidy(x)]
    parts_ng = [x for x in parts if not _is_geo(x)]
    if len(parts_ng) >= 2:
        for i in (len(parts_ng) - 1, 0):
            if PROD_WORDS.search(parts_ng[i]):
                return ", ".join(x for j, x in enumerate(parts_ng) if j != i), parts_ng[i]
    return title, None


def _forest_split(p: dict, title: str):
    vendor = clean_space(p.get("vendor") or "")
    if vendor and _n(vendor) not in FOREST_SHOP:
        w = re.sub(re.escape(vendor), " ", title, flags=re.I)
        return _tidy(w) or title, vendor
    wine, prod = _comma_producer(title)
    if prod:
        return wine, prod
    g = _guess_producer(title)
    if g:
        w = re.sub(r"\s+".join(map(re.escape, g.split())), " ", title, flags=re.I)
        return _tidy(w) or title, g
    return title, None


def b02_forest(venue_id: str, raw: bytes) -> list[WineRow]:
    def skip(p, title):
        t = _n(p.get("type") or "")
        return not re.search(r"wine|sparkling|champagne", t) or "case" in t or re.search(r"(?i)\bcan\b", title)
    return _shopify_rows(venue_id, raw, _forest_split, _sec_tags, skip)


# --- Hector's: 'Producer - Wine 2020' and vendor = producer -----------------
def _vendor_dash_split(p: dict, title: str, shop: str):
    vendor = clean_space(p.get("vendor") or "")
    t = re.sub(r"(?i)\s*\(?\b\d{2,4}\s?(?:ml|cl)\b\)?", " ", title)
    t = re.sub(r"(?i)\bMAG(?:NUM)?\b", " ", t)
    parts = re.split(r"\s+[-–]\s+", t, maxsplit=1)
    if len(parts) == 2:
        wine, prod = parts[1], parts[0]
    else:
        wine, prod = t, None
    if vendor and shop not in _n(vendor):
        if prod is None:
            w = re.sub(re.escape(vendor), " ", t, flags=re.I)
            wine = w if _tidy(w) else t
        prod = vendor
    return _tidy(wine), prod


def b02_hectors(venue_id: str, raw: bytes) -> list[WineRow]:
    def skip(p, title):
        tg = " ".join(_tags(p)).lower()
        return bool(re.search(r"\b(?:beer|cider|lambic|vermouth|spirits?|aperitif|alcohol free|gift)\b", tg + " " + _n(p.get("type") or "")))
    return _shopify_rows(venue_id, raw, lambda p, t: _vendor_dash_split(p, t, "hector"), _sec_tags, skip)


NOT_PRODUCER = re.compile(
    r"(?i)\b(?:grand cru|1er cru|premier cru|sparkling|brut|extra dry|valley|skin|cantina|kellerei|reserva|riserva|"
    r"blanc|rouge|rosso|bianco|red|white|ros[eé]|pinot|chardonnay|riesling|sauvignon|merlot|syrah|shiraz|"
    r"cabernet|grenache|malbec|tempranillo|nebbiolo|sangiovese|late harvest|noble)\b")


# --- Vindinista: 'Wine, Producer, 2022, Country (s) (v)' --------------------
def _vindinista_split(p: dict, title: str):
    t = re.sub(r"\((?:[a-z]{1,2})\)", " ", title, flags=re.I)
    parts = [_tidy(x) for x in t.split(",")]
    parts = [_strip_vintage(x) for x in parts]
    parts = [x for x in parts if x and not _is_geo(x)]
    if len(parts) < 2:
        return (parts[0] if parts else _strip_vintage(t)), None
    if PROD_WORDS.search(parts[0]) and not PROD_WORDS.search(parts[-1]) or NOT_PRODUCER.search(parts[-1]):
        return ", ".join(parts[1:]), parts[0]
    return ", ".join(parts[:-1]), parts[-1]


def b02_vindinista(venue_id: str, raw: bytes) -> list[WineRow]:
    def skip(p, title):
        t = _n(p.get("type") or "")
        return not re.search(r"wine|sparkling|orange|fortified|rose", t)
    return _shopify_rows(venue_id, raw, _vindinista_split, _sec_tags, skip)


# --- Hop Burns & Black: 'Producer Wine 2025 12% (750ml)', vendor ------------
def _hbb_split(p: dict, title: str):
    vendor = clean_space(p.get("vendor") or "")
    t = re.sub(r"\s*\d+(?:\.\d+)?\s?%", " ", title)
    t = re.sub(r"(?i)\(\s*\d+\s?(?:ml|cl)\s*\)", " ", t)
    t = _tidy(t)
    if not vendor or re.search(r"(?i)hop burns|not specified", vendor):
        g = _guess_producer(t)
        return t, g
    vn = _n(vendor).replace("-", " ")
    tn = _n(t).replace("-", " ")
    if tn.startswith(vn):
        return _tidy(t[len(vendor):]) or t, vendor
    first = vn.split()[-1]
    if first in tn.split():
        # 'Mas de Daumas Gassac Rose' with vendor 'Gassac': cut up to the vendor's last word
        i = tn.split().index(first)
        words = t.split()
        if i < 5:
            return _tidy(" ".join(words[i + 1:])) or t, " ".join(words[:i + 1])
    return t, vendor


def b02_hbb(venue_id: str, raw: bytes) -> list[WineRow]:
    def sec(p, title):
        st = " ".join(x.split(":", 1)[1] for x in _tags(p) if x.lower().startswith("style:"))
        if re.search(r"(?i)sparkling", st):
            return "Bollicine"
        if re.search(r"(?i)rose", st):
            return "Rosati"
        if re.search(r"(?i)orange", st):
            return "Orange"
        if re.search(r"(?i)dessert|sweet", st):
            return "Dolci"
        s = _section_from_words(st)
        return s if s != "Vini" else _section_from_words(title)
    return _shopify_rows(venue_id, raw, _hbb_split, sec)


# --- Provisions: "Producer - Wine '22 - Region, Country" -------------------
def _provisions_split(p: dict, title: str):
    parts = [x.strip() for x in re.split(r"\s+[-–]\s+", title) if x.strip().upper() != "MAGNUM"]
    if parts and ("," in parts[-1] or _is_geo(parts[-1])) and len(parts) >= 3:
        parts = parts[:-1]
    if len(parts) >= 2:
        wine = re.sub(r"\s*[’'‘]\d{2}\b", " ", " - ".join(parts[1:]))
        return _tidy(wine), parts[0]
    return title, None


def b02_provisions(venue_id: str, raw: bytes) -> list[WineRow]:
    def sec(p, title):
        tt = " ".join(x.split("_", 1)[1] for x in _tags(p) if x.startswith("Type_"))
        s = _section_from_words(tt, p.get("type") or "")
        return s if s != "Vini" else _section_from_words(title)

    def skip(p, title):
        return "case" in _n(p.get("type") or "") or not any(x == "Category_Wine" for x in _tags(p)) and "wine" not in _n(p.get("type") or "")
    return _shopify_rows(venue_id, raw, _provisions_split, sec, skip)


# --- Bedales: "Producer, Wine, Region, Country" / "Producer. Wine. NV. France"
def _bedales_split(p: dict, title: str):
    t = re.sub(r"(?i)\b\d{3,4}\s?ml\b", " ", title)
    parts = [_tidy(x) for x in re.split(r"[.,]\s+|\.$", t)]
    parts = [x for x in parts if x and not _is_geo(x) and not NV_RX.match(x) and not YEAR_RX.fullmatch(x)]
    if len(parts) < 2:
        return (parts[0] if parts else title), None
    idx = next((i for i, x in enumerate(parts) if PROD_WORDS.search(x) or re.match(r"(?i)champagne\s+\S", x)), 0)
    prod = re.sub(r"(?i)^champagne\s+", "", parts[idx])
    return ", ".join(x for i, x in enumerate(parts) if i != idx), prod


def b02_bedales(venue_id: str, raw: bytes) -> list[WineRow]:
    def sec(p, title):
        s = _section_from_words(p.get("type") or "")
        if s == "Vini":
            t = _n(p.get("type") or "")
            s = "Bianchi" if "white" in t else "Rossi" if re.search(r"\bred\b", t) else _section_from_words(title)
        return s
    return _shopify_rows(venue_id, raw, _bedales_split, sec)


# --- Golborne: "Wine, Producer, Region, CTRY", vendor = producer -----------
def _golborne_split(p: dict, title: str):
    vendor = clean_space(p.get("vendor") or "")
    parts = [_tidy(x) for x in title.split(",")]
    parts = [x for x in parts if x and not _is_geo(x)]
    if vendor and "golborne" not in _n(vendor):
        rest = [x for x in parts if _n(x) != _n(vendor)]
        return ", ".join(rest) or title, vendor
    return _comma_producer(title)


def b02_golborne(venue_id: str, raw: bytes) -> list[WineRow]:
    return _shopify_rows(venue_id, raw, _golborne_split, _sec_tags)


# --- Coulure (WooCommerce Store API): "2022 Producer, Wine, Region, Country"
def b02_coulure(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    for p in json.loads(raw)["products"]:
        name = clean_space(p["name"])
        cats = " ".join(p.get("categories") or [])
        if not p.get("in_stock") or not re.search(r"(?i)wine", cats) or re.search(r"(?i)mixed|reserv", cats):
            continue
        if SHOP_SKIP.search(name) or _is_not_wine(name):
            continue
        t = _strip_vintage(re.sub(r"(?i)\bmagnum\b", " ", name))
        parts = [_tidy(x) for x in t.split(",")]
        parts = [x for x in parts if x and not _is_geo(x)]
        if len(parts) >= 2 and "," in t.split(parts[0], 1)[1][:2]:
            wine, prod = ", ".join(parts[1:]), parts[0]
        else:
            wine, prod = ", ".join(parts), _guess_producer(t)
        price = int(p["price"]) / (10 ** int(p.get("minor") or 2)) if p.get("price") else None
        sec = _section_from_words(cats)
        if "Dessert" in cats:
            sec = "Dolci"
        rows.append(_shop_row(venue_id, sec, wine, prod, f"{name} | {cats} | {p.get('price')}", price or None, name))
    return rows


# --- Lady of the Grapes (Wix): "Wine 2024, Producer" ------------------------
def b02_ladygrapes(venue_id: str, raw: bytes) -> list[WineRow]:
    try:
        pages = json.loads(raw)["pages"]
    except (ValueError, KeyError):
        pages = [{"html": raw.decode("utf-8", "replace")}]
    rows, seen = [], set()
    for pg in pages:
        soup = _soup(pg["html"])
        for n in soup.select('[data-hook="product-item-name"]'):
            box = n.find_parent(attrs={"data-hook": "product-list-grid-item"}) or n.find_parent("li") or n.parent.parent
            name = clean_space(n.get_text(" "))
            if name in seen or SHOP_SKIP.search(name) or _is_not_wine(name):
                continue
            seen.add(name)
            if box.select_one('[data-hook="product-item-out-of-stock"]'):
                continue
            pe = box.select_one('[data-hook="product-item-price-to-pay"], [data-hook="product-item-price"]')
            m = re.search(r"£\s*([\d,]+(?:\.\d{2})?)", pe.get_text(" ") if pe else "")
            price = float(m.group(1).replace(",", "")) if m else None
            if "," in name:
                wine, prod = name.rsplit(",", 1)
            else:
                wine, prod = name, None
            prod = _strip_vintage(re.sub(r"\(\s*\d+\s?cl\s*\)", " ", prod)) if prod else None
            rows.append(_shop_row(venue_id, _section_from_words(name), _strip_vintage(wine), prod,
                                  f"{name} | {price}", price, name))
    return rows


# --- Lant Street Wine (OpenCart page): 'Producer Wine 2018' + producer filter
def b02_lantstreet(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    producers = []
    lines = [clean_space(x) for x in soup.get_text("\n").split("\n") if clean_space(x)]
    if "Producer" in lines:
        i = lines.index("Producer") + 2
        while i < len(lines) and lines[i] not in ("Price", "£"):
            producers.append(lines[i])
            i += 1
    producers.sort(key=len, reverse=True)
    rows = []
    for box in soup.select(".product-thumb"):
        a = box.select_one("h4 a")
        if not a:
            continue
        name = clean_space(a.get_text(" "))
        desc = clean_space(box.select_one(".caption p").get_text(" ")) if box.select_one(".caption p") else ""
        m = re.search(r"£\s*([\d,]+\.\d{2})", box.get_text(" "))
        price = float(m.group(1).replace(",", "")) if m else None
        prod = next((p for p in producers if _n(name).startswith(_n(p))), None)
        if prod and re.search(r"(?i)distiller|drinks company", prod):
            continue
        if _is_not_wine(name) or re.search(r"(?i)\bgin\b|whisky|vodka", name + " " + desc):
            continue
        if re.search(r"(?i)half bottle|37\.5\s?cl|375\s?ml", name):
            continue
        wine = _tidy(name[len(prod):]) if prod else name
        if prod and prod.lower().startswith("champagne ") and not wine.lower().startswith("champagne"):
            wine = "Champagne " + wine
        sec = "Dolci" if re.search(r"(?i)\bport\b|eiswein|auslese|monbazillac|vin santo", name) else _section_from_words(name)
        rows.append(_shop_row(venue_id, sec, _strip_vintage(wine) or name, prod, f"{name} | {price}", price, name))
    return rows


# --- Frederick's (HTML wine list): '<em>APPELLATION</em> CUVÉE Producer 2022 £95'
def b02_fredericks(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for ct in soup.select("div.content-type"):
        h = ct.find("h2")
        head = clean_space(h.get_text(" ")) if h else ""
        if re.search(r"(?i)glass|dessert|port", head):
            continue
        sec = head
        champ = bool(re.search(r"(?i)champagne|sparkling", head))
        sub = ""
        for p in ct.select("div.bottle p"):
            txt = clean_space(p.get_text(" "))
            em = p.find("em")
            st = p.find("strong")
            if em and not st:
                sub = clean_space(em.get_text(" "))
                continue
            if not st or not em:
                continue
            if re.search(r"(?i)half|magnum|large", sub):
                continue
            m = re.search(r"£\s*([\d,]+(?:\.\d{2})?)", st.get_text(" "))
            if not m:
                continue
            price = float(m.group(1).replace(",", ""))
            emt = _tidy(em.get_text(" "))
            body = txt
            body = re.sub(r"^\d{2,4}\s*", "", body)
            body = body.replace(clean_space(st.get_text(" ")), " ")
            body = re.sub(r"(?i)by the glass \(\d+ml\) £[\d.]+", " ", body)
            body = re.sub(r"\d+(?:\.\d)?%", " ", body)
            rest = _tidy(body.replace(emt, " ", 1).replace("*", " "))
            if re.search(r"(?i)\b(?:magnum|1\.5\s?l|375\s?ml|half)\b", rest):
                continue
            vin_src = rest
            rest_nv = _strip_vintage(rest)
            if champ or re.match(r"(?i)(?:ch\.|chateau|château|domaine|dom\.)\s", emt):
                prod, wine = emt.title() if emt.isupper() else emt, rest_nv
                if not champ:
                    wine = emt + " " + rest_nv
            else:
                # producer = the mixed-case words (not geography) after the upper-case cuvée
                toks = rest_nv.split()
                mixed = []
                for i, tok in enumerate(toks):
                    if re.search(r"[a-zà-ÿ]", tok):
                        mixed = toks[i:]
                        upper = toks[:i]
                        break
                else:
                    upper = toks
                cand = " ".join(mixed)
                while mixed and (_is_geo(mixed[-1]) or _is_geo(" ".join(mixed[-2:]))):
                    mixed = mixed[:-2] if _is_geo(" ".join(mixed[-2:])) and len(mixed) >= 2 else mixed[:-1]
                    cand = " ".join(mixed)
                cand = _tidy(cand)
                prod = cand if cand and not _is_geo(cand) and len(cand) > 2 else None
                wine = _tidy(emt + " " + " ".join(upper))
            rows.append(_shop_row(venue_id, sec, wine, prod, txt, price, vin_src))
    return rows


# ==========================================================================
# 2. Restaurant PDFs: one configurable line parser
# ==========================================================================
ZW = re.compile(r"[\u200b\u200c\u200d\ufeff\u00ad\x00-\x08\x0b-\x1f\x7f]")
PRICE_END = re.compile(r"(?:£\s*)?(\d{1,2},\d{3}|\d{1,5})(?:\.\d{1,2})?\s*$")
VINT_TOK = re.compile(rf"(?<![\d/])(?:{YEAR}(?:\s*/\s*(?:{YEAR}|\d{{2}}))?)(?![\d/])|(?<![A-Za-z])(?:N\.?\s?V|M\.?\s?V)(?![A-Za-z])\.?", re.I)

# Section headings: (regex on the collapsed heading, section name or None = skip what follows)
SECTIONS = [
    (r"by the glass|by glass|glasses|\bglass\b|125\s?ml|175\s?ml|coravin|carafe|pichet|on tap|tap wine", None),
    (r"half bottle|halves|half\b|37\.?5\s?cl|375\s?ml|\bdemi\b(?![- ]sec)", None),
    (r"magnum|large format|larger format|other formats|big bottles|double magnum|jeroboam|1\.5\s?l|150\s?cl", None),
    (r"\bsake\b|\bsaké\b|nihonshu|junmai|ginjo|beer|\bcider|spirit|cocktail|whisk|gin\b|vodka|rum\b|tequila|mezcal|cognac|armagnac|"
     r"brandy|liqueur|digestif|aperitif|aperitivo|vermouth|soft drinks?|non[- ]?alcoholic|alcohol[- ]free|low (?:&|and) no|"
     r"zero|mocktail|juice|water|coffee|\btea\b|tisane|shochu|baijiu|umeshu", None),
    (r"fortified|\bport\b|sherry|madeira|marsala|\bjerez\b", "FORTIFIED"),
    (r"champagne|sparkling|fizz|bubbles|cr[eé]mant|cava\b|prosecco|franciacorta|pet[ -]?nat", "Sparkling"),
    (r"ros[eé]\b|ros[eé]s\b|rosado|rosato|pink", "Rosé"),
    (r"orange|skin contact|\bamber\b|macerat", "Orange"),
    (r"sweet|dessert|pudding|sticki", "Sweet"),
    (r"white", "White"),
    (r"\bred\b|reds\b", "Red"),
]
SECTIONS = [(re.compile(rx, re.I), name) for rx, name in SECTIONS]


def _collapse(line: str) -> str:
    """'C H A M PAG N E' -> 'CHAMPAGNE' (letter-spaced headings)."""
    t = line.strip()
    toks = t.split()
    if len(toks) >= 3 and sum(len(x) <= 2 for x in toks) >= 0.6 * len(toks):
        return re.sub(r"\s+", "", t)
    return t


def _heading(line: str, extra=()):
    """(matched, section-or-None) for a heading line."""
    c = _collapse(line)
    for rx, name in list(extra) + SECTIONS:
        if rx.search(c) or rx.search(line):
            return True, name
    return False, None


def _clean_line(line: str) -> str:
    line = ZW.sub("", line).replace("\t", "    ").replace("\xa0", " ")
    # '2 0 20' / '2 02 3' (letter-spaced vintages) -> '2020'
    line = re.sub(r"(?<!\d)(1|2)\s(\d)\s?(\d)\s?(\d)(?!\d)|(?<!\d)(1|2)(\d)\s(\d)\s?(\d)(?!\d)|(?<!\d)(1|2)(\d)(\d)\s(\d)(?!\d)",
                  lambda m: "".join(g for g in m.groups() if g), line) if re.match(r"\s*[12]\s?\d\s?\d\s?\d\s", line) else line
    return line.rstrip()


def _split_vintage(body: str):
    """Pull the vintage (or NV) out of a wine line: (vintage, body without it)."""
    vint = None
    m = None
    for m in VINT_TOK.finditer(body):
        pass
    if m:
        tok = m.group(0)
        y = YEAR_RX.search(tok)
        vint = int(y.group(0)) if y else None
        body = body[:m.start()] + " " + body[m.end():]
    return vint, body


def _parts(body: str, sep: str) -> list[str]:
    if sep == "dash":
        ps = re.split(r"\s+[-–—]\s+|\s{2,}", body)
    elif sep == "pipe":
        ps = re.split(r"\s*\|\s*|\s{2,}", body)
    else:
        ps = re.split(r"\s*,\s*|\s{2,}|\s+[–—]\s+", body)
    return [x for x in (_tidy(p) for p in ps) if x]


BROAD = re.compile(
    r"(?i)^(?:france|italy|spain|portugal|germany|austria|england|uk|wales|greece|hungary|slovenia|croatia|georgia|"
    r"lebanon|usa|new zealand|australia|south africa|sa|argentina|chile|uruguay|canada|switzerland|israel|japan|"
    r"cyprus|burgundy|bordeaux|loire(?: valley)?|rh[oô]ne(?: valley)?|alsace|jura|savoie|languedoc|roussillon|provence|"
    r"piedmont|piemonte|tuscany|toscana|veneto|sicily|sicilia|sardinia|campania|puglia|abruzzo|marche|umbria|"
    r"friuli(?:[- ]venezia[- ]giulia)?|alto adige|trentino(?:[- ]alto adige)?|lombardy|emilia[- ]romagna|"
    r"california|oregon|washington|mosel|kent|sussex|hampshire|western cape|catalonia|catalunya|galicia|"
    r"south australia|victoria|marlborough|central otago|(?:[a-z]+,\s*)?(?:france|italy|spain|england|usa|portugal))$")


def _pick_producer(parts: list[str], mode: str):
    """(wine, producer) from the parts of a line; country/broad-region parts are dropped from the wine."""
    keep = [p for p in parts if not BROAD.match(p)] or parts
    ps = [p for p in keep if not _is_geo(p)]
    if not ps:
        return ", ".join(keep), None
    if len(ps) == 1:
        if re.match(r"(?i)(?:ch[aâ]teau|ch\.)\s", ps[0]):
            return ", ".join(keep), ps[0]
        if len(keep) > 1 and not BAD_PROD.search(ps[0]) and (mode != "first" or keep[0] is ps[0] or PROD_WORDS.search(ps[0])):
            return ", ".join(p for p in keep if p is not ps[0]), ps[0]     # 'Meursault - Domaine Michelot'
        return ", ".join(keep), None
    if mode == "first":
        i = 0
    elif mode == "last":
        i = len(ps) - 1
    elif mode == "second":
        i = 1
    else:   # auto: a part with producer words, else the last one
        i = next((j for j in [len(ps) - 1] + list(range(len(ps) - 1)) if PROD_WORDS.search(ps[j])), len(ps) - 1)
    if BAD_PROD.search(ps[i]):
        alt = [j for j in range(len(ps)) if j != i and not BAD_PROD.search(ps[j])]
        alt.sort(key=lambda j: (not PROD_WORDS.search(ps[j]), j != 0))
        if alt:
            i = alt[0]
        else:
            return ", ".join(keep), None
    prod = ps[i]
    wine = ", ".join(p for p in keep if p is not prod)
    if BAD_PROD.search(wine) and re.match(r"(?i)ch[aâ]teau\s", prod):
        wine = prod + ", " + wine           # 'Château Palmer, 3rd Growth'
    return wine, prod


BAD_PROD = re.compile(
    r"(?i)^(?:\d\w{0,3}|1er|premier|grand|deuxi[eè]me|second|troisi[eè]me|quatri[eè]me|cinqui[eè]me)?\s*"
    r"(?:(?:grand )?cru(?: class[eé])?|growth|grand cru class[eé])$|\bcru class[eé]\b|^\d\w{1,3} wine of|"
    r"^(?:extra |ultra )?brut(?: nature| r[eé]serve)?$|^brut |^(?:pas |non )?dos[eé]$|^(?:white|red|ros[eé]|blanc|rouge|"
    r"bianco|rosso|blanc de (?:blancs|noirs)|demi[- ]sec|sec|doux|dry|off[- ]dry|vintage|reserva|riserva|"
    r"gran reserva|crianza|magnum|organic|biodynamic|natural)$|^\(.*\)$")


SEC_MAP = {"Sparkling": "Sparkling", "White": "White", "Red": "Red", "Rosé": "Rosé", "Orange": "Orange",
           "Sweet": "Sweet", "FORTIFIED": "Fortified"}


def _line_pdf(venue_id: str, raw: bytes | str, cfg: dict) -> list[WineRow]:
    """Generic line parser for London PDF lists.

    cfg keys: mode (first|last|second|auto|heading), sep (comma|dash|pipe), bin (regex of a leading bin number),
    skip_fortified, keep_formats (tuple of format_ml kept, default 750 only), start/stop (regex: only read
    between), extra_sections [(regex, name)], prod_heading (regex: line is a producer heading),
    min_price, max_price, wrap (join a price-less line to the next priced line), price_rx.
    """
    text = raw if isinstance(raw, str) else pdf_to_text(raw)
    lines = [_clean_line(x) for x in text.splitlines()]
    if cfg.get("merge", True):
        # 'Gosset - Grande Rosé' / '      N.V. 195': a price line without words belongs to the line above
        out = []
        for x in lines:
            xs = x.strip()
            if out and out[-1].strip() and re.fullmatch(r"(?:(?:N\.?\s?V\.?|M\.?\s?V\.?|\d{4})\s+)?£?\s*[\d,]+(?:\.\d{1,2})?", xs, re.I) \
                    and not PRICE_END.search(out[-1].strip()) and re.search(r"[A-Za-z]{3}", out[-1]):
                out[-1] = out[-1].rstrip() + "   " + xs
            else:
                out.append(x)
        lines = out
    extra = [(re.compile(a, re.I), b) for a, b in cfg.get("extra_sections", [])]
    keep_formats = cfg.get("keep_formats", (750,))
    price_rx = re.compile(cfg["price_rx"]) if cfg.get("price_rx") else PRICE_END
    bin_rx = re.compile(cfg["bin"]) if cfg.get("bin") else None
    start = re.compile(cfg["start"], re.I) if cfg.get("start") else None
    stop = re.compile(cfg["stop"], re.I) if cfg.get("stop") else None
    prod_head = re.compile(cfg["prod_heading"]) if cfg.get("prod_heading") else None
    noise = re.compile(cfg.get("noise", r"(?i)service charge|prices? (?:are )?inclusive|include[sd]? vat|vintages? may|"
                                        r"allerg|please|subject to|discretionary|^\s*\d{1,3}\s*$|page \d"))
    section, skip, heading_prod, pending, appel = cfg.get("section0", "Wine"), False, None, "", None
    on = start is None
    rows: list[WineRow] = []
    seen: set = set()
    for line in lines:
        st = line.strip()
        if not st:
            pending = ""
            if cfg.get("blank_reset"):
                heading_prod = None
            continue
        if not on:
            if start.search(_collapse(st)) or start.search(st):
                on = True
            else:
                continue
        if stop and (stop.search(_collapse(st)) or stop.search(st)):
            break
        if noise.search(st):
            pending = ""
            continue
        if cfg.get("head_ignore") and re.search(cfg["head_ignore"], st):
            continue
        if cfg.get("split_year"):       # 'Château Minuty, 202     5' -> '2025'
            st = re.sub(r"\b(19[5-9]|20[0-2])\s+(\d)(?=\s|,|$)", r"\1\2", st)
        m = price_rx.search(st)
        body = st[:m.start()] if m else st
        if m and bin_rx:
            body = bin_rx.sub("", body, count=1)
        has_text = re.search(r"[A-Za-zÀ-ÿ]{3}", body)
        if not m or not has_text:
            if not m:
                hit, name = _heading(st, extra)
                if hit and name == "Sparkling" and section in ("White", "Red", "Rosé", "Orange") and \
                        re.fullmatch(r"(?i)champagne|champagne\s*\(?(?:red|white|rouge|blanc)\)?", _collapse(st)):
                    hit = False          # 'CHAMPAGNE' as a region heading (Coteaux Champenois) inside still wines
                if hit and len(_collapse(st)) < 70 and not re.search(r"\d{4}", st) and len(re.findall(r"[A-Za-zÀ-ÿ']+", _collapse(st))) <= cfg.get("head_words", 7):
                    section, skip, heading_prod, pending, appel = (name or st), name is None, None, "", None
                    if cfg.get("debug"):
                        print("HEAD", repr(st[:60]), "->", name)
                    if name == "FORTIFIED" and cfg.get("skip_fortified", True):
                        skip = True
                    continue
                if cfg.get("appel") and len(st) < 60 and st.upper() == st and _is_geo(_collapse(st)):
                    appel = None
                    continue
                if cfg.get("appel") and len(st) < 60 and st.upper() == st and re.search(r"[A-Z]{3}", st) \
                        and not re.search(r"\d", st):
                    appel = _tidy(_collapse(st) if " " not in _collapse(st) else st).title()
                    continue
                if prod_head and prod_head.search(st) and len(st) < 70 and not _is_geo(st) and \
                        not re.search(r"(?i)\bcru\b|\bwines?\b$|region|appellation|vintage|bottle|^page\b", st):
                    heading_prod = _tidy(st.title() if st.isupper() else st)
                    pending = ""
                    continue
                if cfg.get("wrap"):
                    pending = (pending + " " + st).strip() if len(pending) < 150 else st
            continue
        if skip:
            pending = ""
            continue
        price = float(m.group(1).replace(",", ""))
        if price < cfg.get("min_price", 20) or price > cfg.get("max_price", 30000):
            pending = ""
            continue
        if cfg.get("cut_pipe") and "|" in body:
            body = body.split("|")[0]
        if cfg.get("drop_col1"):
            mc = re.match(r"^\s*\S.*?\s{2,}(?=\S)", body)
            if mc and len(mc.group(0).strip()) <= 28:
                body = body[mc.end():]
        if cfg.get("cut_rx"):
            body = re.sub(cfg["cut_rx"], " ", body)
        if cfg.get("drop_col_last"):
            mc = re.search(r"\S\s{3,}([^\d\s][^\d]{1,40}?)\s*$", body.rstrip())
            if mc and "," in body[:mc.start(1)]:
                body = body[:mc.start(1)]
        if cfg.get("strip_num"):
            body = re.sub(r"\s+£?\d{1,3}(?:\.\d{1,2})?\s*(?:/\s*)?$", " ", body.rstrip())
            body = re.sub(r"\s+£?\d{1,3}(?:\.\d{1,2})?\s*$", " ", body.rstrip()) if cfg["strip_num"] > 1 else body
        full = (pending + " " + body).strip() if cfg.get("wrap") and pending else body
        pending = ""
        if re.search(r"(?i)by the glass|\bglass\b|coravin|125\s?ml|175\s?ml|alcohol[- ]free|non[- ]alcoholic|"
                     r"\b0\.0\s?%|de-?alcoholi[sz]ed|\bsake\b|\bport\b|sherry|madeira", full):
            continue
        fmt = _fmt(full)
        if re.search(r"(?i)\bhalf\b", full):
            fmt = 375
        if fmt not in keep_formats:
            continue
        full = re.sub(r"(?i)\(?\b(?:magnum|half bottle|\d{3,4}\s?ml|\d{2,3}\s?cl|1\.5\s?l)\b\)?", " ", full)
        vint, body2 = _split_vintage(full)
        body2 = re.sub(r"\s\((?:[a-z]{1,2}|v|vg|o|b|n)\)", " ", body2)
        parts = _parts(body2, cfg.get("sep", "comma"))
        if not parts:
            continue
        mode = cfg.get("modes", {}).get(SEC_MAP.get(section, section), cfg.get("mode", "auto"))
        if mode == "heading":
            wine, producer = ", ".join(p for p in parts if not BROAD.match(p)) or ", ".join(parts), heading_prod
        elif mode.startswith("heading_or_"):
            if heading_prod:
                wine, producer = ", ".join(p for p in parts if not BROAD.match(p)) or ", ".join(parts), heading_prod
            else:
                wine, producer = _pick_producer(parts, mode[len("heading_or_"):])
        else:
            wine, producer = _pick_producer(parts, mode)
        if appel and SEC_MAP.get(section, section) in cfg.get("appel_prod", ()):
            if not producer or len(parts) == 1:
                wine, producer = ", ".join(parts), appel
            elif _n(producer) != _n(appel):
                wine, producer = ", ".join(parts), appel
        elif appel and cfg.get("appel"):
            if not producer and PROD_WORDS.search(wine) and len(parts) == 1:
                wine, producer = appel, wine
            elif re.match(r"(?i)(?:1er|premier|grand) cru\b|[\"“‘']", wine) or not producer and len(parts) == 1:
                wine = appel + " " + wine
        if cfg.get("fix"):
            wine, producer = cfg["fix"](wine, producer, parts)
        wine = _tidy(wine)
        if not wine or len(wine) < 2:
            continue
        if producer and "," in producer:
            pp = [x for x in (_tidy(y) for y in producer.split(",")) if x and not BROAD.match(x) and not _is_geo(x)]
            producer = ", ".join(pp) or None
        sec = SEC_MAP.get(section, section)
        key = (_n(wine), _n(producer or ""), vint, price)
        if key in seen:
            continue                     # the same bottle printed in two sections
        seen.add(key)
        r = _row(venue_id, sec, wine, _tidy(producer) or None, st, price=price, vintage_src="")
        r.vintage = vint
        r.format_ml = fmt
        rows.append(r)
    return rows


def _cfg(**cfg):
    def fn(venue_id: str, raw: bytes) -> list[WineRow]:
        return _line_pdf(venue_id, raw, cfg)
    return fn


# ==========================================================================
# 3. Per-venue configurations of the PDF line parser
# ==========================================================================
MIXED_HEAD = r"^(?=.*[a-z])[A-ZÀ-Ý][^\d£]{2,45}$"      # 'Domaine Coche-Dury' (producer heading, mixed case)

# Corinthia, The Garden: '2018 Pouilly-Fumé ‘Silex’  470' under 'Domaine Didier Dagueneau' headings;
# champagne 'NV House, ‘Cuvée’, Brut  [glass]  bottle'. Magnum format pages at the end skipped.
b02_garden = _cfg(mode="heading_or_last", modes={"Sparkling": "heading_or_first"}, appel=True, strip_num=1,
                  blank_reset=True, prod_heading=MIXED_HEAD, stop=r"^MAGNUM FORMAT")
# CUT at 45 Park Lane: 'Producer, Cuvée, Appellation   2020   360' under appellation headings.
b02_cut = _cfg(mode="first", start=r"^CHAMPAGNE$", stop=r"^HALF BOTTLES")
# Berners Tavern: champagne 'House, Cuvée  NV  139'; still wines '"Cuvée", Producer  2022  145' under
# appellation headings (MEURSAULT); half bottles at the end.
b02_berners = _cfg(mode="last", modes={"Sparkling": "first"}, appel=True, start=r"^\s*CHAMPAGNE\s*$",
                   stop=r"^HALF BOTTLES")
# Amazónico: '2025 Wine, Cuvée, Producer  £95'; champagne 'NV House, Cuvée  £120'.
b02_amazonico = _cfg(mode="last", modes={"Sparkling": "first"}, start=r"^Champagne & Sparkling")

# Kerridge's Bar & Grill: 'NV  House | ‘Cuvée’ | Brut  150', still 'YYYY  Wine ‘Cuvée’ | Producer | Region  95'.
b02_kerridges = _cfg(sep="pipe", mode="second", modes={"Sparkling": "first"}, start=r"^\s*SPARKLING\s+WINES\s*$",
                     stop=r"^\s*NON ALCOHOLIC")
# Holborn Dining Room: champagne under house headings ('PIERRE GIMONNET ET FILS' / 'NV  Cuvée  170'),
# still wines '2018  Wine, Producer  110'.
b02_holborn = _cfg(mode="last", appel=True, appel_prod=("Sparkling",), start=r"^\s*Sparkling\s*$",
                   stop=r"^\s*Half Bottles & Magnums")
# City Social: 'Region   Producer, Cuvée, Brut   NV   165' (champagne) / 'Appellation   Wine, Producer  2020  95'.
b02_citysocial = _cfg(mode="last", modes={"Sparkling": "first"}, drop_col1=True, start=r"^NON-VINTAGE$",
                     section0="Sparkling")

# Sexy Fish: 'Appellation - Cuvée - Producer  2022  165'; champagne 'House - Cuvée  N.V.  154'
# (vintage/price sometimes on the next line); sake, spirits, magnums skipped.
b02_sexyfish = _cfg(sep="dash", mode="last", modes={"Sparkling": "first"}, section0="Sparkling")

# 34 Mayfair: 'Wine - Cuvée - Producer - Region   2021   145'; champagne 'House - Cuvée  N.V.  108';
# half bottles and magnums (headed 'WHITE HALF', 'RED MAGNUM') skipped, duplicates between sections dropped.
b02_34mayfair = _cfg(sep="dash", mode="last", modes={"Sparkling": "first"})

# Medlar: '2022  Sancerre, Grande Côte, François Cotat  190' (region sometimes last); champagne 'NV House, Cuvée'.
b02_medlar = _cfg(mode="last", modes={"Sparkling": "first"}, start=r"^CHAMPAGNE\b")
# Orrery: '2020  Louis Pommery, Blanc de Blancs  139' (champagne) / '2016  Cuvée, Producer  92' (still wines).
b02_orrery = _cfg(mode="last", modes={"Sparkling": "first"}, start=r"^non vintage", section0="Sparkling", min_price=40)
# Scott's Mayfair: 'Wine, Producer   Region   2023   640'; champagne 'House Cuvée, Brut   N.V.   108'.
b02_scotts = _cfg(mode="last", modes={"Sparkling": "first"}, start=r"^\s*C\s?H\s?A\s?M\s?P\s?A\s?G\s?N\s?E\s*&",
                  stop=r"D\s?E\s?S\s?S\s?E\s?R\s?T\s*&", extra_sections=[(r"DOMAINELEFLAIVE", "White")])

# J. Sheekey: '2023  Meursault - Les Clous - Alex Moreau (o)  285'; champagne 'N.V.  House - Cuvée  [glass]  bottle'.
b02_sheekey = _cfg(sep="dash", mode="last", modes={"Sparkling": "first"}, strip_num=1,
                   start=r"C\s?H\s?A\s?M\s?P\s?A\s?G\s?N\s?E\s*&", stop=r"^\s*WINES BY THE GLASS")
# Lilibet's: 'Wine ‘Cuvée’, Producer | 2021   750' followed by description lines; glass pages at the end.
b02_lilibets = _cfg(mode="auto", modes={"Sparkling": "first"}, start=r"^\s*•\s+WHITE\s*•\s*$")


def _westerns_fix(wine, producer, parts):
    """'CHARDONNAY, NO CONTROL ‘LES CROSSES’ AUVERGNE' -> wine 'Chardonnay ‘Les Crosses’ Auvergne', producer 'No Control'."""
    body = ", ".join(parts)
    m = re.match(r"^(?P<g>[^,]+),\s*(?P<p>[^‘'’]+?)\s*(?P<c>[‘'].+[’'])\s*(?P<r>.*)$", body)
    if not m:
        m2 = re.match(r"^(?P<g>[^,]+),\s*(?P<p>.+)$", body)
        if not m2:
            return wine.title(), None
        return m2.group("g").title(), m2.group("p").title()
    w = f"{m.group('g').title()} {m.group('c').title()} {m.group('r').title()}"
    return w, m.group("p").title()


# Westerns Laundry ('sample' list, all capitals): '2023  GRAPE, PRODUCER ‘CUVÉE’ REGION  125'; beer and cider skipped.
b02_westerns = _cfg(mode="last", fix=_westerns_fix, keep_formats=(750, 500, 375))

# Maison François: '2024  Saumur Champigny La Paterne, Antoine Sanzay  130' in a two-column page with prose
# (headings limited to short lines so the prose does not change the section).
b02_maisonfrancois = _cfg(mode="auto", head_words=3, start=r"^\s*Sparkling Wines\s*$")
# Langan's Brasserie: 'Wine - Cuvée - Producer - Region   2020   98'; champagne 'House - Cuvée   Nv   135'.
b02_langans = _cfg(sep="dash", mode="last", modes={"Sparkling": "first"}, start=r"^\s*English Sparkling\s*$")
# Brawn: '2023  Producer, Cuvée, Region, Grape(s)  80' (the PDF is renamed every month: rediscovered from the menus page).
b02_brawn = _cfg(mode="first", stop=r"^\s*Glass\s+Bottle\s*$")

# The Pig & Butcher: '2024  Appellation, Cuvée, Producer | Grape  83'; glass, Coravin, magnums and cider skipped.
b02_pigbutcher = _cfg(mode="auto", cut_pipe=True, start=r"^\s*CHAMPAGNE\s*$",
                      extra_sections=[(r"^\s*(?:non )?vintage (?:white|ros[eé])\s*$", "Sparkling")])
# Fenchurch: '496 Saint-Aubin En Vesveau, Philippe le Hardi, 2022  £135.00' (bin number first).
b02_fenchurch = _cfg(mode="auto", bin=r"^\s*\d{2,4}\s+", start=r"^\s*SPARKLING WINES\s*$")
# IGNI: '2022 Domaine Hubert & Olivier Lamy, Bourgogne Les Chataigners  175'.
b02_igni = _cfg(mode="first", start=r"^CHAMPAGNESELECTION")

# Bentley's: '543. N.V. Arras Rosé – Tasmania, Australia  98.0' (bin with a dot, en dash before the region).
b02_bentleys = _cfg(mode="auto", bin=r"^\s*\d{2,4}\.\s+", section0="Sparkling", cut_rx=r"\s*–[^–]*?(?=\s+(?:\d+(?:\.\d+)?\s*cl\b\s*)?(?:\d[\d.,]*)?\s*$)",
                    start=r"^\s*S\s?P\s?A\s?R\s?K\s?L\s?I\s?N\s?G\s+A\s?R\s?O\s?U\s?N\s?D")
# Corrigan's Mayfair: '950  2023  Montagny 1er Cru Les Coères, Domaine Feuillat-Juillot  Côte Chalonnaise  110'.
b02_corrigans = _cfg(mode="auto", bin=r"^\s*\d{2,4}\s+", drop_col_last=True)
# Chapter One: '2007  Pouilly-Fuissé Premiere Cru, 2023, Sur La Roche, Gilles Guerrin ... £108.00' (bin first).
b02_chapterone = _cfg(mode="auto", modes={"Sparkling": "first"}, bin=r"^\s*\d{2,4}\s+")
# The Lorne: '2023  Wine, Producer   Region   115'.
b02_lorne = _cfg(mode="last", modes={"Sparkling": "first"}, drop_col_last=True, head_ignore=r"(?i)^\s*wine list\b")

# Dante Mayfair (Claridge's): 'Wine, Producer, 2021   500' under country/region headings; bottle list starts after the
# by-the-glass pages; trailing 'Magnum' lines and region names must not end a section.
b02_dante = _cfg(mode="last", modes={"Sparkling": "first"}, split_year=True, start=r"^\s*CHAMPAGNE\s*$",
                 head_ignore=r"^\s*(?:Magnum\b.*|ELGIN)$", stop=r"^\s*LARGE FORMAT")

# Franco's: '2018  Timorasso Costa Del Vento, Vigneti Massa (13% ABV)  160'; bottle list after the glass pages.
b02_francos = _cfg(mode="last", modes={"Sparkling": "first"}, start=r"^\s*Champagne\s*$",
                   cut_rx=r"\s*\(\d+(?:[.,]\d+)?\s*%\s*ABV\)")
# Scott's Richmond: 'Producer - Cuvée - Appellation   2023   290'; champagne 'House - Cuvée  N.V.  98'.
b02_scottsrichmond = _cfg(sep="dash", mode="first", start=r"^\s*C\s?H\s?A\s?M\s?P\s?A\s?G\s?N\s?E\s*&")


def _bibi_fix(wine, producer, parts):
    """'Coche-Dury ‘Les Enseignères’ Puligny-Montrachet' -> wine '‘Les Enseignères’ Puligny-Montrachet', producer 'Coche-Dury'."""
    body = ", ".join(parts)
    m = re.match(r"^(?P<p>[^‘'’]{3,}?)\s*(?P<c>[‘'].+[’'])\s*(?P<r>.*)$", body)
    if m and not re.search(r"(?i)^ch[aâ]teau\s", m.group("p")):
        w = re.sub(r"\s+,", ",", f"{m.group('c')} {m.group('r')}").strip(" ,")
        return w, m.group("p").strip(" ,")
    if producer and re.match(r"(?i)(?:domaine|bodegas?|weingut|tenuta|cantina|azienda)\s", wine) and "," not in wine:
        return producer, wine                                   # 'Domaine Matrot Monthélie'
    return wine, producer


# BiBi: '2020  Producer ‘Cuvée’ Region  3600' (producer before the quoted cuvée).
b02_bibi = _cfg(mode="last", modes={"Sparkling": "first"}, fix=_bibi_fix, start=r"^\s*SPARKLING\s*$",
                cut_rx=r"\((?:Base|Disg\.?)\s*[‘'’]\d\d\)")


# ==========================================================================
# Registry
# ==========================================================================
REGION_IMPORTERS = {
    "b02_cavedebruno": b02_cavedebruno,
    "b02_forest": b02_forest,
    "b02_hectors": b02_hectors,
    "b02_vindinista": b02_vindinista,
    "b02_hbb": b02_hbb,
    "b02_provisions": b02_provisions,
    "b02_bedales": b02_bedales,
    "b02_golborne": b02_golborne,
    "b02_coulure": b02_coulure,
    "b02_ladygrapes": b02_ladygrapes,
    "b02_lantstreet": b02_lantstreet,
    "b02_fredericks": b02_fredericks,
    "b02_garden": b02_garden,
    "b02_cut": b02_cut,
    "b02_berners": b02_berners,
    "b02_amazonico": b02_amazonico,
    "b02_kerridges": b02_kerridges,
    "b02_holborn": b02_holborn,
    "b02_citysocial": b02_citysocial,
    "b02_sexyfish": b02_sexyfish,
    "b02_34mayfair": b02_34mayfair,
    "b02_medlar": b02_medlar,
    "b02_orrery": b02_orrery,
    "b02_scotts": b02_scotts,
    "b02_sheekey": b02_sheekey,
    "b02_lilibets": b02_lilibets,
    "b02_westerns": b02_westerns,
    "b02_maisonfrancois": b02_maisonfrancois,
    "b02_langans": b02_langans,
    "b02_brawn": b02_brawn,
    "b02_pigbutcher": b02_pigbutcher,
    "b02_fenchurch": b02_fenchurch,
    "b02_igni": b02_igni,
    "b02_bentleys": b02_bentleys,
    "b02_corrigans": b02_corrigans,
    "b02_chapterone": b02_chapterone,
    "b02_lorne": b02_lorne,
    "b02_dante": b02_dante,
    "b02_francos": b02_francos,
    "b02_scottsrichmond": b02_scottsrichmond,
    "b02_bibi": b02_bibi,
}
REGION_FETCHERS: dict = {}
