"""Importers for Paolo's batch 01 of 28/12/2026: London venues (prices in GBP as
printed; the sources carry "currency": "GBP"). Sources are in sources_b01.json
(ids ``n<census>_<slug>``).

Every importer has the usual signature ``fn(venue_id, raw) -> list[WineRow]``
and is registered in ``REGION_IMPORTERS`` under a ``b01_`` name. Fetchers
(``REGION_FETCHERS``) go through ``shops._get`` (same UA, robots.txt checked
for each URL, 401/403/429 -> Blocked) and ``roma._sleep_for`` (>= 1.5 s
between requests, or the site's Crawl-delay).

1. Shopify shops: ``b01_shopify`` fetches /products.json of one or more
   collections (" | " separated). Each shop has its own small config in
   ``SHOP_CFG`` (where the producer is: vendor, tag, before a separator, or
   guessed from the title; what to skip: cases, half bottles, magnums, out of
   stock), registered as ``b01_shop_<name>``.
2. Venue wine lists (PDF / HTML), one importer each.

Paolo's per-venue notes (no glasses, Coravin, half bottles, magnums, spirits,
sake, cider, beer) are applied in each importer; pipeline.keep_row removes
the rest.
"""
from __future__ import annotations

import json
import re
import time

import requests

from .model import WineRow
from .producers import guess as guess_producer
from .roma import ProducerSplitter, _sleep_for
from .shops import _format, _get, _is_not_wine, _pdf_text, _row, _soup, _split_urls, _text
from .textutil import clean_space, find_vintage, parse_price, strip_accents

YEAR = r"(?:19[4-9]\d|20[0-3]\d)"
YEAR_RX = re.compile(rf"(?<![\d£$.,])({YEAR})(?![\d%])")
MAX_SHOP_PAGES = 24          # 6,000 products at most per collection


def _n(s: str | None) -> str:
    return strip_accents((s or "").lower())


def _tidy(s: str | None) -> str:
    s = re.sub(r"\s+([,.;:)])", r"\1", s or "")
    s = re.sub(r"\(\s*\)", " ", s)
    return clean_space(re.sub(r"^[\s,;:–—\-|·•*/.]+|[\s,;:–—\-|·•*/]+$", "", clean_space(s)))


COUNTRIES = (r"France|Italy|Spain|Portugal|Germany|Austria|Hungary|Greece|Slovenia|Croatia|Georgia|Lebanon|Israel|"
             r"England|UK|Wales|USA|United States|California|Oregon|Chile|Argentina|Australia|New Zealand|"
             r"South Africa|Czech Republic|Slovakia|Switzerland|Uruguay|Canada|Japan|Armenia|Moldova|Romania|"
             r"Bulgaria|Turkey|Cyprus|Serbia|Macedonia|Luxembourg|Mexico|Brazil|China|India")
TAIL_COUNTRY = re.compile(rf"(?:\s*[,–—\-]\s*|\s+)(?:{COUNTRIES})\s*$", re.I)
ABV = re.compile(r"\b\d{1,2}(?:[.,]\d{1,2})?\s*%(?:\s*(?:abv|vol\.?))?", re.I)
SIZE = re.compile(r"\(?\b(?:\d+\s*x\s*)?\d{1,4}(?:[.,]\d{1,2})?\s*(?:cl|ml|ltr|lt|l)\b\.?\)?|\b(?:half bottle|"
                  r"magnum|jeroboam|bagnum|double magnum|imperial|methuselah)\b", re.I)
NV = re.compile(r"(?<![\w-])(?:N\.?V\.?|M\.?V\.?|N/V)(?![\w-])")


def _clean_name(s: str, drop_country: bool = True) -> str:
    """Wine name without vintage, size, ABV, NV and trailing country."""
    s = SIZE.sub(" ", s)
    s = ABV.sub(" ", s)
    s = YEAR_RX.sub(" ", s)
    s = NV.sub(" ", s)
    s = re.sub(r"\(\s*[\s,/]*\)", " ", s)
    s = _tidy(s)
    if drop_country:
        for _ in range(2):
            s = _tidy(TAIL_COUNTRY.sub("", s))
    return _tidy(s)


def _section(*texts: str) -> str:
    """English section from product type / tags / title."""
    t = _n(" ".join(x for x in texts if x))
    for rx, name in [
        (r"champagne", "Champagne"),
        (r"sparkl|fizz|bubbl|pet.?nat|petillant|cremant|cava\b|prosecco|franciacorta|spumante|frizzante|"
         r"ancestral", "Sparkling"),
        (r"fortified|sweet|dessert|sherry|\bport\b|madeira|sauternes|tokaj", "Sweet & fortified"),
        (r"orange|skin.?contact|amber|maceration|ramato", "Orange"),
        (r"\brose\b|\brosé|\bpink\b|rosato|rosado", "Rosé"),
        (r"\bred\b|\breds\b|rouge|tinto|rosso", "Red"),
        (r"\bwhite\b|\bwhites\b|blanc\b|bianco|blanco|branco", "White"),
    ]:
        if re.search(rx, t):
            return name
    return "Wine"


# ==========================================================================
# 1. Shopify
# ==========================================================================
def _shop_base(url: str) -> str:
    m = re.match(r"(https?://[^/]+)(/collections/[^/?#]+)?", url.strip())
    coll = m.group(2) or ""
    if coll.endswith("/all"):
        coll = ""
    return f"{m.group(1)}{coll}/products.json"


def b01_shopify_fetch(list_url: str) -> bytes:
    """Every product of one or more Shopify collections (' | '), compacted."""
    s = requests.Session()
    out, seen = [], set()
    for url in _split_urls(list_url):
        base = _shop_base(url)
        for page in range(1, MAX_SHOP_PAGES + 1):
            _sleep_for(base)
            r = _get(f"{base}?limit=250&page={page}", s)
            r.raise_for_status()
            prods = r.json().get("products", [])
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
            if len(prods) < 250:
                break
    return json.dumps({"source": list_url, "products": out}, ensure_ascii=False).encode()


CASE_RX = re.compile(r"\b(?:\d+\s*x\s*\d+\s*cl|\d+\s*x\s*75|case|cases|mixed|selection box|bundle|pack|"
                     r"subscription|gift ?card|voucher|tasting|ticket|event|masterclass|club\b|box\b|hamper|"
                     r"advent|offer\b|\bset\b|collection\b|sampler|membership|\bedit\b|gift|wrapping|bag\b|delivery|deposit)", re.I)
NOT_WINE_EN = re.compile(r"\b(?:gin|rum|whisk(?:e)?y|vodka|brandy|cognac|armagnac|calvados|tequila|mezcal|liqueur|"
                         r"spirits?|vermouth|vermut|amaro|aperitivo|aperitif|bitter|beer|ale|lager|ipa|stout|porter|"
                         r"cider|cidre|perry|sake|kombucha|juice|soda|tonic|water|alcohol.?free|non.?alcoholic|"
                         r"no.?low|low.?alc|0[.,]0%|de.?alcoholised|alternative|crisps|chocolate|olive oil|"
                         r"glass(?:es)?|decanter|corkscrew|book|vinyl|record|t-shirt|tote|candle|cheese|"
                         r"canned|can\b|cans\b|bag.?in.?box|\bbib\b|keg|grappa|eau de vie|pastis|absinthe|"
                         r"mead|baijiu|shochu|soju|negroni|spritz|cocktail|merchandise|coffee|tea)\b", re.I)


def _vendor_ok(vendor: str, bad: str | None) -> bool:
    v = _n(vendor)
    if not v or v in ("not specified", "default", "vendor", "unknown", "various"):
        return False
    return not (bad and re.search(bad, v, re.I))


HOUSE_PRE = (r"(?:(?:domaine|dom\.|chateau|weingut|bodegas?|tenuta|maison|cantina|cantine|champagne|agricola|"
             r"azienda agricola|quinta|herdade|clos|mas|famille|vignobles?|cascina|podere|fattoria)\s+"
             r"(?:de\s+la\s+|de\s+l'|des\s+|du\s+|de\s+|d'|di\s+|dei\s+|del\s+)?)?")
HOUSE_SUF = r"(?:\s+(?:vineyards?|winery|wines|estate|wine estate|weingut|family wines))?"


def _strip_producer(title: str, producer: str) -> str:
    """Title without the producer's words when they open or close it
    ('Domaine X', 'X Vineyards' included)."""
    pw = [re.escape(strip_accents(w)) for w in re.split(r"[\s\-'’]+", producer) if w]
    if not pw:
        return title
    rx = r"[\s\-'’]+".join(pw)
    plain = strip_accents(title)
    if len(plain) != len(title):
        plain = title
    m = re.match(rf"\s*{HOUSE_PRE}{rx}{HOUSE_SUF}\b[\s,.:|\-–—]*", plain, flags=re.I)
    if m and plain[m.end():].strip():
        return title[m.end():]
    m = re.search(rf"[\s,.:|\-–—]*\b{HOUSE_PRE}{rx}{HOUSE_SUF}\s*$", plain, flags=re.I)
    if m and plain[:m.start()].strip():
        return title[:m.start()]
    return title


def _comma_region(title: str, splitter) -> tuple[str | None, str, bool]:
    """'Producer, Wine, Region, Country' or 'Producer Wine, Region, Country'."""
    t = _tidy(TAIL_COUNTRY.sub("", title))
    parts = [x.strip() for x in t.split(",") if x.strip()]
    if len(parts) >= 3:
        return parts[0], ", ".join(parts[1:]), False
    w, pr, g = splitter.split(_clean_name(parts[0])) if parts else (t, None, False)
    return pr, ", ".join([w] + parts[1:]), g


def _shop_importer(cfg: dict):
    """Build a Shopify importer from a shop config.

    cfg keys: producer = list of strategies tried in order ("vendor", "tag:<prefix>", "sep:<regex>", "guess");
    bad_vendor = regex of vendors that are the shop or an importer; skip = extra regex on title/type/tags;
    in_stock = only available variants; formats = allowed sizes (ml); section = "type", "tags", "both".
    """
    strategies = cfg.get("producer", ["vendor", "guess"])
    formats = set(cfg.get("formats", (750,)))

    def imp(venue_id: str, raw: bytes) -> list[WineRow]:
        prods = json.loads(raw)["products"]
        titles = []
        for p in prods:
            t = clean_space(p["title"])
            titles.append(_clean_name(t))
        splitter = ProducerSplitter(titles)
        rows: list[WineRow] = []
        for p in prods:
            title = clean_space((p.get("title") or "").replace("`", "'"))
            ptype = p.get("type") or ""
            tags = p.get("tags") or []
            if isinstance(tags, str):
                tags = [x.strip() for x in tags.split(",")]
            tagtxt = " ".join(tags)
            vtitles = " ".join(v.get("title") or "" for v in p.get("variants") or [])
            if NOT_WINE_EN.search(f"{title} {ptype}") or _is_not_wine(title, ptype) or CASE_RX.search(title):
                continue
            if cfg.get("skip") and re.search(cfg["skip"], f"{title} | {ptype} | {tagtxt}", re.I):
                continue
            if cfg.get("need") and not re.search(cfg["need"], f"{title} | {ptype} | {tagtxt}", re.I):
                continue
            vendor = clean_space(p.get("vendor") or "")
            producer, wine, guessed = None, title, False
            for st in strategies:
                if st == "vendor" and _vendor_ok(vendor, cfg.get("bad_vendor")):
                    producer = vendor.split(" | ")[0]
                    wine = _strip_producer(title, producer)
                elif st.startswith("tag:"):
                    pre = st[4:].lower()
                    tv = next((x[len(pre):].strip() for x in tags if x.lower().startswith(pre)), None)
                    if tv:
                        producer = tv
                        wine = _strip_producer(title, tv)
                elif st.startswith("sep:"):
                    parts = re.split(st[4:], title, maxsplit=1)
                    if len(parts) == 2 and parts[0].strip() and parts[1].strip() and not YEAR_RX.fullmatch(parts[1].strip()):
                        producer, wine = parts[0].strip(), parts[1].strip()
                elif st == "suffix_sep":
                    # 'Wine 2022. Producer'
                    parts = re.split(r"(?<=[a-z0-9”\"'’])\.\s+", title)
                    if len(parts) >= 2 and not YEAR_RX.fullmatch(parts[-1].strip()):
                        producer, wine = parts[-1].strip(), " ".join(parts[:-1])
                elif st == "comma_region":
                    producer, wine, guessed = _comma_region(title, splitter)
                elif st == "guess":
                    cn = _clean_name(title)
                    g = guess_producer(cn)
                    if g and _n(cn).startswith(_n(g)):
                        producer, wine = g, _strip_producer(title, g)
                    else:
                        w, pr, guessed = splitter.split(cn)
                        if pr:
                            producer, wine = pr, w
                if producer:
                    break
            wine_clean = _clean_name(wine)
            if cfg.get("name_fn"):
                wine_clean = cfg["name_fn"](wine_clean)
            if not wine_clean or not producer:
                continue
            cands = [_section(x) for x in (ptype, tagtxt, title, vtitles)]
            section = next((sx for sx in cands if sx in ("Champagne", "Sparkling", "Sweet & fortified")),
                           next((sx for sx in cands if sx != "Wine"), "Wine"))
            if section == "Wine":
                section = _section(ptype, tagtxt, title, vtitles, (p.get("collection") or "").replace("-", " "))
            producer = _tidy(producer)
            for v in p.get("variants") or []:
                vt = clean_space(v.get("title") or "")
                if cfg.get("in_stock") and not v.get("available"):
                    continue
                if vt.lower() in ("default title", "available", "bottle", "75cl", "750ml", "single bottle") or " / " in vt:
                    vt_eff = ""
                else:
                    vt_eff = vt
                if vt_eff and re.search(r"\bcase|\b\d+\s*x|\b\d+ bottles", vt_eff, re.I):
                    continue
                fmt = _format(f"{title} {vt_eff}".replace("Half Bottle", "37.5cl").replace("Half bottle", "37.5cl"))
                if re.search(r"\bhalf\b", f"{title} {vt_eff}", re.I):
                    fmt = 375
                if re.search(r"\bbagnum\b", title, re.I):
                    fmt = 1500
                if fmt not in formats:
                    continue
                price = parse_price((v.get("price") or "").replace(",", ""))
                if not price:
                    continue
                vint = find_vintage(vt_eff) if find_vintage(vt_eff) else find_vintage(YEAR_RX.search(title).group(1)) \
                    if YEAR_RX.search(title) else None
                r = _row(venue_id, section, wine_clean, producer,
                         f"{title} | {vendor} | {ptype} | {vt} | {v.get('price')}", price=price,
                         vintage_src=str(vint or ""), fmt=fmt)
                if guessed:
                    r.flags.append("producer_guess")
                rows.append(r)
        return rows
    imp.__name__ = f"b01_shop_{cfg.get('name', 'x')}"
    return imp


IMPORTERS_BAD = (r"caves de pyrene|boutinot|justerini|indigo|newcomer|vine ?trail|bancroft|uncharted|raeburn|"
                 r"flint|modal|under the bonnet|otros|wright|tutto|gergovie|museum wines|vinos latinos|kierdorf|"
                 r"sichel|thorman|les caves|keeling|beattie|james nicholson|fiamma|aleavini|liberty|alliance|"
                 r"armit|berkmann|bibendum|enotria|hallgarten|lea & sandeman|lea and sandeman|corney|"
                 r"carson|swig|winetraders|wine traders|astrum|dreyfus|fields morris|h2vin|jascots|vindependents|"
                 r"vinetrail|speciality|limited|\bltd\b|wines?\s*$|importer|wine merchants|wine shippers")

SHOP_CFG = {
    "winemakers": dict(producer=["sep:,\\s+", "guess"], formats=(750,)),
    "hedonism": dict(producer=["vendor", "guess"], bad_vendor=r"hedonism", formats=(750,)),
    "bgwm": dict(producer=["sep:\\s*,\\s*", "guess"], in_stock=True, formats=(750,)),
    "goodwine": dict(producer=["sep:\\s*,\\s*", "guess"], formats=(750,)),
    "sourcing": dict(producer=["vendor", "sep:\\s*,\\s*", "guess"], bad_vendor=r"sourcing table", in_stock=True,
                     formats=(750,), skip=r"\bevent|tasting|supper|dinner"),
    "theatre": dict(producer=["vendor", "guess"], bad_vendor=r"theatre of wine|^tow$", formats=(750,)),
    "newcomer": dict(producer=["vendor", "guess"], bad_vendor=r"newcomer", formats=(750,),
                     skip=r"\bcider|\bperry|non.?alc|alcohol.?free"),
    "gnarly": dict(producer=["guess"], formats=(750,), skip=r"\bcider|perry"),
    "dvine": dict(producer=["comma_region"], in_stock=True, formats=(750,),
                  need=r"wine|champagne|sparkling|fizz|rose|orange"),
    "salusbury": dict(producer=["tag:producer:", "vendor", "guess"], bad_vendor=r"salusbury", formats=(750,)),
    "shrine": dict(producer=["vendor", "guess"], bad_vendor=r"shrine|noble rot", formats=(750,)),
    "dulwich": dict(producer=["guess"], formats=(750,)),
    "highbury": dict(producer=["guess"], formats=(750,)),
    "clapton": dict(producer=["sep:\\s*\\|\\s*", "vendor"], bad_vendor=r"clapton", formats=(750,)),
    "furanxo": dict(producer=["suffix_sep", "sep:\\s*,\\s*|\\s+-\\s+", "guess"], formats=(750,)),
    "idle": dict(producer=["sep:\\s*,\\s*", "guess"], formats=(750,)),
    "passione": dict(producer=["vendor", "guess"], bad_vendor=r"passione", formats=(750,),
                     skip=r"monthly|box", name_fn=lambda w: _tidy(re.sub(r"\s+[-–]\s+[^-–]+$", "", w))),
    "wineclub": dict(producer=["sep:\\s*,\\s*", "guess"], formats=(750,)),
    "sampler": dict(producer=["tag:producer_", "guess"], formats=(750,)),
    "mother": dict(producer=["sep:\\s*\\|\\s*", "guess"], formats=(750,)),
    "salthouse": dict(producer=["guess"], in_stock=True, formats=(750,)),
}
for _k, _c in SHOP_CFG.items():
    _c["name"] = _k
    _c.setdefault("bad_vendor", None)
    if _c["bad_vendor"]:
        _c["bad_vendor"] = _c["bad_vendor"] + "|" + IMPORTERS_BAD
    else:
        _c["bad_vendor"] = IMPORTERS_BAD
SHOP_IMPORTERS_B01 = {f"b01_shop_{k}": _shop_importer(c) for k, c in SHOP_CFG.items()}


# ==========================================================================
# 2. Venue wine lists
# ==========================================================================
PRICE_TOK = r"£?\s?\d{1,2}(?:,\d{3})+(?:\.\d{2})?|£?\s?\d{1,5}(?:\.\d{1,2})?"


def _gbp(s: str | None) -> float | None:
    if not s:
        return None
    t = s.replace("£", "").replace(",", "").strip()
    try:
        v = float(t)
    except ValueError:
        return None
    return v if v > 0 else None


def _pages(raw: bytes, layout: bool | str = True) -> list[list[str]]:
    txt = _pdf_text(raw, layout).replace("\u200b", " ").replace("\u00a0", " ")
    return [p.split("\n") for p in txt.split("\f")]


COLOUR_WORDS = [
    (r"champagne", "Champagne"), (r"sparkling|fizz|bubbles|pet.?nat|cr[eé]mant", "Sparkling"),
    (r"ros[ée]\b|rose\b|pink", "Rosé"), (r"orange|skin.?contact|amber", "Orange"),
    (r"dessert|sweet|stick|fortified|sherry|port\b|madeira", "Sweet & fortified"),
    (r"\bred|rouge", "Red"), (r"\bwhite|blanc\b", "White"),
]


def _colour(s: str) -> str | None:
    t = _n(s)
    for rx, name in COLOUR_WORDS:
        if re.search(rx, t):
            return name
    return None


def _vint(s: str | None) -> int | None:
    if not s:
        return None
    m = YEAR_RX.search(s)
    return int(m.group(1)) if m else None


def _mkrow(venue_id: str, section: str, wine: str, producer: str | None, raw: str, price: float | None,
           vintage: int | None = None, fmt: int = 750, region: str | None = None, grapes: str | None = None,
           guessed: bool = False) -> WineRow:
    r = _row(venue_id, section, _tidy(wine), _tidy(producer) or None, raw, price=price,
             vintage_src=str(vintage or ""), fmt=fmt, region=region, grapes=grapes)
    if guessed and r.producer:
        r.flags.append("producer_guess")
    return r


SMALL_OR_BIG = re.compile(r"\b(?:37[.,]5\s?cl|375\s?ml|50\s?cl|500\s?ml|half|halves|magnum|jeroboam|rehoboam|"
                          r"methuselah|mathusalem|salmanazar|balthazar|nebuchadnezzar|imperial|double magnum|"
                          r"1[.,]5\s?l|150\s?cl|3\s?l\b|300\s?cl|demi\b|bottle 37)", re.I)


# --- Clos Maggiore: "bin  Producer  Wine  vintage  price" by page heading "FRANCE (White)"
CM_LINE = re.compile(r"^\s*\d{3,5}\s+(?P<prod>\S.*?)\s{2,}(?P<wine>\S.*?)\s{2,}(?P<year>(?:19|20)\d\d|NV|MV|N\.V\.?)"
                     rf"\s+(?P<price>{PRICE_TOK})\s*$")


def b01_closmaggiore(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, colour, skip = [], "Sparkling", False
    for lines in _pages(raw):
        for i, line in enumerate(lines):
            st = line.strip()
            if not st:
                continue
            if re.fullmatch(r"[A-Z][A-Z &'’,.\-]+(?:\s*\([A-Za-zé ]+\))?", st) and len(st) < 50:
                up = st.upper()
                if re.search(r"HALF BOTTLE|BIG FORMAT|SAKE|ALCOHOL.FREE|BY THE GLASS|CORAVIN", up):
                    skip = True
                    continue
                c = _colour(st.split("(")[-1]) if "(" in st else None
                if c or re.search(r"^(?:CHAMPAGNE|SPARKLING WINE|DESSERT WINE|FORTIFIED)", up):
                    skip = False
                    colour = c or _colour(st) or colour
                continue
            m = CM_LINE.match(line)
            if not m or skip:
                continue
            wine = m.group("wine")
            nxt = lines[i + 1] if i + 1 < len(lines) else ""
            if nxt.strip() and re.match(r"^\s{20,}\S", nxt) and not CM_LINE.match(nxt) and len(nxt.strip()) < 60 \
                    and not re.search(r"\d", nxt) and not re.fullmatch(r"[A-Z &'’,.\-()]+", nxt.strip()):
                wine += " " + nxt.strip()
            if SMALL_OR_BIG.search(wine):
                continue
            rows.append(_mkrow(venue_id, colour, wine, m.group("prod").rstrip(","), line, _gbp(m.group("price")),
                               _vint(m.group("year"))))
    return rows


# --- Noble Rot: "Producer, Wine; Region, Country 2020 [MAGNUM]   £126" under page headings
NR_LINE = re.compile(r"^\s*(?P<prod>[^,;]{2,60}?),\s*(?P<wine>.+?);\s*(?P<region>.+?)\s+"
                     r"(?P<year>(?:19|20)\d\d|NV|MV)(?:\s*\((?:19|20)\d\d\))?(?P<fmt>\s+[A-Z][A-Z ]+)?"
                     r"\s{2,}£(?P<price>[\d,]+(?:\.\d\d)?)\s*$")


def b01_noblerot(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, section = [], ""
    for lines in _pages(raw):
        body = [l for l in lines if l.strip()]
        head = next((l.strip() for l in body[:3] if not re.search(r"£|\d", l)), "")
        if head:
            section = head
        if re.search(r"glass|coravin|contents|spirit|digestif|sake|beer|cider|soft|aperitif", section, re.I):
            continue
        for line in body:
            if line.count("£") != 1:
                continue                                   # glass / carafe / Coravin lines carry several prices
            m = NR_LINE.match(line)
            if not m:
                continue
            fmt = (m.group("fmt") or "").strip()
            if fmt or SMALL_OR_BIG.search(m.group("wine") + " " + m.group("region")):
                continue                                   # MAGNUM, HALF... (Paolo: no magnums / halves)
            region = m.group("region")
            if re.search(r"cognac|armagnac|calvados|whisk|rum\b|gin\b|liqueur|grappa|eau de vie", region + m.group("wine"), re.I):
                continue
            rows.append(_mkrow(venue_id, _colour(section) or section, m.group("wine"), m.group("prod"), line,
                               _gbp(m.group("price")), _vint(m.group("year")), region=region))
    return rows


REGIONISH = re.compile(
    rf"^(?:{COUNTRIES}|FR|IT|SP|ES|PT|AT|DE|GER|GRE|GEO|HUN|CHI|ARG|AUS|NZ|SA|USA|UK|ENG|WAL|SLO|CZ)$|"
    r"\b(?:vall[ée]e|valley|montagne|c[ôo]tes?|coast|hills?|mountains?|islands?|peninsula|river|"
    r"grand cru|1er cru|premier cru|burgundy|bourgogne|bordeaux|loire|rh[ôo]ne|jura|savoie|alsace|"
    r"champagne|beaujolais|languedoc|provence|roussillon|south west|sud.ouest|gascogne|corsica|mosel|rheingau|"
    r"pfalz|rheinhessen|baden|franken|nahe|wachau|kamptal|kremstal|burgenland|styria|steiermark|weinviertel|"
    r"piedmont|piemonte|tuscany|toscana|sicily|sicilia|veneto|friuli|campania|etna|alto adige|trentino|"
    r"umbria|marche|abruzzo|puglia|sardinia|sardegna|emilia|lombardy|liguria|lazio|basilicata|calabria|"
    r"rioja|ribera|priorat|catalu|catalonia|galicia|jerez|navarra|bierzo|gredos|canary|valencia|jumilla|"
    r"catalu\w*|kaurna|penin\w*|douro|d[ãa]o|bairrada|alentejo|vinho verde|madeira|minho|lisboa|"
    r"napa|sonoma|california|oregon|willamette|washington|finger lakes|new york|"
    r"barossa|mclaren|adelaide|margaret river|yarra|victoria|tasmania|hunter|clare|eden valley|"
    r"marlborough|otago|hawke|martinborough|canterbury|nelson|swartland|stellenbosch|western cape|"
    r"walker bay|hemel|elgin|franschhoek|paarl|mendoza|patagonia|salta|uco|maipo|maule|itata|colchagua|"
    r"casablanca|hampshire|sussex|kent|dorset|essex|cornwall|oxfordshire|surrey|wiltshire|devon|"
    r"tokaj|santorini|crete|macedonia|kakheti|imereti|moravia|bekaa|lebanon|aube|reims|marne|"
    r"blancs|sicily|r[ií]as baixas|valdeorras|ribeira sacra|txakoli|saint.est[eè]phe|st.est[eè]phe|pauillac|margaux|saint.julien|st.julien|pessac|pomerol|"
    r"saint.[ée]milion|st.[ée]milion|sauternes|graves|m[ée]doc|listrac|moulis|fronsac)\b", re.I)


def _regionish(f: str) -> bool:
    f = f.strip()
    return bool(REGIONISH.search(f)) and not re.search(r"^(?:dom(?:aine|\.)|ch[aâ]teau|weingut|bodegas?|"
                                                       r"maison|tenuta|clos|mas|quinta)\b", f, re.I)


QUOTED = re.compile(r"^[‘'\"“].*[’'\"”]$")
LIST_YEAR = re.compile(r"\s+((?:19|20)\d\d(?:\s*/\s*(?:19|20)?\d\d)*|NV|N\.V\.?|MV|B\d\d)\s*$")


def _split_tail_year(body: str) -> tuple[str, int | None]:
    m = LIST_YEAR.search(body)
    if not m:
        return body, _vint(body)
    return body[:m.start()], _vint(m.group(1))


def _fields(s: str) -> list[str]:
    return [f.strip() for f in re.split(r",\s*", s) if f.strip()]


# --- The 10 Cases: "Grapes ‘Cuvée’, Producer, Region, Country 2022    54"
TC_LINE = re.compile(r"^\s*(?P<body>\S.*?\S)\s{2,}(?P<price>\d{2,4}(?:\.\d\d)?)\s*$")


def b01_tencases(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, section, skip = [], "Champagne", False
    for lines in _pages(raw):
        for line in lines:
            st = line.strip()
            if not st:
                continue
            if re.fullmatch(r"[A-Z][A-Z &'’/,.\-]+", st):
                if re.search(r"MAGNUM|JEROBOAM|SPIRIT|LIQUEUR|SAKE|HALF", st):
                    skip = True
                elif line.startswith(" ") or re.search(r"\bWINES?\b", st):
                    skip = False
                    section = _colour(st) or section
                continue
            m = TC_LINE.match(line)
            if not m or skip or st.startswith("MAGNUM"):
                continue
            body, year = _split_tail_year(m.group("body"))
            if SMALL_OR_BIG.search(body) or re.search(r"\(\d+\s?ml\)|\(\d+\s?cl\)", body, re.I):
                continue
            f = _fields(body)
            if len(f) < 3:
                continue
            i = 1
            if QUOTED.match(f[1]):
                i = 2
            if i >= len(f) or _regionish(f[i]):
                continue
            producer = f[i]
            rest = [x for j, x in enumerate(f) if j != i]
            if rest and re.fullmatch(COUNTRIES, rest[-1], re.I):
                rest = rest[:-1]
            rows.append(_mkrow(venue_id, section, ", ".join(rest), producer, line, _gbp(m.group("price")), year))
    return rows


STYLE_FIELD = re.compile(r"^(?:extra[ -]?brut|brut(?: nature| zero| r[ée]serve)?|blanc de (?:blancs|noirs)|"
                         r"demi[ -]sec|sec|doux|ros[ée](?: brut)?|grand cru|premier cru|1er cru|nature|"
                         r"zero dosage|non dos[ée]|pas dos[ée]|organic|biodynamic|natural|vegan)$", re.I)


def _strip_tail_places(f: list[str]) -> tuple[list[str], list[str]]:
    """Drop trailing country / region / style fields: -> (kept, dropped)."""
    f = list(f)
    dropped = []
    while len(f) > 1 and (re.fullmatch(COUNTRIES, f[-1], re.I) or STYLE_FIELD.match(f[-1])
                          or (_regionish(f[-1]) and len(f[-1].split()) <= 4)):
        dropped.insert(0, f.pop())
    return f, dropped


HOUSE_FIELD = re.compile(r"^(?:dom(?:aine|\.)|ch[aâ]teau|weingut|bodegas?|maison|tenuta|quinta|herdade|"
                         r"cantina|cantine|azienda|fattoria|podere|cascina|castello|champagne\s+\w)\b|"
                         r"\b(?:vineyards?|winery|estate|wines|weingut|& fils|et fils|p[èe]re & fils)$", re.I)


def _house_field(f: list[str]) -> int | None:
    """Index of the field that names an estate ('Domaine X', 'X Vineyards'), the last one if several."""
    idx = [i for i, x in enumerate(f) if HOUSE_FIELD.search(x)]
    return idx[-1] if idx else None


# --- Blandford Comptoir: "2018   Cuvée, Producer    125" under appellation headings
BC_LINE = re.compile(r"^\s*(?P<year>(?:19|20)\d\d|NV|MV)\s{2,}(?P<body>\S.*?\S)\s{2,}(?P<price>\d{2,5})\s*$")
BC_APPELLATIONS = re.compile(r"^(?:CONDRIEU|HERMITAGE|SAINT-JOSEPH|CROZES-HERMITAGE|SAINT-PERAY|C[ÔO]TE-R[ÔO]TIE|"
                             r"CORNAS|CH[ÂA]TEAUNEUF-DU-PAPE|GIGONDAS|VACQUEYRAS)$")


def _year_first_list(venue_id: str, raw: bytes, champ_first: bool) -> list[WineRow]:
    """'2018   Cuvée, Producer[, Region, Country]   125' lists (Blandford Comptoir, Clarette)."""
    rows, colour, appellation = [], "Champagne", None
    champ_lines = []
    for lines in _pages(raw):
        for line in lines:
            st = re.sub(r"\s{2,}", " ", line.strip())
            st = re.sub(r"\s*\d{3,4}\s?ml$", "", st)
            if not st:
                continue
            if re.fullmatch(r"[A-ZÀ-Ý][A-ZÀ-Ý &'’/,.()|\-]+", st) and len(st) < 60:
                last = st.split("- ")[-1].strip()
                c = _colour(st) if re.search(r"RED|WHITE|CHAMPAGNE|ROS|SWEET|DESSERT|SPARKLING|SKIN|ORANGE|PORT|SHERRY", st) else None
                if c:
                    colour = c
                appellation = last.title() if BC_APPELLATIONS.match(last) else None
                continue
            m = BC_LINE.match(line)
            if not m:
                continue
            body = re.sub(r"\s{2,}", " ", m.group("body")).replace("^", "").strip()
            if re.search(r"magnum|jeroboam|half|37\.?5|1[.,]5\s?l|\b3l\b|50cl|500ml", body, re.I):
                continue                                   # Paolo: no magnums
            f = _fields(body)
            if colour == "Champagne" and champ_first:
                champ_lines.append((m, f, line))
                continue
            kept, dropped = _strip_tail_places(f)
            hi = _house_field(kept)
            if hi is not None and len(kept) >= 2:
                producer, wine = kept[hi], ", ".join(kept[:hi] + kept[hi + 1:])
            elif len(kept) >= 2:
                producer, wine = kept[-1], ", ".join(kept[:-1])
            else:
                g = guess_producer(kept[0])
                producer, wine = kept[0], ""
                if g and _n(kept[0]) != _n(g):
                    producer, wine = g, _strip_producer(kept[0], g)
            producer = re.sub(r"^(?:s[ée]lection|selected by)\s+", "", producer, flags=re.I)
            if appellation and _n(appellation) not in _n(wine):
                wine = f"{appellation} {wine}".strip()
            if dropped and not wine:
                wine = ", ".join(dropped)
            if not wine:
                continue
            rows.append(_mkrow(venue_id, colour, wine, producer, line, _gbp(m.group("price")),
                               _vint(m.group("year"))))
    sp = ProducerSplitter([f[0] for _, f, _ in champ_lines])
    for m, f, line in champ_lines:
        w, pr, g = sp.split(f[0])
        if not pr:
            continue
        wine = ", ".join([w] + f[1:]) if w else ", ".join(f[1:]) or "Champagne"
        rows.append(_mkrow(venue_id, "Champagne", wine, pr, line, _gbp(m.group("price")), _vint(m.group("year")),
                           guessed=g))
    return rows


def b01_blandford(venue_id: str, raw: bytes) -> list[WineRow]:
    return _year_first_list(venue_id, raw, champ_first=True)


def b01_clarette(venue_id: str, raw: bytes) -> list[WineRow]:
    return _year_first_list(venue_id, raw, champ_first=False)


def b01_2850(venue_id: str, raw: bytes) -> list[WineRow]:
    """28-50: same layout; champagnes are 'House, Cuvée'."""
    return _year_first_list(venue_id, raw, champ_first=True)


# --------------------------------------------------------------------------
# Generic engine for "text ... price" lines with colour headings
# --------------------------------------------------------------------------
from .winecat import wine_cat as _wine_cat  # noqa: E402


def _wineish(f: str) -> bool:
    """Grape, appellation or style words (so not a producer)."""
    return bool(_wine_cat("", f)) or bool(re.search(
        r"\b(?:cuv[ée]e|blend|field blend|grand cru|1er cru|premier cru|reserva|riserva|r[ée]serve|vieilles vignes|"
        r"old vines?|single vineyard|brut|extra brut|pet.?nat|nature|cr[ée]mant|cava|sekt|spumante|vinho|"
        r"tinto|blanco|branco|bianco|rosso|rouge|blanc|ros[ée]|orange|skin|amber|clairet|clarete|gamay|"
        r"malbec|pinot|riesling|chardonnay|sauvignon|chenin|syrah|grenache|garnacha|merlot|cabernet|nebbiolo|"
        r"sangiovese|tempranillo|zinfandel|mourv[èe]dre|carignan|cinsault|viognier|marsanne|roussanne|"
        r"semillon|s[ée]millon|albari[ñn]o|godello|verdejo|furmint|assyrtiko|xinomavro|saperavi|rkatsiteli|"
        r"blaufr[äa]nkisch|zweigelt|gr[üu]ner|weissburgunder|sp[äa]tburgunder|trousseau|poulsard|savagnin|"
        r"melon|muscadet|aligot[ée]|gamay|beaujolais|chablis|sancerre|bourgogne|bordeaux|rioja)\b", f, re.I))


def _pick(fields: list[str], prefer: str = "last") -> tuple[str | None, str]:
    """(producer, wine) from comma fields: estate words win, else the non-wine field (last/first)."""
    kept, dropped = _strip_tail_places(fields)
    if not kept:
        return None, ""
    hi = _house_field(kept)
    if hi is not None and len(kept) >= 2:
        return kept[hi], ", ".join(kept[:hi] + kept[hi + 1:])
    cand = [i for i, x in enumerate(kept) if not _wineish(x) and not QUOTED.match(x) and not _regionish(x)]
    if len(kept) >= 2 and cand:
        i = cand[-1] if prefer == "last" else cand[0]
        if len(cand) > 1 and prefer == "last" and i == 0:
            i = cand[-1]
        return kept[i], ", ".join(kept[:i] + kept[i + 1:])
    if len(kept) >= 2:
        i = len(kept) - 1 if prefer == "last" else 0
        return kept[i], ", ".join(kept[:i] + kept[i + 1:])
    g = guess_producer(kept[0])
    if g:
        w = _strip_producer(kept[0], g)
        return g, w if w != kept[0] else ", ".join(dropped) or kept[0]
    return None, kept[0]


TAIL_PRICE = re.compile(r"^(?P<body>\S.*?\S)\s{2,}£?\s?(?P<price>\d{1,2},\d{3}(?:\.\d\d)?|\d{1,5}(?:\.\d\d)?)\s*$")
TAIL_YEAR_PRICE = re.compile(r"^(?P<body>\S.*?\S)\s{2,}(?P<year>(?:19|20)\d\d|NV|N\.V\.?|MV)\s{2,}"
                             r"£?\s?(?P<price>\d{1,2},\d{3}(?:\.\d\d)?|\d{1,5}(?:\.\d\d)?)\s*$")
SKIP_HEAD = re.compile(r"glass|coravin|carafe|cocktail|beer|cider|sake|spirit|liqueur|whisk|digestif|aperitif|"
                       r"soft|alcohol.?free|non.?alc|low.?(?:&|and)?.?no|magnum|jeroboam|large format|half|"
                       r"take.?away|vermouth|gin\b|rum\b|tea\b|coffee|juice|water", re.I)


def _heading(st: str) -> str | None:
    """A colour/section heading line (no prices, short)."""
    m = re.match(r"^((?:[A-Z] ){2,}[A-Z])\b(.*)$", st)                     # 'W H I T E S Textured'
    if m and not re.search(r"\d", st):
        return m.group(1).replace(" ", "") + m.group(2)
    t = re.sub(r"(?<=\b[A-Z]) (?=[A-Z]\b)|(?<=[A-Z]) (?=[A-Z]{1,2}\b)", "", st)  # 'CH A M PAG N E'
    t = re.sub(r"\s{2,}", " ", t).strip()
    if not t or len(t) > 50 or re.search(r"£|\d{2}", t) or "," in t:
        return None
    if not (t.isupper() or re.fullmatch(r"(?:[A-Z][a-zé]+|&|and|of|the|by|wines?)(?:\s+(?:[A-Z][a-zé]+|&|and|of|the|by|"
                                         r"wines?|/))*", t)):
        return None
    return t


def _colour_compact(h: str) -> str | None:
    """Colour of a letter-spaced heading ('F R A N CE R E D')."""
    t = strip_accents(h.replace(" ", "").upper())
    for key, name in (("CHAMPAGNE", "Champagne"), ("SPARKLING", "Sparkling"), ("FIZZ", "Sparkling"),
                      ("PINK", "Rosé"), ("ROSE", "Rosé"), ("ORANGE", "Orange"), ("SKINCONTACT", "Orange"),
                      ("SWEET", "Sweet & fortified"), ("FORTIFIED", "Sweet & fortified"),
                      ("WHITE", "White"), ("RED", "Red")):
        if t.endswith(key) or t.startswith(key):
            return name
    return None


def _line_list(venue_id: str, raw: bytes, parse, rx=TAIL_PRICE, section: str = "Wine", layout=True,
               max_prices: int = 1, skip_head=SKIP_HEAD, cont=None) -> list[WineRow]:
    """Lines '<body>  price' (or with a vintage column); headings set the section, skip_head headings skip
    until the next colour heading. parse(body, year, section) -> (wine, producer, vintage, guessed) | None."""
    rows, skip = [], False
    for lines in _pages(raw, layout):
        for i, line in enumerate(lines):
            st = line.strip()
            if not st:
                continue
            h = _heading(re.sub(r"(?i)\s+glass\s+(?:carafe\s+)?bottle\s*$|\s+(?:btl|bottle)\s*$", "", st))
            if h:
                if skip_head.search(h):
                    skip = True
                elif _colour(h) or _colour_compact(h) or re.search(r"\bwines?\b", h, re.I):
                    skip = False
                    section = _colour(h) or _colour_compact(h) or section
                continue
            if skip:
                continue
            if len(re.findall(r"(?<![\w.,])£?\d{1,4}(?:\.\d{1,2})?(?![\w%])", st)) > max_prices + 1:
                continue
            m = rx.match(st)
            if not m:
                continue
            body = m.group("body")
            if len(re.findall(r"\s{2,}(?:£\s?)?\d{1,4}(?:\.\d{1,2})?(?=\s{2,}|$)", " " + body)) >= 1 and max_prices == 1:
                continue                                    # glass + bottle prices on one line
            if cont:
                body = cont(body, lines, i)
            if SMALL_OR_BIG.search(body) or re.search(r"[(\[]\s?\d{2,4}\s?ml\b", body, re.I):
                continue
            got = parse(re.sub(r"\s{2,}", " ", body), m.groupdict().get("year"), section)
            if not got:
                continue
            wine, producer, vintage, guessed = got
            if not wine or not producer:
                continue
            rows.append(_mkrow(venue_id, section, wine, producer, line, _gbp(m.group("price")), vintage,
                               guessed=guessed))
    return rows


def _comma_parser(prefer: str = "last", year_first: bool = False, grape_prefix: bool = False):
    def parse(body: str, year: str | None, section: str):
        b = body
        v = _vint(year) if year else None
        if year_first:
            m = re.match(r"^((?:19|20)\d\d|NV|MV|N\.V\.?)\s+(.*)$", b)
            if m:
                v, b = _vint(m.group(1)), m.group(2)
        if v is None and not year:
            b, v = _split_tail_year(b)
            b = re.sub(r",?\s*(?:19|20)\d\d\s*$", "", b)
        if grape_prefix:
            b = re.sub(r"^([A-ZÀ-Ý][A-ZÀ-Ý'’ /&-]+[A-ZÀ-Ý])\s+(?=[A-Z0-9‘'\"“])", r"\1, ", b)
        f = _fields(b.replace(" – ", ", ").replace(" - ", ", "))
        f = [x for x in f if not re.fullmatch(r"(?:19|20)\d\d|NV|\(?[A-Z]{1,2}\)?(?:\s*\([A-Z]{1,2}\))*", x)]
        if not f:
            return None
        producer, wine = _pick(f, prefer)
        return wine, producer, v, False
    return parse



def b01_shepherd(venue_id: str, raw: bytes) -> list[WineRow]:
    """Shepherd Market Wine House: 'Wine, Producer, Region, Country   2023   £47.00'."""
    return _line_list(venue_id, raw, _comma_parser("last"), rx=TAIL_YEAR_PRICE)


def b01_portenoire(venue_id: str, raw: bytes) -> list[WineRow]:
    """Porte Noire: 'Wine, Producer [> MAGNUM]   2021   £ 219' (bottle pages; glasses carry two prices)."""
    return _line_list(venue_id, raw, _comma_parser("last"), rx=TAIL_YEAR_PRICE)


def b01_george(venue_id: str, raw: bytes) -> list[WineRow]:
    """The George: '2025   Chablis, Domaine Albert Bichot[, Loire]   70'."""
    return _line_list(venue_id, raw, _comma_parser("last", year_first=True))


def b01_peckham(venue_id: str, raw: bytes) -> list[WineRow]:
    """Peckham Cellars: 'GRAPE [Cuvée,] Producer, Region, Country, 2023   62'."""
    def parse(body, year, section):
        b, v = _split_tail_year(body)
        b = re.sub(r",?\s*(?:19|20)\d\d\s*$", "", b.strip().rstrip(","))
        m = re.match(r"^([A-ZÀ-Ý][A-ZÀ-Ý'’ /&()-]*[A-ZÀ-Ý)])\s+(?=[A-Z0-9‘'\"“a-z])(.*)$", b)
        if not m:
            return None
        grape, rest = m.group(1).title(), m.group(2)
        f = [x for x in _fields(rest) if not re.fullmatch(r"\(?[A-Z]{2,}\)?", x)]
        kept, _ = _strip_tail_places(f)
        kept = [x for x in kept if not _regionish(x) or HOUSE_FIELD.search(x)]
        if not kept:
            return None
        hi = _house_field(kept)
        if hi is None:
            hi = 1 if len(kept) >= 2 else 0
        producer = kept[hi]
        wine = " ".join([grape] + [x for j, x in enumerate(kept) if j != hi])
        return wine, producer, v, False
    return _line_list(venue_id, raw, parse)


def b01_crispin(venue_id: str, raw: bytes) -> list[WineRow]:
    """Bar Crispin: '2024 Producer, Cuvée, Region, Country style   76' + grapes line."""
    def parse(body, year, section):
        b = re.sub(r"\s+(?:ros[ée]|red|white|orange|skin contact|sparkling|sweet|amber)\s*$", "", body, flags=re.I)
        m = re.match(r"^((?:19|20)\d\d|NV|MV)\s+(.*)$", b)
        if not m:
            return None
        f = _fields(m.group(2))
        kept, _ = _strip_tail_places(f)
        if len(kept) < 2:
            return None
        return ", ".join(kept[1:]), kept[0], _vint(m.group(1)), False
    return _line_list(venue_id, raw, parse)


ASPEN_LINE = re.compile(r"^(?P<body>\S.*?\S)(?:\s{2,}\d{1,3}(?:\.\d)?){0,2}\s{2,}(?P<price>\d{2,4})\s*$")


def b01_aspen(venue_id: str, raw: bytes) -> list[WineRow]:
    """Aspen & Meursault / Diogenes the Dog: 'Cuvée Grape, Producer, Region – Country  glass carafe bottle'."""
    def parse(body, year, section):
        b = re.sub(r"\s+[–-]\s+[A-Z][\w .]+$", "", body)        # '– Country'
        f = _fields(b)
        if len(f) < 3:
            return None
        producer = f[-2]
        wine = ", ".join(f[:-2])
        v = _vint(wine)
        if v or re.search(r"[’']\d\d\b", wine):
            m = re.search(r"[’'‘](\d\d)\b", wine)
            v = v or (2000 + int(m.group(1)) if m else None)
        wine = _tidy(re.sub(r"[’'‘]\d\d\b|\b(?:19|20)\d\d\b", " ", wine))
        return wine, producer, v, False
    return _line_list(venue_id, raw, parse, rx=ASPEN_LINE, max_prices=3)



def _pre_quote(body: str) -> str:
    """'Producer Grape ‘Cuvée’ 2024, Region CC' -> 'Producer Grape'."""
    b = re.split(r",\s*(?=[^,]*$)", body)[0] if "," in body else body
    b = YEAR_RX.split(b)[0]
    return _tidy(re.split(r"\s[‘'\"“]", " " + b, maxsplit=1)[0])


def b01_sager(venue_id: str, raw: bytes) -> list[WineRow]:
    """Sager + Wilde: 'Producer Grape ‘Cuvée’ 2024, Region CC   49' (glasses carry two prices)."""
    texts = [_pre_quote(m.group("body")) for p in _pages(raw) for l in p if (m := TAIL_PRICE.match(l.strip()))]
    sp = ProducerSplitter([t for t in texts if t])

    def parse(body, year, section):
        b = re.sub(r",\s*[^,]*$", "", body) if "," in body else body
        v = _vint(b)
        lead = _pre_quote(body)
        if not lead:
            return None
        w, pr, g = sp.split(lead)
        if not pr:
            return None
        wine = _tidy(b[len(lead):]) if b.startswith(lead) else b
        wine = _tidy(f"{w} {YEAR_RX.sub(' ', wine)}")
        return re.sub(r"\s+(?:NV|MV)$", "", wine), pr, v, g
    return _line_list(venue_id, raw, parse)



def _text_lines(raw: bytes) -> list[str]:
    soup = _soup(raw)
    for t in soup(["script", "style", "noscript"]):
        t.decompose()
    return [clean_space(x) for x in soup.get_text("\n").split("\n") if clean_space(x)]


# --- Godet: 'Grapes Cuvée 2019 ~ Producer' then '£140.00'; bottles after 'Wines by the bottle'
def b01_godet(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _text_lines(raw)
    try:
        start = next(i for i, l in enumerate(lines) if re.match(r"(?i)wines? by the bottle", l))
    except StopIteration:
        return []
    rows, section = [], "Wine"
    for i in range(start + 1, len(lines) - 1):
        l, nxt = lines[i], lines[i + 1]
        if re.fullmatch(r"£\s?[\d,]+(?:\.\d\d)?", l):
            continue
        if not re.fullmatch(r"£\s?[\d,]+(?:\.\d\d)?", nxt):
            if len(l) < 30 and not re.search(r"\d", l):
                if re.search(r"(?i)spirit|digestif|cocktail|beer|soft|sake|cider|glass|magnum|half", l):
                    section = "SKIP"
                else:
                    section = _colour(l) or l
            continue
        if section == "SKIP":
            continue
        m = re.match(r"^(?P<wine>.+?)\s+(?:~|-|–)\s+(?P<prod>[^~]+)$", l)
        if not m or SMALL_OR_BIG.search(l):
            continue
        wine = m.group("wine")
        rows.append(_mkrow(venue_id, section, YEAR_RX.sub(" ", NV.sub(" ", wine)), m.group("prod"), f"{l} {nxt}",
                           _gbp(nxt), _vint(wine)))
    return rows


# --- Frame: 'WINE 2024, PRODUCER, REGION, COUNTRY' then '£34' (all caps)
def _caps(s: str) -> str:
    return " ".join(w if re.fullmatch(r"[A-Z]{1,3}|[IVX]+|DOC[G]?|AOC|IGT|NV", w) and len(w) <= 3 and w in
                    ("DOC", "DOCG", "AOC", "IGT", "NV", "II", "III", "IV") else w.title() for w in s.split())


def b01_frame(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _text_lines(raw)
    rows, section = [], "Wine"
    for i, l in enumerate(lines):
        if re.fullmatch(r"[A-Z][A-Z &/()0-9]{2,}", l) and l not in ("VE", "ORG", "BIO", "NEW") and len(l) < 40 and not (i + 1 < len(lines) and lines[i + 1].startswith("£")):
            if re.search(r"GLASS|SWEET|DESSERT|SHERRY|PORT|ALCOHOL|SOFT|MAGNUM", l):
                section = "SKIP"
            elif _colour(l):
                section = _colour(l)
            continue
        if section == "SKIP" or not l.isupper() or "," not in l:
            continue
        price = next((x for x in lines[i + 1:i + 3] if re.fullmatch(r"£\s?\d[\d,]*(?:\.\d{1,2})?", x)), None)
        if not price or SMALL_OR_BIG.search(l):
            continue
        f = _fields(l)
        yi = next((j for j, x in enumerate(f) if re.search(rf"{YEAR}|\bN\.?V\.?\b", x)), None)
        if yi is None:
            continue
        kept = [x for x in f[yi + 1:] if not _regionish(x) and not re.fullmatch(COUNTRIES, x, re.I)]
        prod_i = next((j for j, x in enumerate(f) if j > yi and x in kept and re.search(r"^(?:DOMAIN|BODEGA|CH[AÂ]TEAU|"
                       r"QUINTA|TENUTA|CANTINA|WEINGUT|AGRICOLA|CAVE|MAISON|FAMILLE)|WINERY|ESTATE|VINEYARDS?$", x)), None)
        if prod_i is None:
            prod_i = next((j for j, x in enumerate(f) if j > yi and x in kept and not _wineish(x)), None)
        if prod_i is None:
            continue
        wine = ", ".join(f[:yi + 1] + [x for j, x in enumerate(f) if yi < j < prod_i])
        rows.append(_mkrow(venue_id, section, _caps(NV.sub(" ", YEAR_RX.sub(" ", wine))), _caps(f[prod_i]),
                           f"{l} {price}", _gbp(price), _vint(f[yi])))
    return rows


# --- The Pelican: .content blocks with <h3> section, .item .left 'Producer, Wine, ..., 2023' .right 'glass | bottle'
def b01_pelican(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for c in soup.select("div.content"):
        h = c.find(["h3", "h2"])
        sec = clean_space(h.get_text()) if h else ""
        col = _colour(sec)
        if not col:
            continue
        for it in c.select(".item"):
            left, right = it.select_one(".left"), it.select_one(".right")
            if not left or not right:
                continue
            body, pr = clean_space(left.get_text()), clean_space(right.get_text())
            if SMALL_OR_BIG.search(body):
                continue                                   # Paolo: no magnum
            price = _gbp(pr.split("|")[-1])
            b, v = _split_tail_year(body)
            f = _fields(b.rstrip(","))
            f = [x for x in f if not re.fullmatch(r"NV|N\.V\.", x)]
            kept, _ = _strip_tail_places(f)
            if len(kept) < 2 and len(f) >= 2:
                kept = f[:2]                               # 'Producer, Appellation, Region, Country'
            if len(kept) < 2:
                continue
            rows.append(_mkrow(venue_id, col, ", ".join(kept[1:]), kept[0], f"{body} | {pr}", price, v))
    return rows



# --- Hackstons: WooCommerce Store API blob (shops.woo_store_fetch) with full attributes
HACK_TYPES = {"red": "Red", "white": "White", "rosé": "Rosé", "rose": "Rosé", "sparkling": "Sparkling",
              "champagne": "Champagne", "orange": "Orange", "sweet": "Sweet & fortified", "fortified": "Sweet & fortified",
              "dessert": "Sweet & fortified", "port": "Sweet & fortified", "sherry": "Sweet & fortified"}


def b01_hackstons(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    for p in json.loads(raw)["products"]:
        a = {k: (v[0] if v else "") for k, v in (p.get("attributes") or {}).items()}
        sec = HACK_TYPES.get((a.get("Product Type") or "").strip().lower())
        if not sec or a.get("Pack Size", "1x75cl").replace(" ", "").lower() != "1x75cl":
            continue                                       # whisky/sake, cases, magnums, halves (Paolo)
        name = clean_space(p["name"])
        producer = clean_space(a.get("Producer") or "")
        if not producer or CASE_RX.search(name):
            continue
        wine = name
        for cand in (producer, re.sub(r"^(?:Ch[aâ]teau|Domaine|Bodegas?)\s+", "", producer)):
            wine = re.sub(rf"^{re.escape(cand)}\s*,?\s*", "", wine, flags=re.I)
        wine = _tidy(wine) or name
        price = int(p["price"]) / 10 ** int(p.get("minor") or 2) if p.get("price") else None
        v = a.get("Vintage") or ""
        rows.append(_mkrow(venue_id, sec, wine, producer, f"{name} | {v} | {p.get('price')}", price,
                           int(v) if v.isdigit() else None))
    return rows



# --- Paged HTML catalogues: follow rel="next" links (robots-checked, polite, capped)
MAX_HTML_PAGES = 40


def b01_paged_fetch(list_url: str) -> bytes:
    from urllib.parse import urljoin
    s = requests.Session()
    pages, url, seen = [], list_url, set()
    while url and url not in seen and len(pages) < MAX_HTML_PAGES:
        if pages:
            _sleep_for(url)
        seen.add(url)
        r = _get(url, s)
        r.raise_for_status()
        html = r.text
        if re.search(r"One moment, please|Just a moment|cf-challenge|captcha", html[:5000], re.I):
            from .shops import Blocked
            raise Blocked("bot challenge page")
        pages.append(html)
        soup = _soup(html.encode())
        nxt = soup.select_one('a[rel="next"], link[rel="next"]')
        if nxt is None:                                    # numbered links only: '?page=N+1'
            want = len(pages) + 1
            nxt = next((a for a in soup.select("a[href]")
                        if re.search(rf"[?&](?:page|p)={want}(?:&|$)", a["href"])), None)
        url = urljoin(url, nxt["href"]) if nxt and nxt.get("href") else None
    return json.dumps({"source": list_url, "pages": pages}, ensure_ascii=False).encode()


def _paged(raw: bytes) -> list:
    return [_soup(h.encode()) for h in json.loads(raw)["pages"]]


def b01_bottleapostle(venue_id: str, raw: bytes) -> list[WineRow]:
    """Bottle Apostle: .m-listing-item 'Wine 2020' <span sub-title>Producer<br>Region, Country</span> £price."""
    rows, seen = [], set()
    for soup in _paged(raw):
        for it in soup.select(".m-listing-item"):
            t = it.select_one("p.title")
            pr = it.select_one("p.price")
            if not t or not pr:
                continue
            sub = t.select_one(".sub-title")
            bits = [clean_space(x) for x in sub.stripped_strings] if sub else []
            if sub:
                sub.extract()
            name = clean_space(t.get_text())
            if not bits or name in seen:
                continue
            seen.add(name)
            if CASE_RX.search(name) or NOT_WINE_EN.search(name) or SMALL_OR_BIG.search(name):
                continue                                   # Paolo: no mixed cases, no halves
            producer, region = bits[0], (bits[1] if len(bits) > 1 else "")
            link = it.select_one("a.m-listing-item--link")
            sec = _section(name, region)
            rows.append(_mkrow(venue_id, sec, YEAR_RX.sub(" ", NV.sub(" ", name)), producer,
                               f"{name} | {producer} | {region} | {pr.get_text(strip=True)}",
                               _gbp(pr.get_text()), _vint(name), region=region or None))
    return rows



def b01_jeroboams(venue_id: str, raw: bytes) -> list[WineRow]:
    """Jeroboams: card h6 '2022 Merlot, Achaval Ferrer' + '£26.50 - Bottle (75 cl)'."""
    rows, seen = [], set()
    for soup in _paged(raw):
        for h in soup.select("h6[title]"):
            card = h.find_parent("a")
            if not card:
                continue
            title = clean_space(h.get("title") or h.get_text())
            ptxt = clean_space(" ".join(x.get_text(" ") for x in card.select("p")))
            m = re.search(r"£\s?([\d,]+(?:\.\d\d)?)\s*-\s*Bottle\s*\(75\s?cl\)", ptxt, re.I)
            if not m or title in seen or "," not in title:
                continue
            seen.add(title)
            if CASE_RX.search(title) or NOT_WINE_EN.search(title) or SMALL_OR_BIG.search(title):
                continue
            body, producer = title.rsplit(",", 1)
            v = _vint(body)
            wine = _tidy(re.sub(rf"^(?:{YEAR}|N\.?V\.?)\s+", "", body.strip()))
            rows.append(_mkrow(venue_id, _section(wine), wine, producer, f"{title} | {m.group(0)}",
                               _gbp(m.group(1)), v))
    return rows



# --- Dynamic Vines: producer pages 'Country  Region   Producer'; 'vintage  Cuvée  Grapes  £price' under
#     size headers ('75cl  1.5L  3L'); only the price that sits in the 75cl column is kept
DV_HEAD = re.compile(r"^\s*(france|italy|spain|portugal|germany|austria|slovenia|croatia|georgia|greece|hungary|"
                     r"czech\w*|slovakia|switzerland|england|south africa|australia|new zealand|chile|argentina|usa|"
                     r"lebanon|armenia|canada|mexico|uruguay|serbia|north macedonia|cyprus|turkey)\s{3,}(.+?)\s{3,}"
                     r"[\x08\s]*(\S.+?)\s*$", re.I)
DV_LINE = re.compile(rf"^[•\s]*(?P<y>{YEAR}|NV|MV)\s{{2,}}(?P<w>.+?)\s{{2,}}(?P<g>[^£]*?)\s*£\s?\d+(?:\.\d\d)?(?:\s+£\s?\d+(?:\.\d\d)?)*\s*$")
DV_SIZES = re.compile(r"(50cl|75cl|1\.5L|3L)")


def b01_dynamicvines(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    for page in _pdf_text(raw).split("\f"):
        lines = page.split("\n")
        producer = region = None
        for l in lines[:8]:
            m = DV_HEAD.match(l)
            if m:
                region, producer = clean_space(m.group(2)).title(), clean_space(m.group(3))
                break
        if not producer:
            continue
        cols, section = None, "Wine"
        for l in lines:
            e = l.expandtabs(8)
            sz = [(mm.group(1), mm.end()) for mm in DV_SIZES.finditer(e)]
            if sz and not re.search(r"£", e):
                cols = sz
            h = re.sub(r"(?<=\S) (?=\S)", "", l.split("\t")[0]).strip()
            if h and re.fullmatch(r"[A-Za-z]+", h) and len(h) < 25:
                section = _colour(h) or _colour_compact(h) or section
                if re.search(r"(?i)spirit|grappa|vermouth|cider", h):
                    section = "SKIP"
            m = DV_LINE.match(e)
            if not m or section == "SKIP":
                continue
            prices = [(float(pm.group(1)), pm.end()) for pm in re.finditer(r"£\s?(\d+(?:\.\d\d)?)", e)]
            price = None
            if cols and len(prices) == len(cols):
                price = dict(zip([c[0] for c in cols], [x[0] for x in prices])).get("75cl")
            elif cols:
                for val, end in prices:
                    if min(cols, key=lambda c: abs(c[1] - end))[0] == "75cl":
                        price = val
            elif len(prices) == 1:
                price = prices[0][0]
            if price is None:
                continue                                   # halves, magnums, 3L (Paolo)
            wine = clean_space(m.group("w"))
            y = m.group("y")
            rows.append(_mkrow(venue_id, section, wine, producer, clean_space(l), price,
                               int(y) if y.isdigit() else None, region=region,
                               grapes=clean_space(m.group("g") or "") or None))
    return rows



# --- Antidote: '❥white' headings, then 'vintage Wine   Producer   Region   price' columns; glasses (🍇) skipped
AD_LINE = re.compile(rf"^\s*(?P<y>{YEAR}|NV)\s+(?P<rest>.+?)\s+(?P<p>\d{{2,4}})\s*$")


def b01_antidote(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, section = [], None
    for page in _pages(raw):
        if section == "Orange":
            section = "Wine"                               # the amber page is followed by more whites, unheaded
        for l in page:
            st = l.strip()
            if st.startswith("❥"):
                h = st.lstrip("❥ ").lower()
                section = None if re.search(r"magnum|half|spirit|sake|cider|beer|non.?alc", h) else \
                    ({"bubbles": "Sparkling"}.get(h) or _colour(h) or "Wine")
                continue
            if not section or "🍇" in st:
                continue
            m = AD_LINE.match(l)
            if not m:
                continue
            f = [x for x in re.split(r"\s{2,}", m.group("rest").strip()) if x]
            if len(f) == 2:                                # producer and region run together
                pr, _, reg = f[1].rpartition(" ")
                f = [f[0], pr, reg]
            if len(f) < 3:
                continue
            y = m.group("y")
            rows.append(_mkrow(venue_id, section, f[0], f[1], clean_space(l), float(m.group("p")),
                               int(y) if y.isdigit() else None, region=f[2]))
    return rows


REGION_IMPORTERS = {
    **SHOP_IMPORTERS_B01,
    "b01_closmaggiore": b01_closmaggiore,
    "b01_noblerot": b01_noblerot,
    "b01_tencases": b01_tencases,
    "b01_blandford": b01_blandford,
    "b01_clarette": b01_clarette,
    "b01_2850": b01_2850,
    "b01_shepherd": b01_shepherd,
    "b01_portenoire": b01_portenoire,
    "b01_george": b01_george,
    "b01_peckham": b01_peckham,
    "b01_crispin": b01_crispin,
    "b01_aspen": b01_aspen,
    "b01_sager": b01_sager,
    "b01_godet": b01_godet,
    "b01_frame": b01_frame,
    "b01_pelican": b01_pelican,
    "b01_hackstons": b01_hackstons,
    "b01_bottleapostle": b01_bottleapostle,
    "b01_jeroboams": b01_jeroboams,
    "b01_dynamicvines": b01_dynamicvines,
    "b01_antidote": b01_antidote,
}

REGION_FETCHERS = {
    "b01_shopify": b01_shopify_fetch,
    "b01_paged": b01_paged_fetch,
}
