"""Importers for Paolo's batch 31 of 30/12/2026: New York venues (USD prices as printed; the sources carry
"currency": "USD"). Sources are in sources_b31.json (ids ``n<census>_<slug>``).

Every importer has the usual signature ``fn(venue_id, raw) -> list[WineRow]`` and is registered in
``REGION_IMPORTERS`` under a ``b31_`` name. Fetchers go through ``shops._get`` (UA, robots.txt checked for every
URL, 401/403/429 -> Blocked) and ``roma._sleep_for`` (>= 1.5 s between requests, or the site's Crawl-delay).

1. City Hive shops (``b31_cityhive``): the shop page embeds its search results as URL-encoded JSON (brand,
   colour, vintage, size, price, stock); 30 products a page with ``limit``/``skip``.
2. Shopify shops: ``region_b01.b01_shopify_fetch`` + a config of ``region_b01._shop_importer``.
3. Restaurant wine lists (PDF / HTML), one importer each.
"""
from __future__ import annotations

import html
import json
import re
from urllib.parse import unquote

import requests

from .model import WineRow
from .producers import guess as guess_producer
from .region_b01 import (IMPORTERS_BAD, TAIL_COUNTRY, _clean_name, _section, _shop_importer, _strip_producer,
                         _tidy, b01_shopify_fetch)
from .roma import ProducerSplitter, _sleep_for
from .shops import _get, _is_not_wine, _pdf_text, _row, _soup
from .textutil import clean_space, find_vintage, parse_price, strip_accents

YEAR = r"(?:19[4-9]\d|20[0-3]\d)"
YEAR_RX = re.compile(rf"(?<![\d$.,])({YEAR})(?![\d%])")


def _n(s: str | None) -> str:
    return strip_accents((s or "").lower())


NOT_WINE_US = re.compile(r"\b(?:gin|rum|whisk(?:e)?y|bourbon|vodka|brandy|cognac|armagnac|calvados|tequila|mezcal|"
                         r"liqueur|spirits?|vermouth|vermut|amaro|amari|aperitivo|aperitif|bitters?|beer|ale|lager|"
                         r"ipa|stout|cider|cidre|perry|sake|soju|shochu|mead|kombucha|juice|soda|seltzer|tonic|water|"
                         r"alcohol.?free|non.?alcoholic|de.?alcoholi[sz]ed|zero.?proof|0[.,]0%|sangria|cocktails?|"
                         r"spritz|hard tea|canned|cans?|bag.?in.?box|box|tetra|gift ?(?:set|card|box|bag)|glass(?:es)?|"
                         r"decanter|corkscrew|opener|t-shirt|tee|hat|hoodie|sweatshirt|tote|candle|chocolate|"
                         r"grappa|eau de vie|pastis|absinthe|baijiu|snacks?|chips|merch|class|tasting|ticket|"
                         r"subscription|club|bundle|pack|case|mixed|sampler|kit|stopper|recorker)\b", re.I)

BAD_BRAND = re.compile(rf"^(?:chateau|château|domaine|bodegas?|tenuta|cantina|weingut|maison|la|le|les|il|el|"
                       rf"the|wine|wines|red|white|rose|winery|estate|vineyards?|champagne|{TAIL_COUNTRY.pattern[34:-6]}"
                       rf"|blood orange|unknown|n/?a|none|various|private label)$", re.I)


def _brand_ok(b: str | None) -> bool:
    b = clean_space(b or "")
    return bool(b) and len(b.rstrip('.')) > 2 and not BAD_BRAND.match(b) and not re.search(IMPORTERS_BAD, _n(b))


BAD_REST = re.compile(r"^(?:&|and\b|et\b|y\b|e\b|de\b|du\b|des\b|di\b|del\b|della\b|la\b|le\b|les\b|von\b|van\b|"
                      r"[A-Z][a-z]?\.?$)", re.I)
NV_RX = re.compile(r"(?<![\w-])(?:nv|n\.v\.?|mv)(?![\w-])", re.I)


def _ok_split(w: str, pr: str | None) -> bool:
    if pr and BAD_BRAND.match(pr.strip()):
        return False
    if not pr or not w.strip() or BAD_REST.match(w.strip()):
        return False
    return not re.search(r"(?:\b(?:de|du|des|di|del|la|le|von|van|and|&)|\b[A-Z][a-z]?\.?)$", pr.strip(), re.I)


def _producer(title: str, brand: str | None, splitter: ProducerSplitter | None, comma: bool = False,
              bad_brand: str | None = None) -> tuple[str, str | None, bool]:
    """(wine, producer, guessed) from a shop title; brand = the shop's brand field (unreliable)."""
    w, pr, g = _producer0(title, brand, splitter, comma, bad_brand)
    return _tidy(w), (_tidy(pr) or None) if pr else None, g


def _producer0(title, brand, splitter, comma, bad_brand):
    t = _tidy(NV_RX.sub(" ", _clean_name(title)))
    if bad_brand and brand and re.search(bad_brand, brand, re.I):
        brand = None
    if comma and "," in t:
        a, b = t.split(",", 1)
        if a.strip() and b.strip() and len(a.split()) <= 6:
            return b, a, False
    g = guess_producer(t)
    if g and brand and _n(brand) in _n(g) and len(g) > len(brand) and _n(t).startswith(_n(g)):
        brand = g
    if _brand_ok(brand):
        w = _strip_producer(t, brand)
        if w != t and _ok_split(w, brand):
            return _tidy(w), brand, False
    g = guess_producer(t)
    if g and _n(t).startswith(_n(g).split(" ")[0]):
        w = _strip_producer(t, g)
        if w != t and _ok_split(w, g):
            return _tidy(w), g, False
    if _brand_ok(brand):
        # brand words at the start of the title ('Valore Chianti', brand 'Il Valore')
        bw = [x for x in _n(brand).split() if len(x) > 2]
        tw = _n(t).split()
        if bw and tw and tw[0] == bw[-1] and len(tw) > 1:
            return _tidy(" ".join(t.split()[1:])), brand, False
    if splitter is not None:
        w, pr, gs = splitter.split(t)
        if pr and _ok_split(w, pr):
            return _tidy(w), pr, gs
    return t, None, False


def _colour_us(*texts: str) -> str:
    s = _section(*texts)
    return {"Sweet & fortified": "Dessert & fortified"}.get(s, s)
# ==========================================================================
# 1. City Hive shops (server-rendered search results: ?type=wine&limit=30&skip=N)
# ==========================================================================
CH_RESULTS = re.compile(r'var results = JSON\.parse\(decodeURIComponent\("([^"]*)"\)\)')
CH_LDJSON = re.compile(r'<script[^>]*ld\+json[^>]*>(.*?)</script>', re.S)
CH_STEP = 30
CH_MAX = 120                 # 3,600 products at most


def _ch_compact(p: dict, hint: str) -> list[dict]:
    out = []
    ap = p.get("additional_properties") or {}
    for m in p.get("merchants") or []:
        for o in m.get("product_options") or []:
            od = o.get("option_display_data") or {}
            props = od.get("properties") or {}
            params = o.get("option_params") or {}
            size = params.get("size") or od.get("size") or p.get("size") or {}
            out.append({
                "id": o.get("option_id") or p.get("id"), "name": od.get("name") or p.get("name"),
                "brands": props.get("brands") or ([ap["brands"]] if ap.get("brands") else []),
                "cat": props.get("product_basic_categories") or p.get("basic_category") or [],
                "type": ap.get("type"), "subtype": ap.get("subtype"), "hint": hint,
                "varietal": props.get("varietal") or ap.get("varietal"),
                "region": props.get("region") or ap.get("region"), "country": props.get("country") or ap.get("country"),
                "vintage": params.get("vintage"), "size": f'{size.get("quantity") or ""} {size.get("measure") or ""}'.strip(),
                "price": o.get("price"), "qty": o.get("quantity"),
            })
    return out


def _ch_ld(x: dict, hint: str) -> dict:
    """Fallback for shops whose page carries only the schema.org list (no colour, size from the description)."""
    desc = html.unescape(x.get("description") or "")
    name = html.unescape(x.get("name") or "")
    buy = re.match(r"Buy (.*?) for \$", desc)
    size = re.search(r"\b(\d{3,4})\s?ml\b|\b(\d(?:\.\d)?)\s?L\b", buy.group(1) if buy else name, re.I)
    vint = re.search(r"\((\d{4})\)", buy.group(1)) if buy else None
    offer = x.get("offers") or {}
    return {
        "id": x.get("productID") or x.get("url"), "name": name,
        "brands": [html.unescape(b.get("name") or "") for b in x.get("brand") or [] if b.get("name")],
        "cat": [], "type": "wine", "subtype": None, "hint": hint, "varietal": None, "region": None, "country": None,
        "vintage": vint.group(1) if vint else None,
        "size": (f"{size.group(1)} ml" if size.group(1) else f"{size.group(2)} L") if size else "",
        "price": offer.get("price"), "qty": 0 if "OutOfStock" in (offer.get("availability") or "") else None,
    }


def b31_cityhive_fetch(list_url: str) -> bytes:
    """Every wine of a City Hive shop (one or more ' | ' shop URLs, e.g. one per colour)."""
    s = requests.Session()
    out, seen = [], set()
    for base in [u.strip() for u in list_url.split(" | ") if u.strip()]:
        sep = "&" if "?" in base else "?"
        hint = (re.search(r"subtype=([^&]+)", base) or [None, ""])[1]
        for i in range(CH_MAX):
            url = f"{base}{sep}limit={CH_STEP}&skip={i * CH_STEP}"
            _sleep_for(url)
            r = _get(url, s)
            r.raise_for_status()
            m = CH_RESULTS.search(r.text)
            if m:
                items = [c for p in json.loads(unquote(m.group(1))).get("products") or [] for c in _ch_compact(p, hint)]
            else:
                items = []
                for j in CH_LDJSON.findall(r.text):
                    try:
                        d = json.loads(j)
                    except ValueError:
                        continue
                    if isinstance(d, dict) and d.get("@type") == "ItemList":
                        items += [_ch_ld(x, hint) for x in d.get("itemListElement") or []]
            new = [c for c in items if c["id"] not in seen]
            if not new:          # end of the list (or a shop that ignores skip)
                break
            for c in new:
                seen.add(c["id"])
                out.append(c)
    if not out:
        raise RuntimeError("City Hive: no products found")
    return json.dumps({"source": list_url, "products": out}, ensure_ascii=False).encode()


CH_COLOURS = [("orange", "Orange"), ("rose", "Rosé"), ("champagne", "Champagne"), ("sparkling", "Sparkling"),
              ("port", "Dessert & fortified"), ("dessert", "Dessert & fortified"), ("sherry", "Dessert & fortified"),
              ("fortified", "Dessert & fortified"), ("red", "Red"), ("white", "White")]


def _ch_section(p: dict) -> str:
    cats = [_n(c) for c in (p.get("cat") or [])] + [_n(x) for x in re.split(r"\s*,\s*", p.get("subtype") or "")]
    cats += [_n(x) for x in re.split(r"\s*,\s*", p.get("hint") or "")]
    for key, name in CH_COLOURS:
        if key in cats:
            if name in ("Red", "White") and re.search(r"sparkling|champagne", " ".join(cats)):
                continue
            return name
    s = _colour_us(p.get("name") or "", " ".join(p.get("varietal") or []) if isinstance(p.get("varietal"), list)
                   else p.get("varietal") or "")
    return s


def _ch_ml(size: str) -> int | None:
    m = re.match(r"([\d.]+)\s*(ml|l|cl|oz)", (size or "").lower())
    if not m:
        return None
    q = float(m.group(1))
    return int(round(q * {"ml": 1, "l": 1000, "cl": 10, "oz": 29.57}[m.group(2)]))


def _cityhive_importer(need_producer: bool = False, skip: str | None = None, formats=(750,), comma: bool = False,
                       bad_brand: str | None = None):
    def imp(venue_id: str, raw: bytes) -> list[WineRow]:
        prods = json.loads(raw)["products"]
        splitter = ProducerSplitter([_clean_name(p["name"] or "") for p in prods])
        rows, seen = [], set()
        for p in prods:
            name = clean_space((p.get("name") or "").replace("&amp;", "&").replace("&#39;", "'"))
            cats = " ".join(p.get("cat") or []) + " " + (p.get("subtype") or "") + " " + (p.get("type") or "")
            if not name or re.search(r"\b(?:mead|sake|cider|spirits?|beer|liqueur|cocktail|seltzer|non.?alcoholic)\b",
                                     cats, re.I):
                continue
            if NOT_WINE_US.search(name) or _is_not_wine(name) or re.search(r"(?i)\bbag fee\b|\bdeposit\b", name) or (skip and re.search(skip, name, re.I)):
                continue
            if p.get("qty") is not None and p["qty"] <= 0:
                continue
            ml = _ch_ml(p.get("size") or "") or _ch_ml_from(name)
            if ml not in formats:
                continue
            price = p.get("price")
            if not price or price < 5:
                continue
            brand = (p.get("brands") or [None])[0]
            wine, producer, guessed = _producer(name, brand, splitter, comma, bad_brand)
            if need_producer and not producer:
                continue
            if not wine:
                continue
            vint = p.get("vintage") or (YEAR_RX.search(name).group(1) if YEAR_RX.search(name) else "")
            varietal = p.get("varietal")
            if isinstance(varietal, list):
                vs = []
                for v in varietal:
                    v = clean_space(re.sub(r'[\[\]"]', " ", v)).strip(", ")
                    for x in re.split(r"\s*,\s*", v):
                        if x and x not in vs and not re.search(r"sparkling|champagne|rouge|blanc$|\bred\b|white|^ros[eé]|"
                                                               r"blend|bordeaux|port|other", x, re.I):
                            vs.append(x)
                varietal = ", ".join(vs)
            key = (_n(wine), _n(producer), vint)
            if key in seen:
                continue
            seen.add(key)
            r = _row(venue_id, _ch_section(p), wine, producer, f"{name} | {brand} | {p.get('subtype')} | {vint} | "
                     f"{p.get('size')} | {price}", price=float(price), vintage_src=str(vint or ""), fmt=ml,
                     region=p.get("region") or None, grapes=varietal or None)
            if guessed:
                r.flags.append("producer_guess")
            rows.append(r)
        return rows
    return imp


def _ch_ml_from(name: str) -> int:
    m = re.search(r"\b(\d{3,4})\s*ml\b|\b(\d(?:\.\d)?)\s*l\b", name, re.I)
    if m:
        return int(m.group(1)) if m.group(1) else int(float(m.group(2)) * 1000)
    return 750


# ==========================================================================
# 2. Shopify shops (region_b01's fetcher and configurable importer)
# ==========================================================================
def _strip_paren_tail(w: str) -> str:
    """'Shiraz (Western Cape, ZA)' -> 'Shiraz'; ', 750ML, Italy' tails."""
    w = re.sub(r"\s*\([^()]*\)\s*$", "", w)
    return _tidy(TAIL_COUNTRY.sub("", w))


SPIRIT_TAGS = (r"\|[^|]*\b(?:whiske?y|liqueur|gin|sake|mezcal|tequila|brandy|herbal spirit|rum|vodka|cider|beer|"
               r"spirits?|liquor|amaro|aperitif|bitters?|soju|shochu|non.?alc\w*|cocktails?|mixers?|accessor\w*|"
               r"seltzer|canned|cans?|grappa|vermouth|merch\w*)\b")

B31_SHOP_CFG = {
    "greenegrape": dict(producer=["vendor", "guess"], bad_vendor=r"greene grape", need=r"\|\s*wine\s*\|",
                        tag_keep=r"^category_",
                        skip=r"category_(?:spirits|vermouth|cider|sake|mixed cocktail)|\bcans?\b"),
    "blackcat": dict(producer=["sep:\\s*,\\s*", "guess"], skip=SPIRIT_TAGS + r"|\bcans?\b|cocktail|dessert/port",
                     name_fn=_strip_paren_tail),
    "drinkplg": dict(producer=["guess"], skip=r"\bsake\b|\bcider\b|spirits?|liquor|soju", name_fn=_strip_paren_tail,
                     title_fn=lambda t: re.split(r",\s*\d{3,4}\s*ml\b", t, flags=re.I)[0] + (
                         " " + YEAR_RX.search(t).group(1) if YEAR_RX.search(t) else "")),
    "depanneur": dict(producer=["sep:\\s+[-–]\\s+", "guess"], skip=r"\bsake\b|\bmagnum\b|1\.5\s?l|vermouth|cider",
                      name_fn=_strip_paren_tail),
    "henrys": dict(producer=["sep:\\s*,\\s*", "guess"], in_stock=True, skip=SPIRIT_TAGS + r"|\bsake\b|\bcider\b"),
    "arthurcantina": dict(producer=["vendor", "guess"], bad_vendor=r"arthur cantina", skip=SPIRIT_TAGS),
}
for _k, _c in B31_SHOP_CFG.items():
    _c["name"] = _k
    _c.setdefault("formats", (750,))
    _c["skip"] = (_c["skip"] + "|" if _c.get("skip") else "") + r"\bstopper|shipping|protection|gift ?card|e-?gift"
    _c["bad_vendor"] = (_c["bad_vendor"] + "|" + IMPORTERS_BAD) if _c.get("bad_vendor") else IMPORTERS_BAD


def _b31_shop(cfg: dict):
    base = _shop_importer(cfg)

    def imp(venue_id: str, raw: bytes) -> list[WineRow]:
        d = json.loads(raw)
        for p in d["products"]:
            tags = p.get("tags") or []
            if isinstance(tags, str):
                tags = [x.strip() for x in tags.split(",")]
            if cfg.get("tag_keep"):
                tags = [t for t in tags if re.search(cfg["tag_keep"], t, re.I)]
            # 'Category_Red' -> 'Category Red' so the colour words are found
            p["tags"] = [re.sub(r"[_:]", " ", t) for t in tags]
            if cfg.get("title_fn"):
                p["title"] = cfg["title_fn"](p.get("title") or "")
        rows = base(venue_id, json.dumps(d).encode())
        for r in rows:      # 'Chambertin' contains 'amber': not an orange wine
            if r.section == "Orange" and re.search(r"hambertin", r.raw, re.I):
                r.section = _section(re.sub(r"\w*hambertin\w*", " ", r.raw, flags=re.I))
        return rows
    imp.__name__ = f"b31_shop_{cfg['name']}"
    return imp


SHOP_IMPORTERS_B31 = {f"b31_shop_{k}": _b31_shop(c) for k, c in B31_SHOP_CFG.items()}


# ==========================================================================
# 3. Restaurant lists
# ==========================================================================
from .region_b04 import GRAPE_RX, PRODUCER_RX, _cap, _engine, _lines, _wineish  # noqa: E402

BIG_SECTIONS = [
    (r"champagne|sparkling|bubbles|cr[eé]mant|p[eé]t.?nat|fizz", "Sparkling"),
    (r"ros[eé]s?\b|rosato|rosado", "Rosé"),
    (r"orange|skin.?contact|amber\b|macerat", "Orange"),
    (r"sweet|dessert|fortified|sticky|stickies|port\b|sherry|madeira", "Sweet"),
    (r"\bwhites?\b|^blancs?$|vins? blancs|bianchi|white wines", "White"),
    (r"\breds?\b|^rouges?$|vins? rouges|rossi\b|red wines", "Red"),
]


def _big_section(s: str) -> str | None:
    t = _n(s.replace(" ", "")) if re.search(r"\b\w \w \w", s) else _n(s)
    for rx, name in BIG_SECTIONS:
        if re.search(rx, t):
            return name
    return None


SIZE_SKIP = re.compile(r"\b(?:375\s?ml|37\.5\s?cl|500\s?ml|half[- ]bottles?|halves|1\.5\s?l|1500\s?ml|magnums?|"
                       r"3\s?l\b|3\.0\s?l|jeroboam|rehoboam|methuselah|salmanazar|balthazar|nebuchadnezzar|"
                       r"double magnum|large formats?|imperial\b|6\s?l\b|large bottles?)", re.I)
GRAPE_WORDS = re.compile(r"\b(?:chardonnay|sauvignon|pinot|riesling|merlot|cabernet|syrah|shiraz|grenache|garnacha|"
                         r"tempranillo|malbec|chenin|viognier|albari[nñ]o|gr[uü]ner|gamay|nebbiolo|sangiovese|"
                         r"zinfandel|primitivo|carmen[eè]re|verdejo|vermentino|gew[uü]rz\w*|assyrtiko|s[eé]millon|"
                         r"menc[ií]a|xinomavro|agiorgitiko|furmint|touriga|blend|pinotage|godello|tannat|aglianico|"
                         r"grillo|fiano|petit verdot|mourv[eè]dre|cinsault|carignan|tibouren|trousseau|poulsard|"
                         r"savagnin|marsanne|roussanne|picpoul|melon|muscadet|aligot[eé]|barbera|dolcetto|lambrusco|"
                         r"corvina|nero d'avola|frappato|nerello|carricante|greco|falanghina|trebbiano|montepulciano|"
                         r"verdicchio|pecorino|friulano|ribolla|schioppettino|refosco|lagrein|teroldego|"
                         r"sylvaner|silvaner|scheurebe|blaufr[aä]nkisch|zweigelt|st\.? laurent|kerner|"
                         r"m[uü]ller|petite sirah|proprietary|red|white|ros[eé]|bordeaux|meritage|semillon|"
                         r"cabernet franc|sparkling|brut|champagne)\b", re.I)


def _el_split(text: str, nxt: str, section: str) -> tuple[str, str | None, str | None]:
    """Electric Lemon -> (wine, producer, region). Lines are 'Appellation|Grape – Producer ‘Cuvée’' (the second line
    holds the region, or the cuvée, or the château) and, for Champagne, 'House ‘Cuvée’ – Style'."""
    text = YEAR_RX.sub(" ", re.sub(r"\bNV\b", " ", text))
    nxt_c = _tidy(YEAR_RX.sub(" ", re.sub(r"\bNV\b|\(1\.5L\)|375mL", " ", nxt)))
    segs = [x.strip(" ,") for x in re.split(r"\s+[–-]\s+|(?<=[a-z])–\s+", clean_space(text)) if x.strip(" ,")]
    region = None
    extra = ""
    if nxt_c:
        if re.match(r"^[‘’']", nxt_c):
            extra = nxt_c
        elif re.match(r"(?i)^(?:ch[aâ]teau|clos|domaine|vieux)\b", nxt_c):
            return _tidy(" ".join(segs)), nxt_c, None
        else:
            region = nxt_c
    champ = section.startswith("Champagne") and region and not GRAPE_WORDS.search(segs[0])
    if len(segs) >= 2 and not champ and not re.search(r"(?:^|\s)[‘’']", segs[0]):
        m = re.match(r"^(.+?)(?:,?\s+([‘’'].*)|(,.*))?$", segs[1])
        prod = m.group(1).strip() if m else segs[1]
        rest = (m.group(2) or m.group(3) or "").strip(" ,") if m else ""
        return _tidy(" ".join([segs[0], rest] + segs[2:] + [extra])), prod, region
    m = re.match(r"^(.+?),?\s+([‘’'].*)$", segs[0]) if segs else None
    if m:
        return _tidy(" ".join([m.group(2)] + segs[1:] + [extra])), m.group(1).strip(" ,"), region
    if len(segs) >= 2:
        return _tidy(" ".join(segs[1:] + [extra])), segs[0], region
    if region and not section.startswith("Champagne"):
        # 'Ruchottes-Chambertin Grand Cru' / 'Armand Rousseau 2021': the second line is the producer
        m = re.match(r"^(.+?),?\s+([‘’'].*)$", region)
        return _tidy(" ".join(segs + [m.group(2) if m else ""])), (m.group(1) if m else region), None
    return _tidy(" ".join(segs + [extra])), None, region


BIN_LINE = re.compile(r"^\s*(\d{4})\s+(.+?)\s+\$?(\d{2,5})\s*$")


def b31_electriclemon(venue_id: str, raw: bytes) -> list[WineRow]:
    """Two-line bins. The page titles ('W H I T E') come out of order, the bin numbers do not: 1xxx Champagne and
    sparkling, 2xxx white, 3xxx rosé, 4xxx red; 0xxx are large formats and 11xx sake (skipped)."""
    rows = []
    for page in _pdf_text(raw, "raw").replace("\u00ad", "").split("\f"):
        lines = [clean_space(x) for x in page.splitlines()]
        heads = [x for x in lines if re.fullmatch(r"(?:[A-ZÀ-Ý] ){2,}[A-ZÀ-Ý]", x)]
        section = None
        for h in heads:
            if re.search(r"SAKE|SPIRIT|COCKTAIL|BEER|B E V E R|S W E E T|G L A S S", h):
                continue
            big = _big_section(h)
            if big:
                section = {"Sparkling": "Champagne & sparkling"}.get(big, big)
                break
        if not section:
            continue
        sub_skip = False
        i = 0
        while i < len(lines):
            s = lines[i]
            i += 1
            m = BIN_LINE.match(s)
            if not m:
                if s and s.upper() == s and len(s) < 40 and not re.search(r"\d", s) and s not in heads:
                    sub_skip = bool(SIZE_SKIP.search(s) or re.search(r"SAKE|SWEET|DESSERT|SPIRIT|VODKA|TEQUILA|MEZCAL"
                                                                    r"|WHISK|COGNAC|REPOSADO|NON-ALCOHOLIC", s))
                continue
            section = {"10": "Champagne & sparkling", "36": "White"}.get(
                m.group(1)[:2], {"2": "White", "3": "Rosé", "4": "Red"}.get(m.group(1)[0]))
            if sub_skip or not section:
                continue
            nxt = lines[i] if i < len(lines) else ""
            if nxt and not BIN_LINE.match(nxt) and nxt not in heads and \
                    not (nxt.upper() == nxt and not re.search(r"\d", nxt)):
                i += 1
            else:
                nxt = ""
            full = f"{m.group(2)} {nxt}"
            if SIZE_SKIP.search(full):
                continue
            vint = YEAR_RX.search(full)
            wine, prod, region = _el_split(m.group(2), nxt, section)
            if not wine:
                continue
            rows.append(_row(venue_id, section, wine, prod, f"{m.group(1)} {full} {m.group(3)}",
                             price=float(m.group(3)), vintage_src=vint.group(1) if vint else "", fmt=750,
                             region=region or None))
    return rows


HEAD_SKIP = re.compile(r"by the glass|\bglass\b|coravin|carafe|half[- ]?bottles?|halves|\b375\s?ml|magnums?|large[- ]formats?|"
                       r"\b1\.5\s?l\b|dessert|sweet|stick|fortified|\bports?\b|sherr|madeira|non[- ]?alc|alcohol[- ]free|"
                       r"zero[- ]proof|beers?\b|lager|\bales?\b|ciders?\b|cocktails?|spirits?|\bgin\b|whisk|vodka|tequila|"
                       r"mezcal|\brum\b|brandy|cognac|armagnac|calvados|liqueurs?|digesti|aperiti|amari|amaro|soft drinks?|"
                       r"mocktails?|\bsak[eé]\b|draught|on tap|vermouth|bourbon|scotch|agave|grappa|eau de vie|"
                       r"alcoholi[sz]ed|inclusive beverages|\bteas?\b", re.I)
HEAD_WORDS = re.compile(r"^(?:red|reds|white|whites|ros[eé]s?|sparkling|champagnes?|orange|magnums?|dessert|sweet|"
                        r"bubbles|skin ?contact|whitewines|redwines|sparklingwines?|ros[eé]wines?|orangewines?|"
                        r"largeformats?|halfbottles?|bytheglass|sparklingwine&ros[eé]|wines)$", re.I)


def _fix_spaced(s: str) -> str:
    """'R ed', 'Spar k ling', 'W H I T E' -> 'Red', 'Sparkling', 'WHITE' (letter-spaced headers)."""
    if re.search(r"\d", s) or len(s) > 60 or not re.search(r"(?:^|\s)[^\s&|\-–]{1,2}(?:\s|$)", s.strip()):
        return s
    c = s.replace(" ", "")
    if HEAD_WORDS.match(_n(c)) or re.fullmatch(r"(?:\S ){3,}\S", s.strip()):
        return c
    return s


PRICE_END = re.compile(r"(?<![\w.])\$?\s?(\d{1,2},\d{3}|\d{2,5})(?:\.00)?\s*$")


def _usd_tail(s: str) -> tuple[str, float | None]:
    m = PRICE_END.search(s)
    if not m:
        return s, None
    tok = m.group(1).replace(",", "")
    body = s[:m.start()].rstrip(" .…·∙•|$\t")
    if re.fullmatch(YEAR, tok) and not re.search(r"\$\s?\d+$", s) and not YEAR_RX.search(body) \
            and not re.search(r"(?i)\b(?:NV|MV|magnum)\s*$", body):
        return s, None                      # a vintage, not a price
    return body, float(tok)


def _vintage_of(body: str) -> tuple[str, int | None]:
    m = None
    for m in YEAR_RX.finditer(body):
        pass
    if m:
        return _tidy(body[:m.start()] + " " + body[m.end():]), int(m.group(1))
    return _tidy(re.sub(r"(?<![\w-])(?:NV|N\.V\.|MV)(?![\w-])", " ", body, flags=re.I)), None


def _lines_engine(vid: str, lines: list[str], parse, *, section: str = "Wine", start: str | None = None,
                  stop: str | None = None, min_price: float = 30, sections=None, skip_heads=HEAD_SKIP,
                  noskip: str | None = None, join_next=None, max_head: int = 50,
                  sticky_skip: bool = False) -> list[WineRow]:
    """One wine per line, price at the end; headers set the section or start a skipped part.
    parse(body, section) -> (wine, producer[, region]) or None."""
    rows, skip, started, head = [], False, start is None, ""
    pending = ""
    seen = set()
    lines = [_fix_spaced(clean_space(x.replace("\t", " "))) for x in lines]
    lines = [x for x in lines if x]
    i = -1
    while i + 1 < len(lines):
        i += 1
        s = lines[i]
        if not started:
            started = bool(re.search(start, s, re.I))
            continue
        if stop and re.search(stop, s, re.I):
            break
        body, price = _usd_tail(s)
        if price is None:
            if len(s) > max_head or re.search(r",\s*$", s) or (s.count(",") >= 2 and len(s) > 40):
                pending = (pending + " " + s).strip() if len(pending) < 200 else s
                continue
            if re.search(r"\d{2,}", s):
                continue
            if len(s) <= max_head and not re.search(r"[a-z]{3,}.*,", s) and \
                    (s.upper() == s or s[:1].isupper() and (_big_section(s) or _big_section(s.replace(" ", ""))) and len(s) <= 40 and
                     not re.search(r"\b[a-z]{4,}\b.*\b[a-z]{4,}\b", s) or
                     s[:1].isupper() and (len(s.split()) <= 3 or s.split()[0].isupper() or
                                                            re.search(r"(?:^|\s)[^\s&|\-–](?:\s|$)", s))):
                pending = ""
                head = s
                c = s.replace(" ", "")
                sec = (sections(s) if sections else None) or _big_section(s) or _big_section(c)
                if (skip_heads.search(s) or skip_heads.search(c)) and not (noskip and re.search(noskip, s, re.I)):
                    skip = True
                    if sec == "Sweet":
                        section = sec
                elif sec:
                    section, skip = sec, False if not sticky_skip else skip
            continue
        if pending and (YEAR_RX.fullmatch(body.strip()) or re.fullmatch(r"(?:NV|MV)?", body.strip()) or
                        len(body.split()) <= 4 and body.strip().upper() == body.strip()):
            body = f"{pending} {body}"
        pending = ""
        if join_next:
            while i + 1 < len(lines) and join_next(lines[i + 1]):
                i += 1
                body = f"{body} {lines[i]}"
        if skip or price < min_price or section == "Sweet":
            continue
        if SIZE_SKIP.search(body):
            continue
        name, vint = _vintage_of(body)
        got = parse(name, section, head) if getattr(parse, "wants_head", False) else parse(name, section)
        if not got:
            continue
        wine, prod = got[0], got[1]
        region = got[2] if len(got) > 2 else None
        if not wine or len(wine) < 2:
            continue
        key = (_n(wine), _n(prod), vint, price)
        if key in seen:
            continue
        seen.add(key)
        rows.append(_row(vid, section, _tidy(wine), _tidy(prod) or None if prod else None, s, price=price,
                         vintage_src=str(vint or ""), fmt=750, region=region))
    return rows


def _text_lines(raw: bytes, layout="raw") -> list[str]:
    return [x for x in _lines(raw, layout)]


def _amb_parse(body: str, section: str):
    """Ambassadors: 'Appellation|Grape, Producer, Cuvée - Region, Country'; sparkling: 'House, Cuvée - Region'."""
    left, _, region = body.partition(" - ")
    parts = [p.strip() for p in left.split(",") if p.strip()]
    if not parts:
        return None
    if section in ("Sparkling", "Champagne") or len(parts) == 1 or \
            re.search(r"\bbrut\b|extra brut|brut nature|non dosé", left, re.I):
        return ", ".join(parts[1:]) or parts[0], parts[0] if len(parts) > 1 else None, region or None
    return ", ".join([parts[0]] + parts[2:]), parts[1], region or None


def b31_ambassadors(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _text_lines(raw)
    # skip the glass and magnum pages: the bottle list starts at the second 'Spar k ling' title
    first = next((i for i, x in enumerate(lines) if clean_space(x) == "Spar k ling"), 0)
    return _lines_engine(venue_id, lines[first:], _amb_parse, min_price=40)


from .region_b04 import COUNTRIES as _B04_COUNTRIES, REGIONS as _B04_REGIONS, _drop_geo  # noqa: E402

HEAD_NOT_WINE = re.compile(r"\b(?:other|blends?|blanc de|ros[eé]|sparkling|champagne|white|red|secrets|varieties|"
                           r"appellat\w*|wines?|skin|orange|magnum|formats?|bottles?|sweet|dessert|france|italy|spain|"
                           r"united states|germany|austria|lebanon|portugal|southern|northern|hemisphere|new world|"
                           r"old world|cellar|reserve list|sommelier|by the|half|large)\b", re.I)


def _head_prefix(head: str, wine: str) -> str:
    """'MEURSAULT' over 'Domaine X, Les Narvaux' -> 'Meursault Les Narvaux'."""
    h = clean_space(head.split("|")[0])
    if not h or HEAD_NOT_WINE.search(h) or " - " in h or len(h) > 40 or re.fullmatch(r"(?i)(?:grand|premier|1er) cru", h) \
            or _n(h) in _B04_COUNTRIES or _n(h) in _B04_REGIONS or _n(h) in _n(wine):
        return wine
    return f"{_cap(h)} {wine}".strip()


def _bs_parse(body: str, section: str, head: str):
    """Bourbon Steak: 'PRODUCER, CUVÉE, (REGION, COUNTRY)' in capitals; the appellation is the sub-title."""
    body = re.sub(r"\s*\((?:\d{2}/\d{2})\)", "", body)
    parts = [p.strip() for p in body.split(",") if p.strip()]
    if not parts:
        return None
    prod = _cap(parts[0])
    rest, region = _drop_geo(parts[1:], keep=0) if len(parts) > 1 else ([], None)
    wine = _cap(", ".join(rest))
    wine = _head_prefix(head, wine) if not section.startswith("Champ") else (wine or "Brut")
    if not wine:
        return None
    return wine, prod, _cap(region) if region else None


_bs_parse.wants_head = True


def b31_bourbonsteak(venue_id: str, raw: bytes) -> list[WineRow]:
    return _lines_engine(venue_id, _text_lines(raw), _bs_parse, min_price=40,
                         start=r"^SECRETS OF THE SOMMELIERS$", max_head=70)


CAPS_TOK = re.compile(r"^(?:[A-ZÀ-ÖØ-Þ0-9'’&().,/\-]+|1ER|D'[A-ZÀ-Þ'’-]*|L'[A-ZÀ-Þ'’-]*)$")
HOUSE_TOK = re.compile(r"^(?:DOMAINE|DOM\.|CH[AÂ]TEAU|MAISON|FAMILLE|WEINGUT|BODEGAS?|TENUTA|CANTINA|CASCINA|PODERE|"
                       r"FATTORIA|AZIENDA|QUINTA|HERDADE|CELLER|CLOS|MAS|CAVE|CAVES|VIGNOBLES?|SCHLOSS|LES|LE|LA)$")


def _caps_block(body: str) -> tuple[list[str], str]:
    toks = body.split()
    k = 0
    while k < len(toks) and CAPS_TOK.match(toks[k]) and not re.fullmatch(r"(?:\d+L|NV|MV)", toks[k]):
        k += 1
    return toks[:k], " ".join(toks[k:])


def _lc_importer(start: str | None = None):
    """La Compagnie des Vins Surnaturels: 'APPELLATION PRODUCER Cuvée – Grapes vintage price', all capitals up to the
    cuvée; producer sub-titles ('MARCEL LAPIERRE') come before their wines."""
    def imp(venue_id: str, raw: bytes) -> list[WineRow]:
        lines = [clean_space(x) for x in _text_lines(raw)]
        blocks, heads = [], set()
        for x in lines:
            body, price = _usd_tail(x)
            if price is None:
                if x and x.upper() == x and not re.search(r"\d", x) and 2 <= len(x.split()) <= 6:
                    heads.add(x)
                continue
            b, _ = _caps_block(_vintage_of(body)[0])
            if b:
                blocks.append(b)
        nexts: dict = {}
        for b in blocks:
            for j in range(1, len(b)):
                nexts.setdefault(" ".join(b[:j]), set()).add(b[j])

        def split(b: list[str]) -> tuple[str, str]:
            s = " ".join(b)
            for h in sorted(heads, key=len, reverse=True):
                if s.endswith(" " + h):
                    return s[:-len(h)].strip(), h
            for j in range(1, len(b)):
                if HOUSE_TOK.match(b[j]) and not (b[j] in ("LES", "LE", "LA") and j + 1 < len(b) and
                                                   HOUSE_TOK.match(b[j + 1])):
                    if b[j] in ("LES", "LE", "LA") and len(nexts.get(" ".join(b[:j]), ())) < 2:
                        continue
                    return " ".join(b[:j]), " ".join(b[j:])
            best = 0
            for j in range(1, len(b)):
                if len(nexts.get(" ".join(b[:j]), ())) >= 2:
                    best = j
            j = best or 1
            return " ".join(b[:j]), " ".join(b[j:])

        def parse(body: str, section: str, head: str):
            b, rest = _caps_block(body)
            if len(b) < 2:
                return None
            if section == "Sparkling" and not re.match(r"(?:CR[EÉ]MANT|VDF|VIN DE|BLANQUETTE|PROSECCO|CAVA|FRANCIACORTA|"
                                                        r"TRENTO|CORPINNAT|LAMBRUSCO)\b", b[0]):
                # Champagne: 'PRODUCER STYLE Cuvée' (no appellation)
                m = re.search(r"\s(?:BRUT(?: NATURE| RÉSERVE| RESERVE)?|EXTRA[- ]BRUT|EXTRA SEC|DEMI[- ]SEC|SEC|DOUX|"
                              r"NON[- ]DOS[EÉ]|ZERO DOSAGE|DOSAGE Z[EÉ]RO)\b.*$", " ".join(b))
                if m and m.start() > 0:
                    return _tidy(f"{_cap(m.group(0).strip())} {rest}"), _cap(" ".join(b)[:m.start()])
            app, prod = split(b)
            rest = re.sub(r"\s*\(\d{1,2}/\d{2}\)", "", rest)
            return _tidy(f"{_cap(app)} {rest}"), _cap(prod)
        parse.wants_head = True

        seen_white = {"w": False}

        def sections(h):
            # 'CHAMPAGNE' heads the Champagne list and, later, the still Coteaux Champenois among the whites
            if re.match(r"(?i)^white wines|^vins blancs", h):
                seen_white["w"] = True
            if re.match(r"(?i)^red wines|^ros[eé]", h):
                seen_white["w"] = False
            if h == "CHAMPAGNE":
                return "White" if seen_white["w"] else "Sparkling"
            return None
        return _lines_engine(venue_id, lines, parse, min_price=35, start=start, max_head=60, sections=sections)
    return imp


b31_lacompagnie = _lc_importer()


def _gatto_parse(body: str, section: str):
    w, _, p = body.partition(" | ")
    p = re.sub(r"(?i)\s+organic$", "", p.strip())
    return _tidy(w), _tidy(p) or None


def b31_gattopardo(venue_id: str, raw: bytes) -> list[WineRow]:
    """Il Gattopardo: 'bin Wine Vintage Producer price'."""
    out = []
    for x in _text_lines(raw):
        x = clean_space(x).replace("*", "")
        m = re.match(rf"^\d{{3,4}}\s+(.+?)\s+((?:{YEAR}|NV|N\.V\.))\s+(.+?)\s+(\d[\d,]*)$", x)
        out.append(f"{m.group(1)} | {m.group(3)} {m.group(2)} {m.group(4)}" if m else re.sub(r"^\d{3,4}\s+", "", x))
    return _lines_engine(venue_id, out, _gatto_parse, min_price=40)


def _saverne_parse(body: str, section: str):
    """Saverne: 'Producer, Style|Grape, "Cuvée," Appellation'."""
    parts = [p.strip(' "“”,') for p in re.split(r",\s*", body.replace('"', "").replace("“", "").replace("”", ""))]
    parts = [p for p in parts if p]
    if len(parts) < 2:
        return None
    return ", ".join(parts[1:]), parts[0]


def b31_saverne(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [re.sub(r"^\d{3,6}\s+", "", clean_space(x)) for x in _text_lines(raw)]
    return _lines_engine(venue_id, lines, _saverne_parse, min_price=40, start=r"^SPARKLING WINE$", section="Sparkling",
                         stop=r"^SPIRITS$|^BY THE GLASS$")


def _badroman_importer(min_price: float = 50, start: str | None = None, stop: str | None = None,
                       section: str = "Wine"):
    def imp(venue_id: str, raw: bytes) -> list[WineRow]:
        last = {"p": None}

        def parse(body: str, section: str):
            b = body.replace("”", "\"").replace("“", "\"")
            m = re.match(r"^([^\",]+?)\s*(?:,\s*|(?=\"))(.*)$", b)
            if b.startswith("\"") and last["p"]:
                return _tidy(b.replace("\"", "")), last["p"]
            if m:
                prod, rest = m.group(1).strip(), m.group(2)
                g = guess_producer(prod)
                if g and _n(prod).startswith(_n(g)) and _n(prod) != _n(g):
                    pass
                elif (GRAPE_RX.match(prod) or re.search(r"(?i)d['’]|\bdi\b|\bdoc\b", prod)) \
                        and last["p"] and len(prod.split()) <= 4:
                    return _tidy(b.replace("\"", "")), last["p"]
                g = guess_producer(prod)
                if g and _n(prod).startswith(_n(g)) and _n(prod) != _n(g):
                    k = len(g.split())
                    last["p"] = g
                    return _tidy(" ".join(prod.split()[k:]) + (", " + rest if rest else "")).replace("\"", ""), g
                last["p"] = prod
                return _tidy(rest.replace("\"", "")), prod
            return _tidy(b.replace("\"", "")), None
        return _lines_engine(venue_id, _text_lines(raw), parse, min_price=min_price, start=start, stop=stop,
                             section=section,
                             sections=lambda h: "White" if re.search(r"(?i)^(?:sauvignon blanc|chardonnay|riesling)$", h)
                             else None)
    return imp


b31_badroman = _badroman_importer()
b31_limusina = _badroman_importer(min_price=40, start=r"^ESPUMOSO$", section="Sparkling", stop=r"^SWEET ?WINE$|^NATURAL WINES MARKED")


CS_SECTIONS = [(r"^SPARKLING$|SPUMANT", "Sparkling"), (r"^BIANCO$|^BIANCHI$|WHITES?$", "White"), (r"^ARANCIA$", "Orange"),
               (r"^ROSATO$|^ROS[EÉ]$", "Rosé"), (r"^ROSSO$|^ROSSI$|REDS?$", "Red"),
               (r"^DOLCE$|^DOLCI$|DESSERT|SWEET", "Sweet")]


def b31_cisiamo(venue_id: str, raw: bytes) -> list[WineRow]:
    """Ci Siamo: 'PRODUCER' line, then 'vintage ∙ wine ∙ cuvée ∙ region ∙ price' lines."""
    lines = [clean_space(x.replace("·", "∙")) for x in _text_lines(raw)]
    rows, section, prod, sub, skip = [], None, None, "", False
    for s in lines:
        if not s:
            continue
        if "∙" not in s:
            t = s.strip("….· ")
            hit = next((n for rx, n in CS_SECTIONS if re.search(rx, t)), None)
            if hit:
                section, prod, skip = hit, None, hit == "Sweet"
            elif HEAD_SKIP.search(t):
                skip, prod = True, None
            elif s.startswith(("…", ".…", "..")):
                sub, prod = _cap(t), None
            elif t.upper() == t and re.search(r"[A-Z]{2}", t) and not re.search(r"\d", t):
                prod = _cap(t)
            continue
        parts = [p.strip() for p in s.split("∙") if p.strip()]
        if not prod or skip or not section or len(parts) < 2 or not re.fullmatch(r"\d{2,5}", parts[-1]):
            continue
        price = float(parts[-1])
        parts = parts[:-1]
        if any(SIZE_SKIP.search(p) or re.search(r"(?i)\b(?:375|500|1500|3000)\s?ml\b|\d(?:\.\d)?\s?l\b", p)
               for p in parts):
            continue
        vint = next((int(p) for p in parts if re.fullmatch(YEAR, p)), None)
        words = [p for p in parts if not re.fullmatch(rf"{YEAR}|nv|NV|mv", p)]
        if not words:
            words = ["Champagne"] if section == "Sparkling" else [sub]
        wine = " ".join(w for w in words)
        wine = re.sub(r"\b([a-zà-ÿ])", lambda m: m.group(1).upper(), wine)
        rows.append(_row(venue_id, section, _tidy(wine), prod, f"{prod} | {s}", price=price,
                         vintage_src=str(vint or ""), fmt=750))
    return rows


def _lamico_parse(body: str, section: str, head: str = ""):
    """L'Amico: 'TYPE, ‘Cuvée’, Producer' (the producer can follow the closing quote)."""
    body = re.sub(r"^\d{3,4}\s+", "", body)
    parts = [p.strip() for p in body.split(",") if p.strip()]
    if len(parts) < 2:
        return None
    if len(parts) == 2 and re.fullmatch(r"[‘'].*[’']", parts[1]) and head and not re.search(r"\d", head):
        # under 'BAROLO': 'BRUNO GIACOSA RISERVA, ‘Asili’'
        prod = re.sub(r"\s+RISERVA$", "", parts[0])
        riserva = " Riserva" if prod != parts[0] else ""
        hp = [clean_space(x) for x in head.split("|") if clean_space(x)]
        h = _cap(hp[1] if len(hp) >= 2 else hp[0])
        return _tidy(f"{h}{riserva} {parts[1]}"), _cap(prod)
    if len(parts) >= 3 and (_n(parts[-1]) in _B04_REGIONS or _n(parts[-1]) in _B04_COUNTRIES or
                            re.search(r"(?i)\b(?:valley|coast|county|veneto|piedmont|tuscany|sicily|"
                                      r"burgundy|bordeaux|champagne|california|oregon)$", parts[-1])):
        parts = parts[:-1]
        m2 = re.match(r"^(.*[’'])\s*(.+)$", parts[-1])
        if m2 and not re.search(r"[’']\s*$", parts[-1]):
            parts = parts[:-1] + [m2.group(1), m2.group(2)]
        elif len(parts) == 2 and len(parts[-1].split()) >= 3:
            g = guess_producer(parts[-1])
            if g and _n(parts[-1]).startswith(_n(g)):
                parts = [parts[0], parts[-1][len(g):].strip(), g]
    last = parts[-1]
    if re.fullmatch(r"[‘'].*[’']", last) and len(parts) >= 3:
        # 'BAROLO, Vietti, ‘Lazzarito’'
        return _tidy(", ".join([_cap(parts[0])] + parts[2:])), parts[1]
    m = re.match(r"^(.*[’'])\s*(.+)$", last)
    if m and not re.search(r"[’']\s*$", last):
        prod, extra = m.group(2), [m.group(1)]
    else:
        prod, extra = last, []
    wine = ", ".join([_cap(parts[0])] + parts[1:-1] + extra)
    return _tidy(wine.replace("’,", "’")), prod


_lamico_parse.wants_head = True


def b31_lamico(venue_id: str, raw: bytes) -> list[WineRow]:
    return _lines_engine(venue_id, _text_lines(raw), _lamico_parse, min_price=40,
                         stop=r"^DIGESTIVES$|^DESSERT WINES$|^LARGE FORMAT$")


NERAI_STYLE = re.compile(r"^(?:brut|extra brut|brut nature|brut ros[eé]|extra brut ros[eé]|demi-sec|sec|doux|"
                         r"non dos[eé]|zero dosage|pas dos[eé]|dosage z[eé]ro|blanc de blancs|blanc de noirs)$", re.I)


def b31_nerai(venue_id: str, raw: bytes) -> list[WineRow]:
    """Nerai (HTML): 'Vintage Grape | Producer "Cuvée" | (Style |) Country | Region' then the price line;
    Champagne: 'Vintage Producer "Cuvée" | Style | …'."""
    soup = _soup(raw)
    for t in soup(["script", "style"]):
        t.decompose()
    lines = [clean_space(x) for x in soup.get_text("\n").split("\n") if clean_space(x)]
    rows, section, started, head = [], None, False, ""
    for i, s in enumerate(lines):
        if not started:
            if re.match(r"(?i)^non-vintage and multi-vintage white$", s):
                started, section = True, "Champagne"
            continue
        if re.match(r"(?i)^sweet|^fortified|^dessert|^large format|^small format|^half|^spirits|^vermouth", s):
            break
        if "|" not in s and not re.search(r"\d{2,}", s) or re.match(r"^Greek (?:White|Red)", s):
            t = s.lower()
            head = s
            if t == "other sparkling":
                section = "Sparkling"
            elif t in ("still rosé", "still rose"):
                section = "Rosé"
            elif t == "still orange":
                section = "Orange"
            elif re.search(r"\bwhite\b|chardonnay", t) and section not in ("Champagne", "Sparkling"):
                section = "White"
            elif re.search(r"\bred\b|pinot noir|cabernet", t) and section not in ("Champagne", "Sparkling"):
                section = "Red"
            continue
        m = re.match(r"^((?:19|20)\d\d|NV|MV)\s+(.+)$", s)
        if not m or i + 1 >= len(lines) or not re.fullmatch(r"\$?\d[\d,]*", lines[i + 1]):
            continue
        price = float(lines[i + 1].replace("$", "").replace(",", ""))
        parts = [p.strip() for p in m.group(2).split("|") if p.strip()]
        if SIZE_SKIP.search(s) or re.search(r"\((?:1\.5|3\.0|3|6)L\)|375ml|500ml", s, re.I) or price < 40:
            continue

        def pq(x):
            q = re.match(r'^(.*?)\s*(".*")\s*(.*)$', x)
            return (q.group(1), f"{q.group(2)} {q.group(3)}".strip()) if q else (x, "")
        if len(parts) >= 2 and (NERAI_STYLE.match(parts[1]) or section == "Champagne" and '"' in parts[0]):
            prod, cuv = pq(parts[0])
            wine = " ".join(x for x in [cuv.replace('"', ""), parts[1]] if x) or parts[1]
        elif len(parts) >= 2 and (_n(pq(parts[1])[0]) in (_n(head), *_B04_REGIONS, *_B04_COUNTRIES) or
                                  _n(pq(parts[1])[0]) in _n(head) or re.search(r"(?i)valley|coast|county|\bhills\b|"
                                                                                r"mountain|montrachet|chambertin|"
                                                                                r"vosne|nuits|beaune|meursault|"
                                                                                r"chablis|corton|ech[eé]zeaux|roman[eé]e|"
                                                                                r"musigny|chambolle|morey|volnay|"
                                                                                r"pommard|savigny|santenay|fixin|"
                                                                                r"marsannay|gevrey|bourgogne|"
                                                                                r"c[oô]te|\bclos\b|\bst\.|saint",
                                                                                pq(parts[1])[0])):
            # 'Olivier Leflaive | Puligny-Montrachet', 'Bryant Family | Napa Valley'
            prod, cuv = pq(parts[0])
            generic = not head or _n(head) in _B04_REGIONS or _n(head) in _B04_COUNTRIES or re.search(
                r"(?i)white|red|ros[eé]|orange|sparkling|champagne|american|other|oregon|california|new york|"
                r"washington|loire|rh[oô]ne|alsace|jura|languedoc|germany|austria|italy|spain", head)
            wine = " ".join(x for x in [pq(parts[1])[0] if generic else head, cuv.replace('"', "")] if x)
        elif len(parts) >= 2:
            prod, cuv = pq(parts[1])
            style = parts[2] if len(parts) > 2 and NERAI_STYLE.match(parts[2]) else ""
            wine = " ".join(x for x in [parts[0], cuv.replace('"', ""), style] if x)
        else:
            continue
        vint = m.group(1) if re.fullmatch(r"\d{4}", m.group(1)) else ""
        rows.append(_row(venue_id, section or "Wine", _tidy(wine), _tidy(prod) or None, f"{s} {price}", price=price,
                         vintage_src=vint, fmt=750))
    return rows


def _html_lines(raw: bytes) -> list[str]:
    soup = _soup(raw)
    for t in soup(["script", "style", "nav", "header", "footer"]):
        t.decompose()
    return [clean_space(x) for x in soup.get_text("\n").split("\n") if clean_space(x)]


def _guess_importer(lines_fn, prep=None, **kw):
    """Lists printed 'Producer Wine': the producer is guessed (known producers, repeated first words)."""
    def imp(venue_id: str, raw: bytes) -> list[WineRow]:
        lines = [prep(x) if prep else x for x in lines_fn(raw)]
        bodies = [_vintage_of(_usd_tail(x)[0])[0] for x in lines]
        splitter = ProducerSplitter([b for b in bodies if b])

        def parse(body: str, section: str):
            q = re.match(r"^([^'‘\"“]+?)\s+(['‘\"“].*)$", body)
            if q and len(q.group(1).split()) <= 5:
                return _tidy(q.group(2).replace("‘", "'").replace("’", "'")), _tidy(q.group(1))
            w, p, g = _producer(body, None, splitter)
            return w, p
        return _lines_engine(venue_id, lines, parse, **kw)
    return imp


b31_rossinis = _guess_importer(_html_lines, prep=lambda x: re.sub(r"^\d{3}\s+", "", x), min_price=40, start=r"^Wine List$")
b31_thedutch = _guess_importer(
    _html_lines, prep=lambda x: re.sub(r"\s*~\s*([^|]+?)\s*\|\s*(\d+)$", r" \2", re.sub(r"^\d{4}\s+", "", x)),
    min_price=40, start=r"^Wines by the Bottle$")


def b31_lightspeed_fetch(list_url: str) -> bytes:
    """Lightspeed eCom shop: every product of one or more ' | ' collection URLs, from '?format=json'."""
    s = requests.Session()
    out, seen = [], set()
    for base in [u.strip().rstrip("/") + "/" for u in list_url.split(" | ") if u.strip()]:
        cat = base.rstrip("/").rsplit("/", 1)[-1]
        for page in range(1, 40):
            url = f"{base}{'' if page == 1 else f'page{page}.html'}?format=json&limit=100"
            _sleep_for(url)
            r = _get(url, s)
            r.raise_for_status()
            c = r.json().get("collection") or {}
            prods = c.get("products") or {}
            for p in (prods.values() if isinstance(prods, dict) else prods):
                if p.get("id") in seen:
                    continue
                seen.add(p.get("id"))
                b = p.get("brand")
                out.append({"id": p.get("id"), "cat": cat, "title": p.get("fulltitle") or p.get("title"),
                            "price": (p.get("price") or {}).get("price"), "available": p.get("available"),
                            "brand": b.get("title") if isinstance(b, dict) else None})
            if page >= int(c.get("pages") or 1):
                break
    if not out:
        raise ValueError("no products")
    return json.dumps(out).encode()


LS_CATS = {"sparkling": "Sparkling", "white": "White", "rose": "Rosé", "red": "Red", "orange": "Orange"}


def b31_dandelion(venue_id: str, raw: bytes) -> list[WineRow]:
    """Dandelion Wine (Lightspeed): 'Producer, Wine Vintage'; in-stock bottles only."""
    items = json.loads(raw)
    titles = [i["title"] for i in items]
    splitter = ProducerSplitter([t for t in titles if t])
    rows, seen = [], set()
    for it in items:
        t = clean_space(it.get("title") or "")
        sec = LS_CATS.get(it.get("cat"))
        if not t or not sec or not it.get("available") or not it.get("price"):
            continue
        if NOT_WINE_US.search(t) or re.search(r"(?i)\b(?:magnum|1\.5\s?l|375\s?ml|500\s?ml|half bottle|can|cans|"
                                              r"box|bag in box|3\s?l|gift|vermouth|vermut|cider|sake)\b", t):
            continue
        t = re.sub(r"\s*\((?:limit|max)[^)]*\)", "", t, flags=re.I).strip()
        name, vint = _vintage_of(t)
        w, p, g = _producer(name, it.get("brand"), splitter, comma=True)
        key = (w, p, vint)
        if key in seen:
            continue
        seen.add(key)
        rows.append(_row(venue_id, sec, _tidy(w), p, t, price=float(it["price"]), vintage_src=str(vint or ""),
                         fmt=750))
    return rows


def _hc_items(html_text: str) -> list[dict]:
    soup = _soup(html_text.encode())
    out = []
    for t in soup.select("table.prow"):
        a = t.select_one("a.rebl15")
        if not a:
            continue
        info = clean_space(" ".join(td.get_text(" ") for td in t.select("td.wf_content") if "Varietal" in td.get_text()
                                    or "Size" in td.get_text())[:300])
        img = t.find("img", src=re.compile(r"/images/sites/(?:red|white|rose|sparkling|dessert|\w+)\.png"))
        price = re.search(r"Our price\s*\$\s*([\d,]+\.?\d*)", clean_space(t.get_text(" ")))
        out.append({"title": clean_space(a.get_text(" ")), "href": a.get("href"), "info": info,
                    "type": img.get("title") if img else None,
                    "price": float(price.group(1).replace(",", "")) if price else None})
    return out


def b31_heights_fetch(list_url: str) -> bytes:
    """Heights Chateau (websearch_results.html, 100 a page; the site's Crawl-delay is respected)."""
    s = requests.Session()
    out, seen = [], set()
    for page in range(1, 30):
        url = re.sub(r"([?&])page=\d+", rf"\g<1>page={page}", list_url)
        _sleep_for(url)
        r = _get(url, s)
        r.raise_for_status()
        new = [x for x in _hc_items(r.text) if x["href"] not in seen]
        if not new:
            break
        for x in new:
            seen.add(x["href"])
            out.append(x)
        m = re.search(r"Page \d+ of (\d+)", r.text)
        if not m or page >= int(m.group(1)):
            break
    if not out:
        raise ValueError("no products")
    return json.dumps(out).encode()


HC_TYPES = {"red wine": "Red", "white wine": "White", "rose wine": "Rosé", "rosé wine": "Rosé",
            "sparkling wine": "Sparkling", "champagne": "Sparkling", "sparkling": "Sparkling", "orange wine": "Orange"}


def b31_heights(venue_id: str, raw: bytes) -> list[WineRow]:
    """Heights Chateau: 'Producer - Wine Vintage (750ml)'; 750 ml still/sparkling wines only."""
    rows, seen = [], set()
    for it in json.loads(raw):
        t = clean_space(it.get("title") or "")
        sec = HC_TYPES.get((it.get("type") or "").lower())
        if not sec or not it.get("price"):
            continue
        if not re.search(r"\(750\s?ml\)", t, re.I) or NOT_WINE_US.search(t):
            continue
        t = re.sub(r"\s*\(750\s?ml\)", "", t, flags=re.I)
        if " - " not in t:
            continue
        prod, rest = t.split(" - ", 1)
        name, vint = _vintage_of(re.sub(r"\s+NV$", "", rest))
        var = re.search(r"Varietal:\s*(.+?)\s*\|", it.get("info") or "")
        grapes = var.group(1) if var and not re.search(r"(?i)proprietary|blend", var.group(1)) else None
        key = (name, prod, vint)
        if key in seen:
            continue
        seen.add(key)
        r = _row(venue_id, sec, _tidy(name), _tidy(prod), it.get("title"), price=float(it["price"]),
                 vintage_src=str(vint or ""), fmt=750)
        if grapes:
            r.grapes = grapes
        rows.append(r)
    return rows


def _tt_importer():
    state = {"prod": None}

    def parse(body: str, section: str):
        body = body.replace("’", "'").replace("‘", "'")
        toks = body.split()
        k = 0
        while k < len(toks) and not (re.search(r"[a-zà-ÿ“\"]", toks[k]) or toks[k].startswith("'")):
            k += 1
        if k:
            p = toks[:k]
            if len(p) >= 3 and all(len(x) <= 3 for x in p):
                p = ["".join(p)]
            state["prod"] = _cap(" ".join(p))
        elif not toks or not toks[0].startswith("'") or not state["prod"]:
            return None
        wine = " ".join(toks[k:]).strip(" ,")
        wine = re.sub(r"(?<=\w)'(?=\w{3,})", "' ", wine) if wine.count("'") >= 2 else wine
        wine = re.sub(r"\b(rosé|brut|nv)(?=nv\b)", r"\1 ", wine)
        if not wine:
            return None
        wine = re.sub(r"(^|[\s'(])([a-zà-ÿ])", lambda m: m.group(1) + m.group(2).upper(), wine)
        wine = re.sub(r"\b(De|Du|Des|La|Le|Les|En|Di|Del|Sur|Et|À)\b(?!$)", lambda m: m.group(1).lower(), wine)
        return _tidy(wine), state["prod"]

    def imp(venue_id: str, raw: bytes) -> list[WineRow]:
        state["prod"] = None
        lines, out, drop = _text_lines(raw), [], False
        for x in lines:
            if re.match(r"^HALF BOTTLES", x.strip()):
                drop = True
            elif re.match(r"^SPARKLING$", x.strip()):
                drop = False
            if not drop and not re.search(r"\d+/\d+\s*$", x):
                out.append(x)
        return _lines_engine(venue_id, out, parse, min_price=50, start=r"^SPARKLING$",
                             stop=r"^LARGE FORMATS|^SAKE", section="Sparkling",
                             sections=lambda h: "Rosé" if re.fullmatch(r"CRYSTALLINE|WINTER",
                                                                       h.replace(" ", "")) else None,
                             skip_heads=re.compile(HEAD_SKIP.pattern + r"|^ROS[EÉ]$|^DEMI-SEC$", re.I))
    return imp


b31_twintails = _tt_importer()


def _rafele_parse(body: str, section: str):
    """Rafele: 'WINE IN CAPITALS Producer, Region' (sometimes 'PRODUCER, Grape, Region')."""
    body = re.sub(r"\s+\d{1,2}$", "", body.strip())          # glass price of a 'glass bottle' pair
    toks = body.split()
    k = 0
    while k < len(toks) and not re.search(r"[a-zà-ÿ]", re.sub(r"^[dDlL][’']", "", toks[k])):
        k += 1
    if not k:
        return None
    caps = " ".join(toks[:k]).strip(" ,")
    rest = [p.strip() for p in " ".join(toks[k:]).split(",") if p.strip()]
    g = guess_producer(caps)
    if g and _n(caps).startswith(_n(g)) and rest:
        w = caps[len(g):].strip(" ,")
        if _n(rest[0]) == _n(g):
            rest = rest[1:] or ["Champagne"]
        return _tidy(" ".join(x for x in [_cap(w), rest[0]] if x)), g
    if rest and (GRAPE_RX.match(rest[0]) or "/" in rest[0] or re.match(r"(?i)brut|supertuscan|docg?\b", rest[0])) and \
            not GRAPE_RX.match(caps):
        return _tidy(" ".join([rest[0]] + [_cap(caps)] * 0)), _cap(caps)
    prod = rest[0] if rest else None
    if prod and (_n(prod) in _B04_REGIONS or _n(prod) in _B04_COUNTRIES):
        prod = None
    if prod:
        prod = re.sub(r"\s+(?:Toscana|Tuscany|Piedmont|Piemonte|Veneto|Sicilia|Campania|DOCG|Organic)$", "", prod)
    return _tidy(_cap(caps.upper())), prod


def b31_rafele(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = _lines_engine(venue_id, _text_lines(raw), _rafele_parse, min_price=50, section="Wine",
                         skip_heads=re.compile(r"(?!x)x"))
    for r in rows:
        w = r.wine.lower()
        if re.search(r"prosecco|brut|franciacorta|champagne|clicquot|lambrusco|metodo classico|gragnano", w + " " + r.raw.lower()):
            r.section = "Sparkling"
        elif re.search(r"rosato|ros[eé]\b|soleil", w):
            r.section = "Rosé"
        elif re.search(r"orange", w):
            r.section = "Orange"
        elif re.search(r"falanghina|albari|fiano|grillo|pinot bianco|lugana|pecorino|arneis|pinot grigio|sauvignon blanc|"
                       r"chardonnay|sancerre blanc|bianco|cervaro|gavi|vermentino|gragnano", w + " " + r.raw.lower()):
            r.section = "White"
        else:
            r.section = "Red"
    return [r for r in rows if not re.search(r"(?i)375\s?ml", r.raw)]


b31_cityhive_plain = _cityhive_importer(bad_brand=r"bed.?vyne")
b31_cityhive_needprod = _cityhive_importer(need_producer=True, skip=r"\bmyx\b|\bcans?\b")
b31_cityhive_comma = _cityhive_importer(comma=True)

REGION_IMPORTERS = {
    "b31_cityhive_plain": b31_cityhive_plain,
    "b31_cityhive_needprod": b31_cityhive_needprod,
    "b31_cityhive_comma": b31_cityhive_comma,
    **SHOP_IMPORTERS_B31,
    "b31_dandelion": b31_dandelion,
    "b31_heights": b31_heights,
    "b31_electriclemon": b31_electriclemon,
    "b31_twintails": b31_twintails,
    "b31_limusina": b31_limusina,
    "b31_badroman": b31_badroman,
    "b31_thedutch": b31_thedutch,
    "b31_cisiamo": b31_cisiamo,
    "b31_lamico": b31_lamico,
    "b31_ambassadors": b31_ambassadors,
    "b31_saverne": b31_saverne,
    "b31_bourbonsteak": b31_bourbonsteak,
    "b31_lacompagnie": b31_lacompagnie,
    "b31_gattopardo": b31_gattopardo,
    "b31_nerai": b31_nerai,
    "b31_rossinis": b31_rossinis,
    "b31_rafele": b31_rafele,
}

REGION_FETCHERS = {
    "b31_cityhive": b31_cityhive_fetch,
    "b31_lightspeed": b31_lightspeed_fetch,
    "b31_heights": b31_heights_fetch,
}
