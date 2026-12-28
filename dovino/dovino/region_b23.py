"""Importers for batch 23 of Paolo's list of December 2026 (Palermo and Catania).

Sources are in sources_b23.json (ids ``n<census>_<slug>``). Every importer has
the usual signature ``fn(venue_id, raw) -> list[WineRow]`` and is registered in
``REGION_IMPORTERS`` under a ``b23_`` name. Shops reuse the generic fetchers of
shops.py (prestashop, woo_store, shopify), which are polite (robots.txt checked,
>= 1.5 s between requests). Paolo's per-venue exclusions (glasses, spirits,
beer, gift boxes, half bottles, ...) are applied in each importer;
pipeline.keep_row removes the rest.
"""
from __future__ import annotations

import json
import re
from urllib.parse import unquote

from .model import WineRow
from .shops import (_format, _is_not_wine, _looks_like_wine, _norm, _pdf_text, _row, _section_from_words,
                    _soup, shopify_fetch, woo_store)
from .textutil import clean_space, find_vintage, parse_price

YEAR = r"(?:19[4-9]\d|20[0-3]\d)"
YEAR_RX = re.compile(rf"(?<!\d){YEAR}(?!\d)")
GLASS_RX = re.compile(r"calice|calici|al bicchiere|by the glass|mescita|coravin", re.I)
SKIP_RX = re.compile(r"birr|beer|cocktail|distillat|spirit|liquor|amar[io]\b|grapp|whisk|\brum\b|\bgin\b|vodka|"
                     r"cognac|armagnac|calvados|analcol|dealcol|sidr|cider|soft drink|acqua\b|caff[eè]|bag ?in ?box|"
                     r"gastronom|rosoli", re.I)
FMT_TOKEN_RX = re.compile(r"\b(?:cl\.?\s*\d{2,3}|\d{2,3}\s*cl\.?|0[.,]\d{1,3}\s*(?:l|lt)\.?|\d(?:[.,]\d{1,2})?\s*(?:l|lt|litri)\b\.?|"
                          r"ml\s*\d{3,4}|\d{3,4}\s*ml)", re.I)


def _tidy(s: str | None) -> str:
    return clean_space(re.sub(r"^[\s,;:–—\-|·•*/]+|[\s,;:–—\-|·•*/]+$", "", s or ""))


def _strip(wine: str, *, producer: str | None = None, year: bool = True, fmt: bool = True) -> str:
    """Remove vintage, bottle-size tokens and the producer's name from a label."""
    w = wine
    if producer:
        w = re.sub(r"(?:\s+(?:di|by|de)\s+)?\b" + re.escape(producer) + r"\b", " ", w, flags=re.I)
    if year:
        w = YEAR_RX.sub(" ", w)
    if fmt:
        w = FMT_TOKEN_RX.sub(" ", w)
        w = re.sub(r"\b(?:magnum|jeroboam|balthazar|mathusalem)\b", " ", w, flags=re.I)
    w = re.sub(r"\(\s*\)|“\s*”|\"\s*\"", " ", w)
    w = re.sub(r"\s+[-–—]\s+(?=[-–—])", " ", w)
    w = re.sub(r"(?:\s*[-–—]\s*){2,}", " - ", w)
    return _tidy(w) or _tidy(wine)


def _cap(s: str | None) -> str | None:
    """'MARCO DE BARTOLI' -> 'Marco De Bartoli' (only for all-caps text)."""
    if not s:
        return s
    if s.upper() != s:
        return s
    out = []
    for w in s.lower().split():
        out.append("-".join(p[:1].upper() + p[1:] for p in w.split("-")))
    s2 = " ".join(out)
    s2 = re.sub(r"\b(Di|Del|Della|Dei|De|Da|Dal|Delle|E|Et|Du|Des|La|Le|Il|Fils|Frère|Soeur)\b",
                lambda m: m.group(1).lower() if m.start() else m.group(1), s2)
    s2 = re.sub(r"\b([DL])'(\w)", lambda m: m.group(1) + "'" + m.group(2).upper(), s2)
    s2 = re.sub(r"\b(Doc|Docg|Igt|Igp|Dop|Aoc|Bio)\b", lambda m: m.group(1).upper(), s2)
    return s2


# ==========================================================================
# 698 Enoteca Picone (PrestaShop, 'NAME 2021 PRODUCER' upper-case titles)
# ==========================================================================
DOSAGE_TAIL_RX = re.compile(r"^(.*\b(?:BRUT(?: NATURE)?|EXTRA BRUT|EXTRA DRY|PAS DOS[ÈÉE]|NON DOS[ÉÈE]|NATURE|DEMI-SEC|"
                            r"DOSAGGIO ZERO|DOLCE|SEC|ROS[ÉÈE]))\s+(?!BRUT\b|NATURE\b)(.+)$")
PICONE_LEAD_RX = re.compile(
    r"^(?:BRUT(?: NATURE)?|EXTRA BRUT|EXTRA DRY|NATURE|DOSAGGIO ZERO?|DEMI[- ]SEC|BLANC DE (?:BLANCS|NOIRS|MEUNIERS)|"
    r"PREMIER CRU|GRAND CRU|ROUGE|BLANC|CHINON (?:ROUGE|BLANC)|D[’']OLTREP[ÒO] PAVESE|BARBERA D'ASTI|MOULIS EN M[ÉE]DOC|"
    r"PAUILLAC|SAINT EST[ÈE]PHE|MARGAUX|SAINT[- ]JULIEN|POMEROL|SAINT[- ][ÉE]MILION)\s+")


def _presta_items(raw: bytes):
    soup = _soup(raw)
    for blk in soup.select("section[data-cat]") or [soup]:
        cat = blk.get("data-cat") or ""
        for a in blk.select("article.js-product-miniature, article.product-miniature"):
            t = a.select_one(".product-title")
            if not t:
                continue
            pe = a.select_one("[itemprop=price], .product-price, .price")
            price = parse_price(pe.get("content") or pe.get_text()) if pe is not None else None
            link = t.find("a")
            b = a.select_one(".product-brand")
            yield {"cat": cat, "title": clean_space(t.get_text(" ")), "price": price,
                   "href": link.get("href", "") if link else "", "classes": " ".join(a.get("class", [])),
                   "brand": clean_space(b.get_text()) if b else None,
                   "short": clean_space(a.select_one(".product-description-short").get_text(" "))
                   if a.select_one(".product-description-short") else ""}


def b23_picone(venue_id: str, raw: bytes) -> list[WineRow]:
    items = list(_presta_items(raw))
    split = []
    for it in items:
        t = re.sub(rf"({YEAR})(?=[A-Z])", r"\1 ", it["title"])     # '2021CASA GRAZIA'
        t = re.sub(r"\s+'\d{2}$", "", t)
        it["t"] = t
        m = list(YEAR_RX.finditer(t))
        prod = None
        if m:
            prod = _tidy(t[m[-1].end():])
            wine = _tidy(t[:m[-1].start()] + " " + t[m[-1].end():m[-1].end()]) if prod else t
        else:
            md = DOSAGE_TAIL_RX.match(t) or re.match(r"^(.+?)\s+(CANTI?NA \w+)$", t)
            if md:
                wine, prod = md.group(1), md.group(2)
            else:
                wine = t
        it["wine"], it["prod"] = wine, prod
        split.append(it)
    # producers learnt from dated titles finish the undated ones ('TORRETTE ANSELMET')
    known = sorted({re.sub(r"\s+MAGNUM$", "", it["prod"]) for it in split if it["prod"]}, key=len, reverse=True)
    rows = []
    for it in split:
        title, wine, prod = it["t"], it["wine"], it["prod"]
        if SKIP_RX.search(title) or _is_not_wine(title) or re.search(r"CL\.?\s*70|\bCHARTREUSE\b", title):
            continue
        if not prod:
            for k in known:
                if title.endswith(" " + k) and len(k) < len(title) - 3:
                    wine, prod = title[:-len(k)], k
                    break
        fmt = _format(title)
        if prod:
            while True:                       # descriptors printed after the vintage belong to the wine
                md = PICONE_LEAD_RX.match(prod)
                if not md or md.end() >= len(prod):
                    break
                wine, prod = wine + " " + md.group(0).strip(), prod[md.end():].strip()
            if prod in ("BRUT", "BLANC DE BLANCS", "DE BLANCS", "DE NOIRS") or PICONE_LEAD_RX.fullmatch(prod + " "):
                wine, prod = wine + " " + prod, None
        if prod:
            prod = FMT_TOKEN_RX.sub("", prod).strip()
            if re.search(r"\bMAGNUM$", prod):
                prod = prod[:-6].strip()
            prod = re.sub(r"^(?:\d{2}\s+)", "", prod)
            prod = prod.replace("CANTNA", "CANTINA")
        wine = _strip(re.sub(r"^(?:SPUMANTE)\s+", "", wine)) if not wine.startswith("SPUMANTE ") else _strip(wine[9:])
        sec = _section_from_words(it["cat"])
        if sec == "Vini":
            sec = _section_from_words(it["classes"], title)
        if re.search(r"\b(?:ROSATO|ROS[ÉÈE])\b", title) and sec != "Champagne":
            sec = "Rosati" if sec not in ("Bollicine",) else sec
        r = _row(venue_id, sec, _cap(wine), _cap(prod), f"{it['title']} | {it['cat']} | {it['price']}",
                 price=it["price"], vintage_src=title, fmt=fmt if fmt != 750 else None)
        rows.append(r)
    return rows


# ==========================================================================
# 704 Millesuoli (PrestaShop, 'Producer - Wine - 2021 - 75 cl', brand = producer)
# ==========================================================================
def b23_millesuoli(venue_id: str, raw: bytes) -> list[WineRow]:
    rows = []
    for it in _presta_items(raw):
        title = it["title"]
        if re.search(r"\bbox\b|degustazion|selezione|confezion|kit\b", title, re.I) or _is_not_wine(title):
            continue
        parts = [p.strip() for p in re.split(r"\s+-\s+", title) if p.strip()]
        prod = it["brand"] or (parts[0] if len(parts) > 2 else None)
        rest = [p for p in parts if p != prod and not re.fullmatch(rf"{YEAR}|s\.?a\.?|\d+[.,]?\d*\s*(?:cl|l|lt|ml)", p, re.I)]
        wine = _strip(" ".join(rest) or title, producer=prod)
        sec = _section_from_words(it["cat"])
        if sec == "Vini":
            sec = _section_from_words(title)
        rows.append(_row(venue_id, sec, wine, prod, f"{title} | {it['cat']} | {it['price']}", price=it["price"],
                         vintage_src=title, fmt_src=title))
    return rows


# ==========================================================================
# 699 Bottiglieria del Massimo, 709 Badalamenti (WooCommerce Store API)
# ==========================================================================
def _woo_attr(p: dict, rx: str) -> str | None:
    for k, v in (p.get("attributes") or {}).items():
        if re.search(rx, k, re.I) and v:
            return clean_space(v[0])
    return None


def _woo_rows(venue_id: str, raw: bytes, keep_cat) -> list[WineRow]:
    prods = json.loads(raw)["products"]
    rows = []
    for p in prods:
        name = clean_space(p["name"])
        cats = p.get("categories") or []
        if not keep_cat(cats) or _is_not_wine(name) or SKIP_RX.search(name):
            continue
        fmt_attr = _woo_attr(p, r"formato") or ""
        fmt = _format(fmt_attr.replace("ml ", "") + " ml" if fmt_attr.startswith("ml ") else fmt_attr + " " + name)
        if fmt_attr.startswith("ml "):
            fmt = int(re.sub(r"\D", "", fmt_attr) or 750)
        m = re.search(r"litri\s*(\d+)", name, re.I)
        if m:
            fmt = int(m.group(1)) * 1000
        if fmt == 700 or fmt < 500:
            continue
        prod = _woo_attr(p, r"produttore|cantina") or (p.get("brands") or [None])[0]
        annata = _woo_attr(p, r"annata")
        wine = name
        if prod:
            wine = re.sub(r"(?i)\b" + re.escape(prod) + r"\b", " ", wine)
            first = prod.split()[-1]            # 'Marchesi Antinori' -> also drop 'Antinori'
            if len(first) > 3:
                wine = re.sub(r"(?i)(?:[-–]\s*)?\b" + re.escape(first) + r"\b", " ", wine)
            if _norm(prod).startswith("tasca d"):
                wine = re.sub(r"(?i)tasca d[’']almerita", " ", wine)
            prod = _cap(prod) if prod.isupper() else prod
        wine = re.sub(r"[“”\"]", "", _strip(wine)).strip()
        if not re.sub(r"(?i)\d{4}|magnum|\W", "", wine):
            wine = _strip(name)                  # 'Ornellaia 2019': the label is the estate's name
        vint = find_vintage(name) or (int(annata) if annata and re.fullmatch(YEAR, annata) else None)
        price = int(p["price"]) / (10 ** int(p.get("minor") or 2)) if p.get("price") else None
        sec = _section_from_words(" ".join(c for c in cats if c not in ("Vini", "Offerte", "Vini Naturali")))
        if sec == "Vini":
            sec = _section_from_words(name, p.get("short", ""))
        r = _row(venue_id, sec, wine, prod, f"{name} | {', '.join(cats)} | {p.get('price')}", price=price or None,
                 vintage_src=str(vint or ""), fmt=fmt)
        if not p.get("in_stock", True):
            r.flags.append("sold_out")
        rows.append(r)
    return rows


def b23_bottiglieria(venue_id: str, raw: bytes) -> list[WineRow]:
    def keep(cats):
        return any(re.search(r"^Vini|Champagne", c) for c in cats) and not any(
            re.search(r"Distillat|Liquor|Whisk|Gin|Rum|Birr|Confezione|Party|Accessori|Vermouth|Bitter|Amari|Grappa|"
                      r"Cognac|Dispensa|Pasticceria|Sciropp|Soft|Toniche", c) for c in cats)
    return _woo_rows(venue_id, raw, keep)


def b23_badalamenti(venue_id: str, raw: bytes) -> list[WineRow]:
    return _woo_rows(venue_id, raw, lambda cats: any(re.search(r"^Vino", c) for c in cats))


# ==========================================================================
# 722 Enoteca Treggì (Shopify, vendor = producer unless it is the shop)
# ==========================================================================
def b23_treggi(venue_id: str, raw: bytes) -> list[WineRow]:
    d = json.loads(raw)
    rows = []
    for p in d.get("products", []):
        title = clean_space(p["title"])
        ptype = p.get("type") or ""
        tags = p.get("tags") or []
        if isinstance(tags, str):
            tags = [t.strip() for t in tags.split(",")]
        if not re.search(r"vino|spumante|champagne|franciacorta", ptype, re.I) or re.search(r"dolce", ptype, re.I) \
                or _is_not_wine(title) \
                or re.search(r"cassetta|confezion|box|\bset\b", title, re.I):
            continue
        if _format(title) == 700:
            continue
        vendor = clean_space(p.get("vendor") or "")
        prod = vendor if vendor and "treggi" not in _norm(vendor) else None
        wine = title
        m = re.search(r"\s+[-–]\s+([^-–]+)$", title)
        if m and (not prod or _norm(m.group(1)).strip() in _norm(prod) or _norm(prod) in _norm(m.group(1))):
            prod = prod or m.group(1).strip()
            wine = title[:m.start()]
        if not prod:
            tag = next((t for t in tags if re.search(r"azienda|cantina|tenuta|cantine|feudo|baglio", t, re.I)), None)
            if tag:
                prod = re.sub(r"^Azienda Agricola\s+", "", tag)
                wine = re.sub(r"\s+di\s+(?:Azienda\s+)?Agricola\s+.*$|\s+di\s+" + re.escape(tag) + r".*$", "", wine)
        if prod:
            wine = _strip(wine, producer=prod)
            short = prod.split()[-1]
            if len(short) > 3 and len(wine.split()) > 1:
                wine = _tidy(re.sub(r"(?:\s+di)?\s+\b" + re.escape(short) + r"\b\s*$", "", wine, flags=re.I)) or wine
        else:
            wine = _strip(wine)
        wine = re.sub(r"\s+Astucciat[oa]\b", "", wine, flags=re.I)
        sec = _section_from_words(ptype)
        if sec == "Vini":
            sec = _section_from_words(re.sub(r"(?i)dolcetto", "rosso", title), " ".join(tags) if len(tags) < 4 else "")
        for v in p.get("variants") or []:
            price = parse_price(v.get("price") or "") or None
            rows.append(_row(venue_id, sec, wine, prod, f"{title} | {vendor} | {ptype} | {v.get('price')}",
                             price=price, vintage_src=title, fmt_src=title))
            break
    return rows


# ==========================================================================
# 720 Nelson Sicily (PrestaShop; 'Label Denomination DOC Producer 75 cl',
# long titles cut with '...': the rest is read from the product URL slug)
# ==========================================================================
def _ascii_tokens(s: str) -> list[str]:
    return [t for t in re.split(r"[^a-z0-9]+", _norm(s)) if t]


NELSON_MARK_RX = re.compile(r"\b(?:DOCG?|IGT|IGP|DOP|D\.O\.C\.G?\.?)\b", re.I)
NELSON_SKIP_RX = re.compile(r"mandorla|selezione completa|bottiglie|forziere|caff[eè]|\bgr\b|confezion|cassett|"
                            r"degustazion|\bkit\b|\bbox\b", re.I)
NELSON_NOT_PROD = re.compile(r"^(?:vino|spumante|biologico|bio|riserva|classico|superiore|brut|extra|nature|"
                             r"metodo|frizzante|rosso|bianco|rosato|dolce|secco|semisecco|\d+)$", re.I)


def _slug_title(tokens: list[str]) -> str:
    out = " ".join(t.capitalize() for t in tokens)
    out = re.sub(r"\b([DL]) (\w)", lambda m: m.group(1) + "'" + m.group(2).upper(), out)
    out = re.sub(r"\b(Di|Del|Della|De|Delle|Dei|E)\b", lambda m: m.group(1).lower() if m.start() else m.group(1), out)
    return re.sub(r"\b(Doc|Docg|Igt|Igp|Dop)\b", lambda m: m.group(1).upper(), out)


def b23_nelson(venue_id: str, raw: bytes) -> list[WineRow]:
    items = []
    for it in _presta_items(raw):
        vis = it["title"]
        slug = unquote(it["href"].rsplit("/", 1)[-1]).removesuffix(".html")
        cat = it["href"].split("/")[3] if it["href"].count("/") >= 4 else ""
        st = slug.split("-")[1:]
        while st and re.fullmatch(r"\d{8,}", st[-1]):
            st.pop()
        full = vis
        if vis.endswith("..."):
            head = vis[:-3].rstrip()
            ht = _ascii_tokens(head)
            if st[:len(ht)] == ht:
                full = head + " " + _slug_title(st[len(ht):])
            else:
                full = head
        full = clean_space(full)
        items.append((it, full, cat))
    # producers: what follows the denomination mark ('... Etna Bianco DOC Wiegner 75 cl')
    def tail(full):
        core = re.sub(r"\s*\b\d+(?:[.,]\d+)?\s*(?:cl|ml|l)\b.*$|(?<=[a-z])\d+\s*(?:cl|ml)\b.*$", "", full, flags=re.I)
        ms = list(NELSON_MARK_RX.finditer(core))
        if not ms:
            return core, None
        t = core[ms[-1].end():].strip()
        toks = t.split()
        while toks and NELSON_NOT_PROD.match(toks[0]):
            toks.pop(0)
        return core, (" ".join(toks) or None)
    known = set()
    for it, full, cat in items:
        prod = tail(full)[1]
        if prod and len(prod) > 2:
            known.add(prod)
    known = sorted(known, key=len, reverse=True)
    rows = []
    for it, full, cat in items:
        if NELSON_SKIP_RX.search(full) or NELSON_SKIP_RX.search(it["href"]) or _is_not_wine(full) or SKIP_RX.search(full):
            continue
        core, prod = tail(full)
        wine = core
        if prod:
            wine = core[:core.rfind(prod)] if core.rfind(prod) > 0 else core
        else:
            m = re.search(r"\b(?:Azienda Agricola|Cantina|Cantine|Tenute?|Feudo|Baglio)\s+[A-Z][\w'’]+(?:\s+[A-Z][\w'’]+)?$|"
                          r"\bVino di Anna$", core)
            if m:
                prod, wine = m.group(0), core[:m.start()]
            else:
                for k in known:
                    if core.endswith(" " + k):
                        prod, wine = k, core[:-len(k)]
                        break
        if prod:
            prod = re.sub(r"^Azienda Agricola\s+", "", prod)
        wine = _strip(wine)
        fmt = _format(full)
        if fmt < 500 or fmt == 700:
            continue
        sec = _section_from_words(cat.replace("-", " ")) if cat not in ("bere", "vini", "tutti-i-prodotti",
                                                                         "offerte-del-mese") else "Vini"
        if sec == "Vini":
            sec = _section_from_words(re.sub(r"(?i)nero d.avola|cerasuolo di vittoria", "rosso", full), it["short"])
        rows.append(_row(venue_id, sec, wine, prod, f"{full} | {cat} | {it['price']}", price=it["price"],
                         vintage_src=full, fmt=fmt))
    return rows


# ==========================================================================
# 701 L'Ottava Nota (PDF: 'Producer – Place' line, then '• Wine   2021   45')
# ==========================================================================
OTTAVA_ITEM_RX = re.compile(rf"^\s*•\s*(.+?)\s{{2,}}({YEAR}|s\.?\s?a\.?)\s+(\d{{1,4}}(?:[.,]\d{{2}})?)\s*$", re.I)


ITALY_REGION_RX = re.compile(r"^(?:Sicilia|Piemonte|Lombardia|Veneto|Toscana|Abruzzo|Trentino(?:[- ]Alto Adige)?|Alto Adige|"
                             r"Friuli(?: Venezia Giulia)?|Campania|Puglia|Calabria|Sardegna|Marche|Umbria|Lazio|Liguria|"
                             r"Emilia(?:[- ]Romagna)?|Basilicata|Molise|Valle d.Aosta)\b", re.I)


def b23_ottava(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = _pdf_text(raw).split("\n")
    start = next((i for i, l in enumerate(lines) if l.strip() == "Spumanti"), 0)
    rows, section, producer = [], "Bollicine", None
    for i in range(start, len(lines)):
        line = lines[i]
        st = line.strip()
        if not st:
            continue
        m = OTTAVA_ITEM_RX.match(line)
        if m:
            wine, vint, price = m.group(1), m.group(2), parse_price(m.group(3))
            if re.search(r"\s-\s.*,", wine):          # 'Producer - Place, Wine' typed as an item
                left = _tidy(wine.split(" - ")[0])
                if not (left.startswith("Tenuta ") and producer):
                    producer = left
                if not re.search(r"\(\w\w\)|C[ôo]te ", wine):  # 'Valentini - Colline Pescaresi, Loreto Aprutino'
                    continue
                wine = wine.rsplit(",", 1)[1]
            if not GLASS_RX.search(wine):
                rows.append(_row(venue_id, section, _tidy(wine), producer, st, price=price,
                                 vintage_src=vint if re.match(r"\d", vint) else "", fmt_src=wine))
            continue
        if re.match(r"^\s{20,}\S", line) and len(st) < 45:      # centred heading
            if re.search(r"spumant|champagne|bianc|rosat|ross|dolc|passit|dessert", st, re.I) \
                    and not re.search(r"wine", st, re.I):
                section = _section_from_words(st)
                if re.search(r"spumant", st, re.I):
                    section = "Bollicine"
            continue
        if st.startswith("(") or "•" in st:
            continue
        nxt = next((l for l in lines[i + 1:] if l.strip()), "")
        if "•" in nxt:
            cand = _tidy(re.split(r"\s+[-–—]\s*|\s*[-–—]\s+", re.sub(r"\(continua\)", "", st))[0])
            cand = re.sub(r",\s*(?:Tenuta\b|Marsala|Sclafani).*$", "", cand)
            if not ITALY_REGION_RX.match(cand):
                producer = cand
    return rows


# ==========================================================================
# 713 Bisso Bistrot (PDF: 'NAME DENOM - PRODUCER, Place, Region (2024) |'
# then 'Calice € 5,00 | Bottiglia € 20,00')
# ==========================================================================
def b23_bisso(venue_id: str, raw: bytes) -> list[WineRow]:
    lines = [l.strip() for l in _pdf_text(raw, layout=False).split("\n")]
    rows, section = [], ""
    for i, line in enumerate(lines):
        if re.match(r"^(?:VINI|BOLLICINE|CHAMPAGNE|SPUMANT|ROSAT|DOLCI|PASSIT)\b.*(?:/|WINE)", line, re.I) or \
                re.fullmatch(r"(?:BOLLICINE|CHAMPAGNE|ROSATI)[^|]*", line):
            section = _section_from_words(line.split("/")[0])
            continue
        m = re.match(r"^(.+?)\s*-\s*([^,]+),(.*)\((\d{4}|s\.?a\.?|n\.?v\.?)\)\s*\|?\s*$", line, re.I)
        if not m:
            continue
        nxt = next((l for l in lines[i + 1:i + 3] if "€" in l), "")
        mb = re.search(r"Bottiglia(?:\s+promo)?\s*€\s*([\d.,]+)", nxt, re.I)
        if not mb:
            continue
        wine, prod = m.group(1), m.group(2)
        if re.search(r"magnum|\[1,5", wine, re.I):
            continue
        wine = re.sub(r"\[.*?\]", "", wine)
        rows.append(_row(venue_id, section, _cap(_tidy(wine)), _cap(_tidy(prod)), f"{line} {nxt}",
                         price=parse_price(mb.group(1)), vintage_src=m.group(4)))
    return rows


# ==========================================================================
# 718 Bricco & Bacco (PDF table: wine | grapes | producer ('-' = as above) |
# region | price; '*' = price depends on the vintage)
# ==========================================================================
def b23_bricco(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, section, producer = [], "", None
    for line in _pdf_text(raw).split("\n"):
        st = line.strip()
        if not st:
            continue
        if re.fullmatch(r"[A-Z ]{4,}", st) and not re.search(r"C A R T A", st):
            section = _section_from_words(st.replace("PROSECCO", "BOLLICINE"))
            if "ROSS" in st:
                section = "Rossi"
            elif "BIANCH" in st:
                section = "Bianchi"
            continue
        cols = re.split(r"\s{2,}", st)
        if len(cols) < 5 or not re.fullmatch(r"\d{1,4}|\*", cols[-1]):
            continue
        wine, grapes, prod = cols[0], cols[1], cols[2]
        if prod != "-":
            producer = prod
        if GLASS_RX.search(wine) or SKIP_RX.search(wine):
            continue
        price = None if cols[-1] == "*" else float(cols[-1])
        rows.append(_row(venue_id, section, _tidy(wine.replace("“", "").replace("”", "")), producer, st,
                         price=price, grapes=grapes.replace("|", ", "), region=cols[3]))
    return rows


# ==========================================================================
# 729 Radica (PDF: 'Producer (Place)' line, then 'Wine (grapes) 13° 40€';
# sparkling and Champagne lines carry the house in the label)
# NOT USED: radicarestaurant.it answers with a bot check now and then, so 729 is
# not in sources_b23.json. Kept for a later try.
# ==========================================================================
RADICA_HOUSES = ("Le Marchesine", "Pol Roger", "Bruno Paillard", "Bortolomiol", "Cusumano", "Le Casematte", "Deutz",
                 "Louis Roederer", "Lombardo", "Murgo", "Terrazze dell'etna", "Terrazze del'etna", "Berlucchi")


def b23_radica(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, section, producer, pending = [], "", None, None
    seen = set()
    lines = [l.strip() for l in _pdf_text(raw).split("\n")]
    for line in lines:
        if not line:
            continue
        up = line.upper()
        if re.fullmatch(r"(?:SICILIA|ITALIA|FRANCIA|VINI|SPUMANTE E)", up):
            continue
        if re.fullmatch(r"(?:ROSSO|ROSSI|BIANCHI|BIANCO|ROSE|ROSÈ|ROSATI|FRIZZANTI|METODO CLASSICO|PROSECCO|"
                        r"CHAMPAGNE|DOLCI|PASSITI)", up):
            section = {"ROSSO": "Rossi", "ROSSI": "Rossi", "BIANCHI": "Bianchi", "BIANCO": "Bianchi", "ROSE": "Rosati",
                       "ROSÈ": "Rosati", "ROSATI": "Rosati", "FRIZZANTI": "Frizzanti", "METODO CLASSICO": "Bollicine",
                       "PROSECCO": "Bollicine", "CHAMPAGNE": "Champagne"}.get(up, _section_from_words(line))
            if section in ("Bollicine", "Champagne"):
                producer = None
            continue
        if re.fullmatch(r"\d{1,4}\s*€", line):
            pending = parse_price(line)
            continue
        mp = re.search(r"\s(\d{1,4})\s*€\s*$", line)
        is_wine = bool(mp) or "°" in line
        if not is_wine:
            producer = _tidy(re.sub(r"\s*\(.*?\)\s*$", "", line))
            producer = _cap(producer) if producer.isupper() else producer
            pending = None if pending is None else pending
            continue
        price = parse_price(mp.group(1)) if mp else pending
        pending = None
        wine = line[:mp.start()] if mp else line
        wine = re.sub(r"\s*\d{1,2}(?:[.,]\d)?\s*°(?:\s*-\s*\d{1,2}°)?", " ", wine)
        prod = producer
        if section in ("Bollicine", "Champagne"):
            prod = None
            for h in RADICA_HOUSES:
                if re.search(r"^[“\"]?" + re.escape(h) + r"\b", wine, re.I):
                    prod = h.replace("del'etna", "dell'etna").replace("dell'etna", "dell'Etna")
                    wine = re.sub(r"^[“\"]?" + re.escape(h) + r"\s*[”\"]?", "", wine, flags=re.I)
                    break
            wine = re.sub(r"[“”\"]", " ", wine)
            mt = re.search(r"\s([A-ZÀ-Ý][A-ZÀ-Ý'’\- ]{3,})\s*(?:\(.*\))?\s*$", wine)
            if not prod and mt and not re.search(r"BRUT|CUV[ÉE]E|EXTRA", mt.group(1)):
                prod = _cap(mt.group(1).strip()).replace("Lauret-Perrier", "Laurent-Perrier")
                wine = wine[:mt.start()] + (wine[mt.end():] if False else "")
            if section == "Bollicine" and re.search(r"\(Franciacorta\)", wine) and not prod:
                prod = None
        grapes = None
        mpar = re.search(r"\(([^)]*)\)?\s*$", wine.strip()) or re.search(r"\(([^)]*)\)", wine)
        if mpar:
            inner = mpar.group(1)
            if re.search(r"\b(?:DOCG?|IGT|IGP|DOP|Etna|Franciacorta|Bolgheri|Cerasuolo|Moscato di|Primitivo di)\b", inner, re.I):
                wine = wine[:mpar.start()] + " " + inner + " " + wine[mpar.end():]
            else:
                grapes = _tidy(re.sub(r"\s*\d+\s*$", "", inner)) or None
                wine = wine[:mpar.start()] + " " + wine[mpar.end():]
        if prod:
            wine = re.sub(r"\s*[–-]\s*" + re.escape(prod) + r"\b", " ", wine, flags=re.I)
        wine = _strip(re.sub(r"[“”\"]", "", wine), fmt=False)
        key = (_norm(wine), _norm(prod or ""))
        if key in seen:              # the same bottle listed under two sparkling headings
            continue
        seen.add(key)
        rows.append(_row(venue_id, section, wine, prod, line, price=price, vintage_src=line, grapes=grapes))
    return rows


# ==========================================================================
# 703 Enoteca Brillo (PDF table with wrapped cells: producer | label |
# vintage | grapes | glass | bottle). Read with word positions (pdfplumber,
# installed by the workflow); every word joins the nearest producer row.
# ==========================================================================
def _plumber_pages(raw: bytes):
    import io
    import pdfplumber                                   # installed by the workflow
    with pdfplumber.open(io.BytesIO(raw)) as pdf:
        for page in pdf.pages:
            yield page.extract_words(keep_blank_chars=False, use_text_flow=False)


BRILLO_SECTION_RX = re.compile(r"^(?:VINI\s+)?(BOLLICINE|BIANCHI|ROSATI|ROSSI|VINI DA DESSERT)\b")


def b23_brillo(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, section = [], ""
    for words in _plumber_pages(raw):
        lines: dict[int, list] = {}
        for w in words:
            key = next((k for k in lines if abs(k - w["top"]) <= 2.5), None)
            lines.setdefault(key if key is not None else round(w["top"]), []).append(w)
        tops = sorted(lines)
        events = []                       # (top, kind, payload)
        for t in tops:
            ws = sorted(lines[t], key=lambda w: w["x0"])
            text = " ".join(w["text"] for w in ws)
            m = BRILLO_SECTION_RX.match(text)
            if m and text.upper() == text:
                events.append((t, "section", "Dolci" if "DESSERT" in m.group(1) else _section_from_words(m.group(1))))
                for w in ws:
                    w["_heading"] = True
                continue
            if ws[0]["x0"] < 62 and not re.match(r"Cantina/", ws[0]["text"]):
                prod, last = [ws[0]], ws[0]
                for w in ws[1:]:
                    if w["x0"] - last["x1"] > 8 or w["x0"] > 262:
                        break
                    prod.append(w)
                    last = w
                events.append((t, "row", " ".join(w["text"] for w in prod), {id(w) for w in prod}))
        # a producer written on two lines ('Tenuta di Trinoro -' / 'Franchetti') is one row
        merged = []
        for e in events:
            if merged and e[1] == "row" and merged[-1][1] == "row" and (
                    (e[0] - merged[-1][0] < 26 and re.search(r"(?:-|\be)$", merged[-1][2])) or
                    (e[0] - merged[-1][0] < 14 and (len(lines[e[0]]) == len(e[3])
                                                    or len(lines.get(merged[-1][0], ())) == len(merged[-1][3])))):
                p = merged.pop()
                merged.append(((p[0] + e[0]) / 2, "row", p[2] + " " + e[2], p[3] | e[3]))
            else:
                merged.append(e)
        events = merged
        anchors = [e for e in events if e[1] == "row"]
        if not anchors:
            for e in events:
                section = e[2]
            continue
        cells = {i: {"name": [], "year": [], "grapes": [], "glass": [], "bottle": []} for i in range(len(anchors))}
        for t in tops:
            for w in lines[t]:
                if w.get("_heading") or any(id(w) in a[3] for a in anchors):
                    continue
                i = min(range(len(anchors)), key=lambda k: abs(anchors[k][0] - w["top"]))
                if abs(anchors[i][0] - w["top"]) > 30:
                    continue
                x = w["x0"]
                col = "name" if 140 <= x < 262 else "year" if x < 300 and x >= 262 else "grapes" if 300 <= x < 430 \
                    else "glass" if 430 <= x < 480 else "bottle" if x >= 480 else None
                if col:
                    cells[i][col].append((w["top"], w["x0"], w["text"]))
        evs = sorted(events, key=lambda e: e[0])
        ai = 0
        for e in evs:
            if e[1] == "section":
                section = e[2]
                continue
            c = cells[ai]
            ai += 1
            name = " ".join(x[2] for x in sorted(c["name"]))
            name = re.sub(r"\s*-?\s*(?:minimo\s+)?\d+\s*mesi(?:\s+min\.?)?", "", name, flags=re.I)
            name = re.sub(r"\s*-\s*$", "", _tidy(name))
            bottle = " ".join(x[2] for x in sorted(c["bottle"]))
            year = " ".join(x[2] for x in c["year"])
            if not name or "magnum" in name.lower() or section == "Dolci":   # dessert wines: by the glass only
                continue
            glass_txt = " ".join(x[2] for x in sorted(c["glass"]))
            price = parse_price(bottle) if re.search(r"\d", bottle) else None
            glass = parse_price(glass_txt) if price is None and re.search(r"\d", glass_txt) else None
            rows.append(_row(venue_id, section, name, _tidy(e[2]), f"{e[2]} | {name} | {year} | {glass_txt} | {bottle}",
                             price=price, glass=glass, vintage_src=year, grapes=_tidy(" ".join(x[2] for x in sorted(c["grapes"]))) or None))
    return rows


# ==========================================================================
# 708 CR21 Bistrot (PDF: 'Producer – Wine, grapes   € glass   € bottle',
# long lines wrap without a price; desserts and pairings are by the glass)
# ==========================================================================
CR21_PRICE_RX = re.compile(r"€\s*(\d{1,4},\d{2})")


def b23_cr21(venue_id: str, raw: bytes) -> list[WineRow]:
    rows, section = [], ""
    items: list[list] = []                 # [text, prices, header producer]
    pending, header = None, None
    for line in _pdf_text(raw).split("\n"):
        st = line.strip()
        if not st or re.search(r"CAL\./GL|BOTT\./BTL", st):
            continue
        if re.search(r"WINE PAIRING|DOLCI ESPERIENZE|DESSERTS", st):
            break
        mh = re.match(r"^(BOLLICINE|VINI BIANCHI|VINI ROSATI|VINI ROSSI|CHAMPAGNE)\b", st)
        if mh or (st.upper() == st and not CR21_PRICE_RX.search(st)):
            pending = header = None
            if mh:
                section = _section_from_words(mh.group(1))
            items.append(["", [], None, section])
            continue
        prices = CR21_PRICE_RX.findall(st)
        text = _tidy(CR21_PRICE_RX.sub(" ", st))
        if prices:
            if pending:
                text, pending = pending + " " + text, None
            items.append([text, prices, header, section])
            header = None
        elif re.fullmatch(r"[A-Z][\w'’ ]+\([A-Z][\w ]+\)", text):      # 'Abbazia Santa Anastasia (Castelbuono)'
            header = _tidy(re.sub(r"\(.*\)", "", text))
        elif re.search(r"\s[-–]\s", text) and re.search(r"[-–,]$", st):    # entry whose price is on the next line
            pending = st
        elif items and items[-1][1]:
            items[-1][0] += " " + text
    for text, prices, hdr, sec in items:
        if not prices:
            continue
        if hdr:
            prod, rest = hdr, text
        else:
            parts = re.split(r"\s+[-–]\s+|,\s+", text, maxsplit=1)
            if len(parts) < 2:
                continue
            prod, rest = parts
        wine, _, grapes = rest.partition(", ")
        if re.fullmatch(r"(?:DOCG?|IGT|IGP|Champagne)\b.*", grapes, re.I):
            wine, grapes = f"{wine} {grapes}", ""
        wine = re.sub(r"\s*-\s+", " ", wine) if re.search(r"Saint\s*-\s+", wine) else wine
        rows.append(_row(venue_id, sec, _tidy(wine), _tidy(prod), f"{text} | {' | '.join(prices)}",
                         price=parse_price(prices[-1]), grapes=_tidy(grapes) or None))
    return rows

# ==========================================================================
# 705 Quattro Mani (home page: h4.v-cantina producer, div.vino with the
# label in <b> and the bottle price in span.p)
# ==========================================================================
def b23_quattromani(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for col in soup.select("div.vcol"):
        h = col.find("h3")
        sec = clean_space(h.get_text()) if h else ""
        for grp in col.select(".v-gruppo"):
            hc = grp.select_one(".v-cantina")
            prod = clean_space(hc.get_text()) if hc else None
            for v in grp.select(".vino"):
                b = v.find("b")
                if b is None:
                    continue
                for x in b.select(".v-calice"):
                    x.decompose()
                name = clean_space(b.get_text(" "))
                pe = v.select_one(".p")
                u = v.select_one(".u")
                grapes = clean_space(u.get_text()) if u else ""
                grapes = re.sub(r"\s*·\s*\d+(?:[.,]\d)?°.*$", "", grapes)
                if not name or SKIP_RX.search(name):
                    continue
                vsec = _section_from_words(grapes + " " + name) if "bollic" in _norm(sec) or "rosat" in _norm(sec) \
                    else ""
                if vsec in ("", "Vini") or (vsec not in ("Bollicine", "Champagne", "Rosati")):
                    vsec = "Rossi" if sec.lower().startswith("rossi") else "Bianchi"
                rows.append(_row(venue_id, vsec, name, _cap(prod), f"{prod} | {name} | {grapes} | {pe.get_text() if pe else ''}",
                                 price=parse_price(pe.get_text()) if pe else None, grapes=grapes or None,
                                 vintage_src=name))
    return rows


# ==========================================================================
# 707 Decantum (Elementor flex-menu: 'Producer – Wine', description,
# glass and bottle prices; only the 'Calici e Bottiglie' part has bottles)
# ==========================================================================
def b23_decantum(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows, on, section = [], False, ""
    for el in soup.find_all(["h2", "h4", "div"]):
        if el.name == "h2":
            on = "bottiglie" in el.get_text().lower()
            continue
        if not on:
            continue
        if el.name == "h4":
            section = clean_space(el.get_text())
            continue
        if "flex-menu" not in (el.get("class") or []):
            continue
        txt = el.select_one(".item-text")
        st = txt.find("strong") if txt else None
        if not st:
            continue
        title = clean_space(st.get_text(" "))
        prices = [parse_price(x.get_text()) for x in el.find_all("div", class_="item", recursive=False)]
        prices = [p for p in prices if p]
        if not prices or re.search(r"bag\s*in\s*box|\bbib\b|tagliere|gastronom", title, re.I):
            continue
        if len(prices) == 1 and prices[0] < 12:          # a glass price only
            continue
        desc = clean_space(txt.find("i").get_text(" ")) if txt.find("i") else ""
        parts = re.split(r"\s+[–-]\s+", title, maxsplit=1)
        prod, wine = (parts[0], parts[1]) if len(parts) == 2 else (None, title)
        md = re.match(r"^(?:Az\.?\s*(?:Agr\.?)?\s*)?([A-Z][^,/]{2,40}),\s*[A-Z]", desc)
        if not prod and md:
            prod = md.group(1)
        if prod and _norm(prod) == "champagne":
            prod, wine = wine, "Champagne"
        rows.append(_row(venue_id, _section_from_words(section), _tidy(wine), _tidy(prod) if prod else None,
                         f"{title} | {desc[:80]} | {prices}", price=prices[-1], vintage_src=title))
    return rows


# ==========================================================================
# NOT USED: 716 and 719 answer with a bot check now and then, so they are not
# in sources_b23.json. Kept for a later try.
# 716 Le Barrique, 719 La Macina (Agarinto menu: article.menu-category with
# an <h2>, .menu-item: <strong> wine, price, <p> producer)
# ==========================================================================
AGARINTO_WINE_SEC = re.compile(r"vin|bianc|ross|rosat|bollicin|spumant|champagne|dolci da|passit", re.I)


def b23_agarinto(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for cat in soup.select("article.menu-category"):
        h = cat.find("h2")
        sec = clean_space(h.get_text()) if h else ""
        if not AGARINTO_WINE_SEC.search(sec) or GLASS_RX.search(sec) or SKIP_RX.search(sec):
            continue
        for it in cat.select(".menu-item"):
            st = it.find("strong")
            if not st:
                continue
            name = clean_space(st.get_text(" "))
            pe = it.select_one(".menu-item-price")
            d = it.find("p")
            prod = clean_space(d.get_text(" ")) if d else ""
            if not prod or GLASS_RX.search(name + " " + prod) or SKIP_RX.search(name):
                continue
            price = parse_price(pe.get_text()) if pe else None
            prod = re.sub(r"\s+-\s+[^-]*\([A-Z][a-z]+\)\s*$", "", prod)       # ' - Marsala (Trapani)'
            if name.isupper() or re.match(r"(?i)spumante|prosecco|saten|le bleck|blanc de|amarone|barolo", prod) \
                    or YEAR_RX.search(prod):
                name, prod = prod, _cap(name) if name.isupper() else name   # 'CA BIANCA' / 'Barolo 2014'
            prod = re.sub(r"^Champagne\s+", "", prod)
            mpar = re.search(r"\(([^)]*)\)?", name)
            if mpar:
                wine, grapes = _tidy(name[:mpar.start()] + " " + name[mpar.end():]), mpar.group(1)
            else:
                wine, _, grapes = name.partition(", ")
            if not re.search(r"[a-z]", grapes or "") or re.search(r"\b(?:doc|docg|igt|etna|cerasuolo|frizzante|rosat|"
                                                                  r"metodo|brut|extra)\b", grapes, re.I):
                wine, grapes = name, ""
            sec2 = _section_from_words(sec)
            if sec2 not in ("Bollicine", "Champagne") and re.search(r"\bros[eéè]\b|rosato|rosè", name, re.I):
                sec2 = "Rosati"
            rows.append(_row(venue_id, sec2, _strip(wine, fmt=False), prod, f"{sec} | {name} | {prod} | {price}",
                             price=price or None, vintage_src=name, grapes=grapes or None))
    from collections import Counter
    prods = Counter(r.producer for r in rows)
    for r in rows:                         # 'Feudo Disisa' / 'Chara': label and producer typed the other way round
        if prods[r.wine] >= 2 and prods[r.producer] == 1:
            r.wine, r.producer = r.producer, r.wine
    return rows


# ==========================================================================
# 711 Trattoria Celso (Elementor price lists under <h2> colour and <h4>
# 'PRODUCER - REGION' headings; under 'VINI DELL'ETNA' the title is the
# producer and the description the wine). Half bottles (37 cl) are skipped.
# ==========================================================================
def b23_celso(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows, section, group = [], "", ""
    for el in soup.find_all(["h2", "h4", "li", "a"]):
        if el.name == "h2":
            section, group = _section_from_words(el.get_text()), ""
            continue
        if el.name == "h4":
            group = clean_space(el.get_text())
            continue
        if "elementor-price-list-item" not in (el.get("class") or []) or not section or section == "Vini":
            continue
        t = el.select_one(".elementor-price-list-title")
        pe = el.select_one(".elementor-price-list-price")
        d = el.select_one(".elementor-price-list-description")
        title = clean_space(t.get_text(" ")) if t else ""
        desc = clean_space(d.get_text(" ")) if d else ""
        if not title or re.search(r"\b37\s*cl\b|\bmezza\b", desc + " " + title, re.I):
            continue
        g_prod = re.split(r"\s+-\s+", group)[0] if group else ""
        generic = not group or re.match(r"(?i)vini dell|sicilia$", group)
        parts = re.split(r"\s+[–-]\s+", title, maxsplit=1)
        grapes = None
        if len(parts) == 2:
            prod, wine = parts
        elif generic and section == "Bollicine":
            m = re.match(r"^(Cà del Bosco|Ca' del Bosco|Berlucchi|Bortolomiol|Donnafugata|Planeta)\s+(.+)$", title)
            prod, wine = (m.group(1), m.group(2)) if m else (None, title)
        elif generic:
            prod, wine = title, (desc if desc and not re.search(r"(?i)frizzante|dolce&gabbana", desc) else title)
            if wine == title:
                wine = "Rosato" if section == "Rosati" else title
        else:
            prod, wine, grapes = g_prod, title, desc or None
        if desc and generic and len(parts) == 2:
            wine = f"{wine} {desc}"
        if grapes and re.search(r"(?i)frizzante", grapes):
            wine, grapes = f"{wine} Frizzante", None
        rows.append(_row(venue_id, section, _cap(_tidy(wine)), _cap(_tidy(prod)) if prod else None,
                         f"{group} | {title} | {desc} | {pe.get_text() if pe else ''}",
                         price=parse_price(pe.get_text()) if pe else None, grapes=grapes))
    return rows


# ==========================================================================
# 712 Seven Restaurant (Elementor nested tabs; every wine is 'Label /
# grapes - denomination / Producer (place) / € price'). Glass tabs and
# dessert wines are skipped.
# ==========================================================================
def b23_seven(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for panel in soup.select("[role=tabpanel]"):
        if panel.select("[role=tabpanel]"):
            continue                                   # outer tab: its leaves are read on their own
        lab = soup.find(id=panel.get("aria-labelledby") or "")
        title = clean_space(lab.get_text(" ")) if lab else ""
        outer = panel.find_parent(attrs={"role": "tabpanel"})
        olab = soup.find(id=outer.get("aria-labelledby") or "") if outer else None
        otitle = clean_space(olab.get_text(" ")) if olab else title
        if GLASS_RX.search(title) or re.search(r"(?i)dessert|dolci|passit", otitle):
            continue
        section = _section_from_words(otitle)
        lines = [l for l in panel.get_text("\n", strip=True).split("\n") if l.strip()]
        for i, l in enumerate(lines):
            if not re.fullmatch(r"€\s*\d{1,4}(?:[.,]\d{2})?", l) or i < 3:
                continue
            name, denom, prod = lines[i - 3], lines[i - 2], lines[i - 1]
            prod = re.sub(r"\s*\(.*\)\s*$", "", prod).split(" - ")[0]
            prod = re.sub(r"^Azienda (?:agricola|Agricola)\s+(?:G\.\s*)?|^Aziende Agricole\s+", "", prod)
            wine = name
            if prod and len(prod) > 3:
                short = re.sub(r"^(?:Cantine|Tenute|Vini)\s+", "", prod)
                w2 = re.sub(r"\s+" + re.escape(short) + r"\s*$", "", wine, flags=re.I)
                if not re.search(r"(?i)\b(?:di|dei|de|del)$", w2):
                    wine = w2 or wine
            grapes = denom.split(" - ")[0] if " - " in denom else None
            dn = denom.split(" - ", 1)[1] if " - " in denom else denom
            rows.append(_row(venue_id, section, _tidy(wine), _tidy(prod), f"{name} | {denom} | {lines[i-1]} | {l}",
                             price=parse_price(l), grapes=grapes, region=_tidy(dn) or None,
                             vintage_src=" ".join(YEAR_RX.findall(name))))
    return rows


# ==========================================================================
# 727 Ménage (Salient/Nectar food menu: item_name = producer, price,
# description '<b>Label</b> / type vintage - Bio' + <p>grapes</p>)
# ==========================================================================
def b23_menage(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for item in soup.select(".nectar_food_menu_item"):
        ne, pe = item.select_one(".item_name"), item.select_one(".item_price")
        if not ne or not pe:
            continue
        h2 = item.find_previous("h2")
        sec = clean_space(h2.get_text()) if h2 else ""
        if not re.search(r"(?i)perlage|bianch|rosat|orange|ross", sec):
            continue
        prod = clean_space(ne.get_text(" "))
        de = item.select_one(".item_description")
        label, kind, grapes = "", "", None
        if de is not None:
            b = de.find("b")
            label = clean_space(b.get_text(" ")) if b else ""
            p = de.find("p")
            grapes = clean_space(p.get_text(" ")) if p else None
            if p:
                p.extract()
            if b:
                b.extract()
            kind = clean_space(de.get_text(" "))
        kind = _tidy(re.sub(r"\b(?:Bio|Nat)\b", "", kind).replace("/", " "))
        wine = label or kind
        extra = re.sub(rf"\s*\b{YEAR}\b", "", kind).strip(" -")
        if label and extra and re.search(r"(?i)brut|nature|extra|metodo|doc|igt|igp|aoc|riserva|superiore|pas dos", extra):
            wine = f"{label} {extra}"
        section = "Bollicine" if sec.lower() == "perlage" else _section_from_words(sec)
        if section == "Bollicine" and re.search(r"(?i)champagne", item.find_previous("h4").get_text() if item.find_previous("h4") else ""):
            section = "Champagne"
        rows.append(_row(venue_id, section, _tidy(wine), prod, f"{prod} | {label} | {kind} | {pe.get_text(strip=True)}",
                         price=parse_price(pe.get_text()), vintage_src=kind + " " + label, grapes=grapes))
    return rows


# ==========================================================================
# 717 Osteria Giovanni & Barone (menu page text after 'CARTA DEI VINI':
# 'Cantina X' lines, then 'Wine' / '18€'; the sparkling and rosé blocks are
# printed twice)
# ==========================================================================
def b23_giovanni(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    for x in soup(["script", "style", "noscript"]):
        x.decompose()
    lines = [clean_space(l.replace("\ufeff", "")) for l in soup.get_text("\n").split("\n")]
    lines = [l for l in lines if l]
    start = next((i for i, l in enumerate(lines) if l.upper() == "CARTA DEI VINI"), None)
    if start is None:
        return []
    rows, seen, section, prod, pending = [], set(), "", None, None
    for l in lines[start + 1:]:
        if re.fullmatch(r"\d{1,4}(?:[.,]\d{2})?\s*€", l):
            if pending:
                key = (_norm(pending), _norm(prod or ""), section)
                if key not in seen:
                    seen.add(key)
                    rows.append(_row(venue_id, section, pending, prod, f"{prod} | {pending} | {l}",
                                     price=parse_price(l)))
            pending = None
            continue
        if l == "Menu" or l in ("|", "e") or l.startswith("Designed by"):
            pending = None
            continue
        if re.match(r"(?i)^vini\b", l) and len(l) < 40:
            section = "Bollicine" if "FRIZZANT" in l.upper() else _section_from_words(l)
            pending = None
            continue
        if l.isupper():
            continue
        if l.startswith("Cantina "):
            prod, pending = l[8:].strip(), None
            continue
        pending = l if len(l) < 70 else None
    return rows


# ==========================================================================
# NOT USED: MenuLight answers with a bot check now and then, so 706 and 710 are
# not in sources_b23.json. Kept for a later try.
# 706 Osteria Nonna Dora, 710 Sirenetta (MenuLight: nested Bootstrap tab
# panes; leaf panes hold .dish_name / price / .description). With <h3>
# producer headings the dish name is the wine and the description the
# grapes; without them the dish name is the producer and the description
# the wine ('Fornelli - Agrigento'). Sirenetta's 'Bottiglieria' list
# (Champagne magnums and spirits) is skipped, as Paolo asked.
# ==========================================================================
MENULIGHT_WINE = re.compile(r"(?i)vin[io]|spumant|champagne|bianch|ross|rosat|bollicin")
MENULIGHT_SKIP = re.compile(r"(?i)bottiglieria|calic|amari|birr|cocktail|distillat|dolc|passit|liquor")


def b23_menulight(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    rows = []
    for pane in soup.select(".tab-pane"):
        if pane.select(".tab-pane"):
            continue
        lab = soup.find(id=pane.get("aria-labelledby") or "")
        title = clean_space(lab.get_text(" ")) if lab else ""
        outer = pane.find_parent(class_="tab-pane")
        otitle = ""
        if outer is not None:
            olab = soup.find(id=outer.get("aria-labelledby") or "")
            otitle = clean_space(olab.get_text(" ")) if olab else ""
        if not MENULIGHT_WINE.search(title + " " + otitle) or MENULIGHT_SKIP.search(title + " " + otitle) \
                or re.search(r"(?i)\b(?:gin|vodka|tequila|rum|whisk)", title):
            continue
        section = "Bollicine" if re.search(r"(?i)spumant", title) else _section_from_words(title)
        has_heads = bool(pane.find("h3"))
        prod = None
        for li in pane.select("li.list-group-item"):
            h = li.find("h3")
            if h:
                prod = clean_space(h.get_text(" "))
                continue
            ne = li.select_one(".dish_name")
            if not ne:
                continue
            name = clean_space(ne.get_text(" "))
            pe = li.select_one(".price-container")
            de = li.select_one(".description")
            desc = clean_space(de.get_text(" ")) if de else ""
            price = parse_price(pe.get_text()) if pe else None
            if GLASS_RX.search(name) or not price:
                continue
            grapes, region = None, None
            if has_heads:
                if not prod or re.fullmatch(r"(?i)calice di vino", prod):
                    continue
                wine, p_ = name, prod
                if re.search(r"(?i)\bfrizzante\b", desc) and len(desc) < 25:
                    wine = f"{wine} {desc}" if "frizzante" not in wine.lower() else wine
                elif re.search(r"(?i)marsala", desc):
                    wine, region = f"{wine} {desc}", None
                else:
                    grapes = desc or None
                if re.match(r"(?i)^" + re.escape(p_) + r"\s+", wine) and len(wine) > len(p_) + 3:
                    pass
            else:
                p_, wine = name, desc or name
                if " - " in p_:                          # 'Cusumano - Altamora Rosso' / 'Dal Forno Romano - Amarone ...'
                    p_, w0 = p_.split(" - ", 1)
                    wine = w0
                    region = desc or None
                else:
                    w1, _, place = wine.partition(" - ")
                    if place and not re.search(r"(?i)metodo|doc|rosè|brut|cuv", place):
                        wine, region = w1, place
                if wine == p_:
                    continue
            if section == "Champagne":
                wine = re.sub(r"\s*-?\s*\b(?:Reims|Épernay|Epernay)\b", "", wine).strip(" -")
            rows.append(_row(venue_id, section, _strip(_tidy(wine), fmt=False), _cap(_tidy(p_)),
                             f"{title} | {prod or ''} | {name} | {desc} | {price}",
                             price=price, grapes=grapes, region=region, vintage_src=wine))
    return rows


# ==========================================================================
# 721 Le Bistrot Napoleon (Flazio shop, 'flazio' fetcher from
# region_piemonte: red, white and Champagne categories, every page).
# Titles are 'CODE - Producer Label Vintage' with no separator, so the
# producer is cut before the first appellation / label word. Sold-out
# items, multi-bottle cases and the shipping item are skipped.
# ==========================================================================
NAPO_PIVOT = re.compile(
    r"^(?:Romanee|Richebourg|Echezeaux|Grands?\b|Corton|Montrachet|Chambolle|Gevrey|Morey|Vosne|Vosnee|Nuits|Pommard|"
    r"Volnay|Meursault|Puligny|Chassagne|Chablis|Bourgogne|Aloxe|Savigny|Marsannay|Musigny|Bonnes|Charmes|Chapelle|"
    r"Latricieres|Chambertin|(?:Clos|Les?|La|Aux)\b|L'|Cuv[eéè]e|Premier|1er|Morgon|Gigondas|Chateauneuf|C[oô]tes?|"
    r"C[oô]teaux|Crozes|Hermitage|Cornas|Saint-|Arbois|Greves|Beaune|Hautes|Santenay|Ladoix|Pernand|Moulin-a|Pouilly|"
    r"Vire\b|Vouvray|Savennieres|Sancerre|Riesling|Pinot|Gewurz|Chardonnay|(?:Brut|Extra|Blancs?|Ros[eéè]|Rouge)\b|Dosage|"
    r"Pas\b|Vintage|Millesim|Terrasses|Caracteres|Rangen|Ambonnay|Avize|Cramant|Foret|Montee|Monts|Vaudesir|Valmur|"
    r"Grenouilles|Perrieres|Champ\b|Bienvenues|B[aâ]tard|Blagny|Auxey|Cristal|R\.D\.|N\.P\.U|Orpale|Substance|V\.O\.|"
    r"Lieux|Roses\b|Yuman|Fosse|Fut\b|Argonne|Tradition|Grand\b|Lavaut|Bordeaux|Reserve|Cote\b|Clavoillon|Champs|"
    r"Petits|Vieilles|Lumiere|['\"“])")
NAPO_PRODUCERS = sorted([
    "Domaine de la Romanee-Conti", "Domaine de la Grange des Peres", "Domaine de la Vougeraie", "Domaine de la Janasse",
    "Domaine de L'Arlot", "Domaine du Clos de Tart", "Domaine des Lambrays", "Domaine des Comtes Lafon",
    "Domaine des Heritiers du Comte Lafon", "Domaine du Comte Liger-Belair", "Le Clos du Caillou", "Les Horees",
    "Les Horées", "La Peira en Damaisela", "Labet & Dechelette", "Louis Jadot Domaine des Heritiers",
    "Louis Jadot Domaine Duc de Magenta", "Marc Soyard Domaine de la Cras", "Stephane Robert Domaine du Tunnel",
    "Vin De France Maison Glandien", "Grand Siecle par Laurent-Perrier", "Domaine Prieure Roch", "Chateau de Fonsalette",
    "Chateau des Laurets", "Chateau Latour", "Moulin du Cadet", "Cheval Noir", "Petrus", "Esprit Leflaive",
    "M. Chapoutier Domaine de Bila-Haut", "Perrier-Jouet Belle Epoque", "Rene et Vincent Dauvissat-Camus",
    "Cedric Bouchard", "Domaine Aurelien Lurquin", "Dom Perignon", "Louis Roederer", "Bollinger", "Jacques Selosse",
    "Domaine Coche-Dury", "Ph. Mouzon-Leroux", "Ruinart", "Salon", "Leroy", "Domaine Laroche", "Regnard", "Albert Pic",
], key=len, reverse=True)
NAPO_SKIP = re.compile(r"(?i)cassa da|\(\s*\d+\s*bottiglie\)|cassa da \d|spedizione|cofanetto|in cassa da")
NAPO_TRIM = re.compile(r"(?i)\s*\b(?:cassa legno|wooden box|gift box|astucciat[oa]|\(astuccio\)|bucket cake|"
                       r"edizione limitata|sboccatura\s*[\d/ ]+|degorgement\s*\d+|deg\.\s*[\d/]+)\b")


def _napo_split(t: str) -> tuple[str | None, str]:
    for p in NAPO_PRODUCERS:
        if t.lower().startswith(p.lower() + " ") or t.lower() == p.lower():
            rest = t[len(p):].strip(" -")
            return p, rest if re.search(r"[A-Za-z]", rest) else f"{p} {rest}"
    if " - " in t:
        a, b = t.split(" - ", 1)
        if re.match(r"(?:Domaine|Chateau|Baron|Maison)\b", b) or NAPO_PIVOT.match(a) and not re.match(r"(?:Les?|La)\s", a):
            a, b = b, a
            m = re.match(r"^(.*?)\s+((?:19|20)\d{2}.*)$", a)        # 'Domaine Leflaive 2022' -> year back to the label
            if m:
                a, b = m.group(1), f"{b} {m.group(2)}"
        if not NAPO_PIVOT.match(a) or len(a.split()) > 1:
            return a, b
    m = re.match(r"^(.+?)\s+((?:Domaine|Aegerter)\b.+?)\s+((?:19|20)\d{2}\b.*)?$", t)
    if m and NAPO_PIVOT.match(t):
        return m.group(2), f"{m.group(1)} {m.group(3) or ''}"     # 'Meursault 1er Cru Blagny Domaine Faiveley 2019'
    toks = t.split()
    first = 2 if toks[0] in ("Domaine", "Maison", "Chateau", "Domaines") else 1
    for i in range(first, len(toks)):
        if NAPO_PIVOT.match(toks[i]) or YEAR_RX.fullmatch(toks[i]):
            if i < len(toks) and not YEAR_RX.fullmatch(toks[i]):
                return " ".join(toks[:i]), " ".join(toks[i:])
            break
    core = " ".join(x for x in toks if not YEAR_RX.fullmatch(x))
    return core, t                                              # Bordeaux château: label = estate


def b23_napoleon(venue_id: str, raw: bytes) -> list[WineRow]:
    from .region_piemonte import _lines, _pages_html
    rows, seen = [], set()
    for html in _pages_html(raw):
        sec = ""
        ls = _lines(html)
        for i, ln in enumerate(ls):
            m = re.match(r"^(\d{1,8})\s+-\s+(.+)$", ln)
            if not m or i + 4 >= len(ls) or not ls[i + 1].endswith("Condition") or ls[i + 2] != "€":
                continue
            if m.group(1) in seen:
                continue
            seen.add(m.group(1))
            if re.search(r"(?i)out of stock|esaurit", ls[i + 4]):
                continue
            title = clean_space(m.group(2))
            if NAPO_SKIP.search(title):
                continue
            t = clean_space(NAPO_TRIM.sub(" ", title)).strip(" -")
            prod, wine = _napo_split(t)
            wine = _strip(wine, fmt=True).strip(" -")
            wine = re.sub(r"(?i)\s*\b(?:magnum|\d+(?:,\d)?\s*(?:cl|l|ml)\.?)\b\.?", "", wine).strip(" -") or wine
            rows.append(_row(venue_id, "", wine, prod, f"{ln} | {ls[i + 3]} | {ls[i + 4]}",
                             price=parse_price(ls[i + 3]), vintage_src=title, fmt_src=title))
    # section from the category page each item was listed on
    return rows


def b23_napoleon_rows(venue_id: str, raw: bytes) -> list[WineRow]:
    """Same as b23_napoleon, with the section taken from the category URL."""
    import json as _json
    data = _json.loads(raw)
    out = []
    for page in data.get("pages", []):
        url = page.get("url", "")
        section = "Champagne" if "champagne" in url else "Bianchi" if "bianco" in url else "Rossi"
        one = _json.dumps({"pages": [page]}).encode()
        for r in b23_napoleon(venue_id, one):
            r.section = section
            out.append(r)
    seen, rows = set(), []
    for r in out:
        k = r.raw.split(" | ")[0]
        if k not in seen:
            seen.add(k)
            rows.append(r)
    return rows


# ==========================================================================
# 726 Pepe Nero (BuonMenu: section 'CARTA DEI VINI', <h3> categories,
# <article> with labels (place, dosage), price and <h4> 'CODE Label
# PRODUCER' or 'CODE Label, grapes - Producer'). The leading number is the
# list code, not a vintage. Dessert wines (sold by the glass) and entries
# without a producer are skipped.
# ==========================================================================
def b23_buonmenu(venue_id: str, raw: bytes) -> list[WineRow]:
    soup = _soup(raw)
    menu = None
    for sec in soup.select("section.menu"):
        h2 = sec.find("h2")
        if h2 and re.search(r"(?i)carta dei vini|vini", h2.get_text()):
            menu = sec
            break
    if menu is None:
        return []
    rows, cat = [], ""
    for el in menu.find_all(["h3", "article"]):
        if el.name == "h3":
            cat = clean_space(el.get_text(" "))
            continue
        if re.search(r"(?i)dolc|calic|passit", cat):
            continue
        h4 = el.find("h4")
        pe = el.select_one(".price")
        if not h4 or not pe:
            continue
        title = clean_space(h4.get_text(" "))
        t = re.sub(r"^\d{3,5}\s*[-–]?\s*", "", title).strip()
        labels = [clean_space(li.get_text(" ")) for li in el.select("ul.labels li")]
        d = el.select_one(".description")
        grapes = clean_space(d.get_text(" ")) if d else None
        prod = None
        parts = re.split(r"\s+[-–]\s*|\s*[-–]\s+", t)
        if len(parts) >= 2 and parts[-1] and " ".join(parts[:-1]).strip():
            wine, prod = " - ".join(p_ for p_ in parts[:-1] if p_).strip(" -"), parts[-1].strip()
            if re.search(r"(?i)\b(?:brut|reserve|cuv[eéè]e)\b", prod) and not re.search(r"(?i)\b(?:brut|cuv)", wine):
                wine, prod = prod, wine                     # 'Nicolas Feuillatte - Reserve Exclusive Brut'
        else:
            mc = re.match(r"^(.*?)\s+((?:(?:[A-Z][A-Z'’.]+|&|DI|DE|DEL|DELL'|DELLA)\s*)+)$", t)
            if mc and mc.group(1) and re.search(r"[A-Z]{2}", mc.group(2)):
                wine, prod = mc.group(1), _cap(mc.group(2).strip())
            else:
                mt = re.match(r"^(.*)\s+(Laurent Perrier)$", t)
                wine, prod = (mt.group(1), mt.group(2)) if mt else (t, None)
        if not prod:
            continue
        if ", " in wine:
            w, g = wine.split(", ", 1)
            if not re.search(r"(?i)\b(?:etna|cerasuolo|doc|bianco|rosso|riserva|superiore|trocken|gg|cru)\b", g) \
                    or re.search(r"(?i)nerello|nero d|grillo|carricante|riesling|chardonnay|sauvignon|frappato|"
                                 r"syrah|fiano|greco|muller|pinot|malvasia|zibibbo|catarr|inzolia|ribolla|perricone", g):
                wine, grapes = w, grapes or g
                if re.search(r"(?i)\b(?:etna|cerasuolo|trocken|riesling)\b", g) and not re.search(r"(?i)nerello|nero d", g):
                    wine = f"{w}, {g}"
        wine = re.sub(r'[“”"]', "", wine)
        wine = _strip(re.sub(r"\s+", " ", wine).strip(" -"), fmt=False) if wine else wine
        wine = re.sub(r"\s+,", ",", wine).strip(" ,")
        section = "Bollicine" if re.search(r"(?i)spumant", cat) else _section_from_words(cat)
        if section == "Bollicine" and labels and labels[0].lower() == "champagne":
            section = "Champagne"
        region = labels[0] if labels else None
        rows.append(_row(venue_id, section, wine.replace("Cuuvèe", "Cuvée"), prod, f"{cat} | {title} | {pe.get_text(strip=True)}",
                         price=parse_price(pe.get_text().replace(",", "")), grapes=grapes, region=region,
                         vintage_src=t))
    return rows


# ==========================================================================
# 714 Enosteria Sicula (Ciuppy). The category pages need the session cookie
# that the venue page sets, so the fetcher opens list_url's first URL and
# then each 'menu?id_cat=N' URL in turn (robots.txt allows *; 2 s between
# requests). Each item: '€35.00' and 'GRAPE / Producer - Label 2024 TYPE'.
# Mescita, dealcolati, magnum, beer and amari categories are not listed.
# ==========================================================================
def b23_ciuppy_fetch(list_url: str) -> bytes:
    import time
    import requests
    from .shops import _get
    urls = [u.strip() for u in list_url.split("|") if u.strip()]
    s = requests.Session()
    _get(urls[0], s).raise_for_status()
    pages = []
    for u in urls[1:]:
        time.sleep(2)
        r = _get(u, s)
        r.raise_for_status()
        pages.append({"url": u, "html": r.text})
    return json.dumps({"pages": pages}, ensure_ascii=False).encode()


CIUPPY_TYPES = re.compile(r"\s+\b(?:BLEND|Blend|BIO|Bio|DOCG|DOC|Doc|IGP|IGT|DOP|Cerasuolo Classico|"
                          r"VINO ROSSO|VINO BIANCO|RELIQUIA)\b.*$")


def b23_ciuppy(venue_id: str, raw: bytes) -> list[WineRow]:
    data = json.loads(raw)
    rows, seen = [], set()
    for page in data.get("pages", []):
        soup = _soup(page["html"])
        cat_el = soup.find(["h1", "h3"], class_=re.compile("titolo|cat")) or soup.find("h1")
        cat = clean_space(cat_el.get_text(" ")) if cat_el else ""
        for it in soup.select(".txt_over"):
            pe = it.select_one(".titolo:not(h2)") or it.find("div")
            h2 = it.find("h2")
            if not h2 or not pe:
                continue
            text = clean_space(h2.get_text(" "))
            if GLASS_RX.search(text) or re.search(r"(?i)magnum|dealcol|analcol|\b1[,.]5\s*l", text):
                continue
            grape, _, rest = text.partition(" / ")
            if not rest:
                rest, grape = grape, ""
            m = re.match(r"^(.+?)\s+-\s+(.+)$", rest)
            if m:
                prod, label = m.group(1), m.group(2)
            else:
                mp = re.match(r"^(Cantine \w+|Az\. Agr\. \w+)\s+(.+)$", rest)
                if not mp:
                    continue
                prod, label = mp.group(1), mp.group(2)
            prod = re.sub(r"^Az\.\s*Agr\.\s*", "", prod).strip()
            wine = CIUPPY_TYPES.sub("", YEAR_RX.sub(" ", re.sub(r'[“”"]', "", label))).strip()
            wine = _tidy(re.sub(r"\s+(?:Bio|BIO)\b", "", wine)) or _tidy(label)
            price = parse_price(pe.get_text())
            key = (_norm(prod), _norm(label), price)
            if key in seen:
                continue
            seen.add(key)
            hint = f"{page['url']} {grape} {label}"
            rows.append(_row(venue_id, _ciuppy_section(page["url"], grape, label), _cap(wine), _cap(prod),
                             f"{page['url'].rsplit('=', 1)[-1]} | {text} | {pe.get_text(strip=True)}",
                             price=price, vintage_src=label, grapes=_cap(grape.title()) if grape and
                             not re.search(r"(?i)blend|cerasuolo|mamertino|rosso|bianco|etna|spumant|metodo|"
                                           r"bollicin|rosato|vitrarolo", grape) else None))
    return rows


CIUPPY_CAT = {"271": "Bollicine", "272": "Bianchi", "273": "Rossi", "241": "Rosati"}


def _ciuppy_section(url: str, grape: str, label: str) -> str:
    cid = url.rsplit("=", 1)[-1]
    text = re.sub(r"(?i)dolce\s*&\s*gabbana", "", f"{grape} {label}")
    if re.search(r"(?i)\bbrut\b|metodo classico|extra dry|spumant", text):
        return "Bollicine"
    if cid in CIUPPY_CAT:
        return CIUPPY_CAT[cid]
    if re.search(r"(?i)rosat|\bros[eéè]\b|^\s*\S*\s*rosa\b", text):
        return "Rosati"
    if re.search(r"(?i)nerello|nero d|perricone|syrah|mondeuse|frappato|\brosso\b|merlot|cabernet|pinot nero|"
                 r"nocera|blend|cerasuolo", text):
        return "Rossi"
    if re.search(r"(?i)catarratto|chardonnay|grillo|carricante|malvasia|riesling|zibibbo|insolia|trebbiano|"
                 r"\bbianco\b|fiano|grecanico|moscato", text):
        return "Bianchi"
    return _section_from_words(text) or ""


# ==========================================================================
# 725 Concezione (Canva text PDF, pdftotext -layout). Entries are
# 'Producer | Label    Place    2021    75€' with the grapes on the next line;
# a long producer name starts on the line(s) above ('Cuore di' / 'Marchesa |
# Etna Rosso'), and the year and price can fall a line or two lower. The
# first page (wines by the glass) and the Coravin page are skipped.
# ==========================================================================
CONC_PRICE = re.compile(r"(?:(?P<year>S\.\s*[Aa]\.?|(?:19|20)\d{2})\s+)?(?P<price>\d{2,4})\s*€\s*$")
CONC_GRAPE = re.compile(r"(?i)chardonnay|pinot|nerello|carricante|catarratto|grillo|nero d|syrah|merlot|cabernet|"
                        r"sangiovese|nebbiolo|riesling|sauvignon|frappato|grenache|malbec|tempranillo|zibibbo|"
                        r"insolia|inzolia|minnella|glera|meunier|aglianico|piedirosso|fiano|greco|vermentino|"
                        r"garganega|corvina|saperavi|chenin|grecanico|perricone|moscato|malvasia|traminer|"
                        r"kerner|sylvaner|müller|muller|ribolla|friulano|verdicchio|trebbiano|lagrein|schiava|"
                        r"teroldego|cannonau|barbera|dolcetto|montepulciano|primitivo|negroamaro|semillon|"
                        r"viognier|marsanne|roussanne|mourv|cinsault|carignan|gamay|petit|clairette|aligot")


def _conc_left(line: str) -> tuple[int, str]:
    """Start column and first text cell (up to a gap of 2+ spaces)."""
    m = re.match(r"^(\s*)(\S.*?)(?:\s{2,}|$)", line)
    return (len(m.group(1)), m.group(2)) if m else (0, "")


def b23_concezione(venue_id: str, raw: bytes) -> list[WineRow]:
    text = _pdf_text(raw, layout=True)
    rows, section = [], "Bollicine"
    for page in text.split("\f"):
        if re.search(r"Al calice|Coravin", page):
            continue
        lines = page.split("\n")
        for i, line in enumerate(lines):
            st = line.strip()
            mh = re.match(r"(?i)^(?:Italia |Francia |Vini )?(Bollicine|Bianchi|Rossi|Rosati|Dolci|Passiti)\b.*\|", st)
            if mh and "Wines" in st:
                section = mh.group(1).title()
                continue
            if "|" not in line or re.search(r"Wines|\| (?:Sicily|France|Spain|South Africa)\b", line):
                continue
            bar = line.index("|")
            head = line[:bar].strip()
            after = line[bar + 1:]
            mcell = re.match(r"^(\s*)(\S.*?)(?:\s{2,}(.*))?$", after)
            if not mcell:
                continue
            label = mcell.group(2)
            rest = mcell.group(3) or ""
            place_col = bar + 1 + len(mcell.group(1)) + len(label) + 2
            # producer lines above (no blank line in between, text left of the bar)
            pre, j = [], i - 1
            while j >= 0 and lines[j].strip() and len(pre) < 2:
                col, cell = _conc_left(lines[j])
                if col >= bar or "€" in lines[j] or "," in cell or CONC_GRAPE.search(cell) or len(cell.split()) > 4:
                    break
                pre.insert(0, cell)
                j -= 1
            prod = clean_space(" ".join(pre + [head]))
            prod = re.sub(r"-\s+", "-", prod) if re.search(r"\w-\s+\w", prod) else prod
            # price: on this line or one of the next three
            mp = CONC_PRICE.search(rest)
            k = i
            while not mp and k < min(i + 4, len(lines) - 1):
                k += 1
                if "|" in lines[k]:
                    break
                mp = CONC_PRICE.search(lines[k])
                if not mp:
                    col, cell = _conc_left(lines[k])
                    if bar <= col < place_col - 2 and cell and not CONC_GRAPE.search(cell):
                        label = f"{label} {cell}"
            if not mp:
                continue
            grapes = None
            for g in lines[k + 1:k + 4]:
                col, cell = _conc_left(g)
                if cell and "|" not in g and CONC_GRAPE.search(cell):
                    grapes = cell
                    break
            year = mp.group("year") or ""
            if not prod or GLASS_RX.search(label):
                continue
            label = re.sub(r"\s+(?:Borgogna|Bourgogne|Loira|Mosella|Jura|Montalcino|Celles|Passopisciaro|Chieti)$", "", label)
            label = re.sub(r"^Dom\s+Vintage$", "Dom Pérignon Vintage", label)
            sec = section
            if sec in ("Bianchi", "Rossi") and re.search(r"(?i)\bros[aée]", label + " " + prod):
                sec = "Rosati"
            rows.append(_row(venue_id, sec, _tidy(label), _tidy(prod), f"{prod} | {label} | {year} | {mp.group('price')}€",
                             price=parse_price(mp.group("price")), vintage_src=year, grapes=grapes))
    return rows


REGION_IMPORTERS = {
    "b23_concezione": b23_concezione,
    "b23_ciuppy": b23_ciuppy,
    "b23_buonmenu": b23_buonmenu,
    "b23_napoleon": b23_napoleon_rows,
    "b23_menulight": b23_menulight,
    "b23_giovanni": b23_giovanni,
    "b23_menage": b23_menage,
    "b23_seven": b23_seven,
    "b23_celso": b23_celso,
    "b23_agarinto": b23_agarinto,
    "b23_quattromani": b23_quattromani,
    "b23_decantum": b23_decantum,
    "b23_cr21": b23_cr21,
    "b23_brillo": b23_brillo,
    "b23_bisso": b23_bisso,
    "b23_bricco": b23_bricco,
    "b23_radica": b23_radica,
    "b23_ottava": b23_ottava,
    "b23_nelson": b23_nelson,
    "b23_picone": b23_picone,
    "b23_millesuoli": b23_millesuoli,
    "b23_bottiglieria": b23_bottiglieria,
    "b23_badalamenti": b23_badalamenti,
    "b23_treggi": b23_treggi,
}
REGION_FETCHERS: dict = {"b23_ciuppy": b23_ciuppy_fetch}
