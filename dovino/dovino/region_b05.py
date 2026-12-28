"""Importers for batch 05 of Paolo's list of December 2026: Paris venues (census n 1227-1259, 1425-1433).

Sources are in sources_b05.json (ids ``n<census>_<slug>``). Every importer has the usual signature
``fn(venue_id, raw) -> list[WineRow]`` and is registered in ``REGION_IMPORTERS`` under a ``b05_`` name;
fetchers (``fn(list_url) -> bytes``) are in ``REGION_FETCHERS``. All requests go through ``shops._get``
(same UA, robots.txt checked for each URL, 401/403/429 -> Blocked) with a pause between pages.

Paolo's per-venue notes (skip glasses, Coravin, magnums and other large formats, half bottles,
spirits, beer, cider, sake, sold-out items...) are applied in each importer; pipeline.keep_row
removes the rest. Prices are euro bottle prices as printed ("1 250 €" -> 1250).
"""
from __future__ import annotations

import json
import re
import time

import requests

from .model import WineRow
from .shops import Blocked, _get, _pdf_text, _row, _section_from_words, _shopify_products, _soup, _split_title_producer
from .textutil import clean_space, find_vintage

PAUSE = 1.2
YEAR = r"(?:19[2-9]\d|20[0-3]\d)"
YEAR_RX = re.compile(rf"(?<!\d){YEAR}(?!\d)")
NV_RX = re.compile(r"^(?:NM|NV|SA|S\.A\.?|N\.?M\.?|NA|MV|—|-)$", re.I)
BIG_RX = re.compile(r"\bmagnums?\b|j[ée]roboam|r[ée]hoboam|mathusalem|salmanazar|balthazar|nabuchodonosor|"
                    r"impériale|imperiale|\b(?:1[.,]5|3|4[.,]5|5|6|9|12|15)\s?(?:l|litres?)\b|"
                    r"\b(?:150|300|450|500|600)\s?cl\b", re.I)
HALF_RX = re.compile(r"\b37[.,]5\s?cl\b|\b375\s?ml\b|\bdemi[- ]bouteille|\bhalf[- ]bottle|\bfillette\b|\b0[.,]375\b|"
                     r"\b(?:50|62)\s?cl\b|\b(?:35|20|25)\s?cl\b", re.I)
NOT_WINE_RX = re.compile(r"\b(?:bi[eè]res?|beer|cidres?|cider|poir[ée]|sak[ée]|spiritueux|distillat|whisk(?:e)?y|rhum|"
                         r"\bgin\b|vodka|cognac|armagnac|calvados|eau[- ]de[- ]vie|liqueur|cr[eè]me de|pastis|"
                         r"kombucha|limonade|jus de|sans alcool|analcoolique|non[- ]alcoolis|alcohol[- ]free|"
                         r"cocktail|digestif|coravin|tisane|caf[eé]|th[eé]\b|ap[ée]ritif)", re.I)


def _tidy(s: str | None) -> str:
    return clean_space(re.sub(r"^[\s,;:–—\-|·•*.]+|[\s,;:–—\-|·•*.]+$", "", s or ""))


def _num(s: str | None) -> float | None:
    """'1 250' / '1.250' / '1,250.00' / '85,50' / '85' -> float."""
    if not s:
        return None
    t = s.replace("€", "").replace("\u202f", " ").replace("\xa0", " ").strip()
    t = re.sub(r"(?<=\d)[ .](?=\d{3}(?:\D|$))", "", t)
    t = re.sub(r"(?<=\d),(?=\d{3}(?:\.|$))", "", t)
    m = re.search(r"\d+(?:[.,]\d{1,2})?", t)
    if not m:
        return None
    v = float(m.group(0).replace(",", "."))
    return v if v > 0 else None


def _mk(vid: str, section: str, wine: str, producer: str | None, raw: str, price: float | None,
        year: str | None = None, fmt: int | None = None, glass: float | None = None,
        region: str | None = None, grapes: str | None = None) -> WineRow:
    wine = _tidy(wine)
    src = year if year is not None else re.sub(r"(?i)\b(?:d[ée]g\w*\.?|base|vendange)\s*:?\s*(?:\d{1,2}/)?\d{4}", " ", wine)
    r = _row(vid, section or "Vini", wine, _tidy(producer) or None, raw, price=price, glass=glass,
             vintage_src=src, fmt_src=wine + " " + raw, region=region, grapes=grapes, fmt=fmt)
    return r


# ==========================================================================
# 1. Shopify shops (data from the generic ``shopify`` fetcher, /products.json)
# ==========================================================================
def _avail(p: dict) -> bool:
    return any(v.get("available") for v in p.get("variants") or [])


def _price_of(p: dict) -> float | None:
    vs = p.get("variants") or []
    return _num(vs[0].get("price")) if vs else None


def _shop_rows(vid: str, raw: bytes, parse, only_available: bool = True) -> list[WineRow]:
    """parse(p) -> None (skip) or (section, wine, producer, vintage_src)."""
    rows: list[WineRow] = []
    seen = set()
    for p in _shopify_products(raw):
        if only_available and not _avail(p):
            continue
        title = clean_space(p.get("title") or "")
        tags = p.get("tags") or []
        if isinstance(tags, str):
            tags = [t.strip() for t in tags.split(",")]
        p["tags"] = tags
        blob = " ".join([title, p.get("type") or ""] + tags)
        if NOT_WINE_RX.search(title) or BIG_RX.search(title) or HALF_RX.search(title):
            continue
        res = parse(p, title, blob)
        if not res:
            continue
        section, wine, producer, vsrc = res
        price = _price_of(p)
        key = (wine, producer, vsrc, price)
        if key in seen:
            continue
        seen.add(key)
        rows.append(_mk(vid, section, wine, producer, f"{title} | {p.get('vendor')} | {p.get('type')} | {price}",
                        price, year=vsrc, fmt=750))
    return rows


def _no_year(s: str) -> str:
    return _tidy(YEAR_RX.sub(" ", s))


def _tag_section(*texts: str) -> str:
    t = " ".join(texts).lower()
    if re.search(r"champagne|effervescent|p[ée]tillant|pet[ -]?nat|cr[ée]mant|mousseux|sparkling|bulles", t):
        return "Bollicine"
    if re.search(r"\borange\b|macération|maceration", t):
        return "Orange"
    if re.search(r"ros[ée]", t):
        return "Rosati"
    if re.search(r"oxydatif|liquoreux|moelleux|doux|vin jaune|vdn|porto|sauternes", t):
        return "Dolci"
    if re.search(r"\bblancs?\b|white", t):
        return "Bianchi"
    if re.search(r"\brouges?\b|\bred\b", t):
        return "Rossi"
    return "Vini"


def b05_papilles(vid: str, raw: bytes) -> list[WineRow]:
    """La Cave des Papilles: title = cuvée, vendor = domaine; colour in the tags; no magnums, no sold-out."""
    def parse(p, title, blob):
        tags = [t.lower() for t in p["tags"]]
        if any(t in ("magnum", "magnums & jéroboams", "jéroboam") for t in tags):
            return None
        sec = _tag_section(" ".join(t for t in tags if t in ("rouge", "blanc", "rosé", "orange", "effervescent",
                                                                "oxydatif", "champagne")), title)
        m = re.match(rf"[^,.]{{0,90}}?(?<!\d)({YEAR})(?!\d)", p.get("body") or "")   # 'Vignes Centenaires 2024, vin rouge'
        return sec, title, p.get("vendor"), m.group(1) if m else title
    return _shop_rows(vid, raw, parse)


DASHES = re.compile(r"\s+[-–—]\s*|\s*[–—]\s+")
COLOR_PART = re.compile(r"^(?:rouge|blanc|ros[ée]|orange|gris|rouge clair|clairet)$", re.I)
FMT_PART = re.compile(r"^\d+(?:[.,]\d+)?\s?c?l$", re.I)
FMT_75 = re.compile(r"^(?:75\s?cl|0[.,]75\s?l)$", re.I)
WINE_WORD = re.compile(r"\b(?:rouge|blanc|ros[ée]|orange|champagne|cr[ée]mant|prosecco|p[ée]tillant|bianco|rosso)\b", re.I)


PROD_WORD = re.compile(r"^(?:domaine|dom\b\.?|ch[âa]teau|ch\.|mas|ferme|clos|maison|cave|caves|famille|vignobles?|champagne|"
                       r"cellier|les vignerons|bodegas?|tenuta|weingut|ostal|chai)\b", re.I)


def _hotte_parts(title: str) -> list[str]:
    parts = [x.strip() for x in DASHES.split(title) if x.strip()]
    return [x for x in parts if not (re.fullmatch(YEAR, x) or NV_RX.match(x) or FMT_PART.match(x) or COLOR_PART.match(x))]


def b05_hotte(vid: str, raw: bytes) -> list[WineRow]:
    """La Hotte du Caviste: 'Appellation - Cuvée - Domaine - [Couleur] - 2021 - 75 cl'; the order of cuvée and
    domaine varies, so the domaine is the part that starts with Domaine/Château/... or recurs in other titles."""
    from collections import Counter
    freq = Counter(_norm(x) for p in _shopify_products(raw) for x in set(_hotte_parts(clean_space(p.get("title") or ""))[1:]))

    def parse(p, title, blob):
        parts = [x.strip() for x in DASHES.split(title) if x.strip()]
        year = next((x for x in parts if re.fullmatch(YEAR, x)), None)
        color = next((x for x in parts if COLOR_PART.match(x)), "")
        rest = _hotte_parts(title)
        if len(rest) < 2:
            return None
        if len(rest) > 2 and _norm(rest[0]) in ("italie", "espagne", "allemagne", "autriche", "portugal", "grece"):
            rest = rest[1:] if len(rest) > 3 else rest
        cands = rest[1:]
        kw = [i for i, x in enumerate(cands) if PROD_WORD.match(x)]
        if kw:
            i = kw[0]
        else:
            best = max(freq[_norm(x)] for x in cands)
            i = max(j for j, x in enumerate(cands) if freq[_norm(x)] == best)
        producer = cands[i]
        wine_parts = [rest[0]] + [x for j, x in enumerate(cands) if j != i]
        wine = " - ".join(wine_parts) + (f" {color}" if color and color.lower() not in " ".join(wine_parts).lower() else "")
        sec = _tag_section(color, p.get("type") or "", title) if color else _tag_section(title, p.get("type") or "")
        if sec == "Vini" and re.search(r"champagne", p.get("type") or "", re.I):
            sec = "Bollicine"
        return sec, wine, producer, year or "-"
    return _shop_rows(vid, raw, parse, only_available=False)


def b05_divvino(vid: str, raw: bytes) -> list[WineRow]:
    """Divvino: 'Cuvée - Appellation - Couleur - 75cL - Domaine - 2019'; wines only, no sold-out."""
    def parse(p, title, blob):
        if (p.get("type") or "").lower() not in ("vin", "vinho", ""):
            return None
        parts = [x.strip() for x in re.split(r"\s+-\s*|\s*-\s+", title) if x.strip()]
        if not any(FMT_PART.match(x) for x in parts):
            # older form: 'Appellation "Cuvée" 2021 Rouge - Domaine'
            if " - " not in title or not WINE_WORD.search(title) or re.search(r"\b(?:formule|pack|cours|\d+\s?g)\b", title, re.I):
                return None
            wine, producer = title.rsplit(" - ", 1)
            year = YEAR_RX.search(wine)
            return (_tag_section(wine), _no_year(wine), re.sub(r"^By\s+", "", _tidy(producer)),
                    year.group(0) if year else "-")
        if any(FMT_PART.match(x) and not FMT_75.match(x) for x in parts):
            return None                                        # 37.5cL, 50cL, 1.5L...
        year = next((x for x in parts if re.fullmatch(YEAR, x)), None)
        color = next((x for x in parts if COLOR_PART.match(x)), "")
        fi = next(i for i, x in enumerate(parts) if FMT_PART.match(x))
        after = [x for x in parts[fi + 1:] if not re.fullmatch(YEAR, x)]
        before = [x for x in parts[:fi] if not COLOR_PART.match(x)]
        if not after or not before:
            return None
        producer = after[0]
        if len(before) >= 2 and _norm(before[0]) == _norm(producer):
            before = before[1:]                                # 'Château X - Moulis - ... - Château X'
        elif len(before) >= 2 and _norm(before[0]) == _norm(before[1]):
            before = before[1:]
        wine = " - ".join(before[::-1]) if len(before) == 2 else " - ".join(before)
        tags = " ".join(t for t in p["tags"] if t.startswith("Vin_"))
        sec = _tag_section(tags.replace("Vin_", "") or color, color)
        if "champagne" in title.lower() or "Vin_Champagne" in tags:
            sec = "Bollicine"
        return sec, wine, producer, year or "-"
    return _shop_rows(vid, raw, parse)


def _norm(s: str) -> str:
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFD", (s or "").lower()) if not unicodedata.combining(c)).strip()


def b05_purvin(vid: str, raw: bytes) -> list[WineRow]:
    """Pur Vin: 'Cuvée 2022, Domaine' (vendor = vigneron); no magnums (Contenances tag), no sold-out."""
    def parse(p, title, blob):
        tags = p["tags"]
        if any(t.startswith("Contenances_") and t != "Contenances_75cl" for t in tags):
            return None
        if (p.get("type") or "").lower() != "vin":
            return None
        if "," in title:
            wine, producer = title.rsplit(",", 1)
        else:
            wine, producer = title, p.get("vendor")
        sec = _tag_section(wine, (p.get("body") or "").split("Cépage")[0][:200])
        return sec, _no_year(wine), producer, wine
    return _shop_rows(vid, raw, parse)


def b05_bbn(vid: str, raw: bytes) -> list[WineRow]:
    """B.B.N: title = cuvée, vendor = vigneron(s), type = style; no packs, beer, books, magnums."""
    def parse(p, title, blob):
        t = (p.get("type") or "").lower()
        if not re.search(r"vin|pet nat|champagne|cr[ée]mant", t) or re.search(r"pack|livre|bi[eè]re", t + " " + title.lower()):
            return None
        return _tag_section(t), _no_year(title), p.get("vendor"), title
    return _shop_rows(vid, raw, parse)


def b05_station(vid: str, raw: bytes) -> list[WineRow]:
    """Station La Cave: 'CUVÉE 2025' (upper case), vendor = domaine; no packs or magnums."""
    def parse(p, title, blob):
        v = p.get("vendor") or ""
        if re.search(r"pack", v + " " + title, re.I) or (p.get("type") or "").upper() != "VIN":
            return None
        return _tag_section(title), _no_year(title), v, title
    return _shop_rows(vid, raw, parse)


def b05_canal(vid: str, raw: bytes) -> list[WineRow]:
    """La Cave du Canal: wines are types vin rouge / vin blanc / Champagne / Mousseux / rosé;
    producer after ' - ' in the title, else from the first line of the description ('X – Domaine Y')."""
    def parse(p, title, blob):
        t = (p.get("type") or "").lower()
        if not re.search(r"^vin|champagne|mousseux|ros[ée]", t):
            return None
        wine, producer = _split_title_producer(title)
        if not producer:
            m = re.match(r"(.{4,90}?)\s+[–—-]\s+((?:Domaine|Maison|Château|Champagne|Clos|Mas|Famille|Cave)\b[^.,:;]{2,50}?)\s+(?:Le|La|Les|L’|L'|Ce|Cette|Un|Une|Situ|Issu|Au|À|Dans|Fondé|Né|Depuis)\b",
                         p.get("body") or "")
            if m:
                producer = clean_space(m.group(2))
                pw = producer.split(" ", 1)[-1]
                if pw.lower() in wine.lower():
                    wine = _tidy(re.sub(re.escape(pw), " ", wine, flags=re.I)) or wine
        sec = _tag_section(t)
        return sec, _no_year(wine), producer, title
    return _shop_rows(vid, raw, parse, only_available=False)


def b05_culinaries(vid: str, raw: bytes) -> list[WineRow]:
    """Culinaries: type Vin, vendor = domaine (not the shop's own boxes); no sold-out, magnums or coffrets."""
    def parse(p, title, blob):
        v = p.get("vendor") or ""
        if (p.get("type") or "") != "Vin" or re.search(r"culinaries", v, re.I):
            return None
        if re.search(r"\b(?:box|coffret|carte cadeau|abonne|pack|trio|duo|caisse|s[ée]lection|découvr|best of|tour de)\b",
                     title, re.I):
            return None
        wine = re.sub(r"(?i)\s*-?\s*75\s?cl\b", "", title)
        return _tag_section(wine, " ".join(p["tags"])), _no_year(wine), v, wine
    return _shop_rows(vid, raw, parse)


# ==========================================================================
# 2. PDF wine lists
# ==========================================================================
PRICE_END = re.compile(r"(?<![\d,.])((?:\d{1,3}(?:[ \u202f\xa0.]\d{3})+|\d+)(?:[.,]\d{1,2})?)\s*€?\s*$")
YEAR_START = re.compile(rf"^\s*({YEAR}|NM|NV|SA|S\.A\.|MV|NA)\b\s*", re.I)


def _pages(raw: bytes, layout: bool | str = True) -> list[str]:
    return _pdf_text(raw, layout=layout).split("\f")


def _cols(line: str) -> list[str]:
    return [c.strip() for c in re.split(r"\s{2,}|\t+", line.strip()) if c.strip()]


def _end_price(line: str) -> tuple[str, float | None]:
    m = PRICE_END.search(line)
    if not m or not re.search(r"\s|€|^", line[max(0, m.start() - 1):m.start() + 1]):
        return line, None
    return line[:m.start()].rstrip(), _num(m.group(1))


SMALL_WORDS = {"de", "du", "des", "la", "le", "les", "et", "und", "y", "di", "da", "del", "della", "von", "van", "d", "l", "en", "au", "aux"}


def _title(s: str | None) -> str | None:
    """'DOMAINE DE L’ANGLORE' -> 'Domaine de l’Anglore' (only for all-caps names)."""
    if not s or not s.isupper():
        return s
    out = []
    for i, w in enumerate(re.split(r"(\s+|-|’|')", s.lower())):
        out.append(w if (i and w in SMALL_WORDS) else re.sub(r"[^\W\d_]", lambda m: m.group().upper(), w, count=1))
    t = re.sub(r"\b1\s?Er\b", "1er", "".join(out))
    return re.sub(r"\b(l|d)([’'])(\w)", lambda m: m.group(1) + m.group(2) + m.group(3).upper(), t)


def _fix_er(s: str) -> str:
    """'Chablis 1 Cru' (superscript 'er' lost on its own line) -> 'Chablis 1er Cru'."""
    return re.sub(r"\b1\s+(Cru|Grand Cru)\b", r"1er \1", s)


def b05_bongeorges(vid: str, raw: bytes) -> list[WineRow]:
    """Le Bon Georges: 'YEAR  PRODUCER(—)  Wine « Cuvée »  price €', '—' = producer of the line above.
    The page footer names the category; skip glass pages, magnum pages, beer and cider."""
    rows: list[WineRow] = []
    section = "Vini"
    for page in _pages(raw):
        lines = [l for l in page.split("\n") if l.strip()]
        if not lines:
            continue
        foot = _norm(clean_space(lines[-1])).upper().replace(" ", "")
        txt = _norm(page).upper()
        if re.search(r"VINS AU VERRE|MAGNUMS & \+|\bBIERES\b|CIDRES & POIRES", txt):
            continue
        if "LES VINS ROUGES" in re.sub(r"\s+", " ", txt) or foot == "VINSROUGES":
            section = "Rossi"
        elif "LES VINS BLANCS" in re.sub(r"\s+", " ", txt) or foot in ("VINSBLANCS",):
            section = "Bianchi"
        sec = section
        if foot in ("CHAMPAGNE", "EFFERVESCENTS") and "COTEAUX CHAMPENOIS" not in txt:
            sec = "Bollicine"
        elif "ROSES" in foot:
            sec = "Rosati"
        elif "MŒLLEUX" in foot or "MOELLEUX" in foot or "DOUCEURS" in foot:
            sec = "Dolci"
        producer = None
        pend = None
        for line in lines:
            body, price = _end_price(line)
            if pend and not body.strip() and price:
                rows.append(_bg_row(vid, sec, *pend, price))
                pend = None
                continue
            if re.fullmatch(r"\s*er\s*", line):
                continue
            m = YEAR_START.match(body)
            if not m:
                continue
            year = m.group(1)
            cols = _cols(body[m.end():])
            if not cols:
                continue
            if len(cols) == 1:
                prod, wine = None, cols[0]
            else:
                prod, wine = cols[0], " ".join(cols[1:])
            prod = _tidy(re.sub(r"—+", " ", prod or ""))
            if prod:
                producer = _title(prod)
            wine = _fix_er(wine)
            if price is None:
                pend = (wine, producer, year, line)
                continue
            pend = None
            rows.append(_bg_row(vid, sec, wine, producer, year, line, price))
    return rows


def _bg_row(vid, sec, wine, producer, year, line, price):
    return _mk(vid, sec, wine, producer, line, price, year=year if re.fullmatch(YEAR, year) else "-")


HEAD_SECTIONS = [
    (r"\bsans alcool|analcool|non[- ]alcool", "SKIP"),
    (r"\bmagnums?\b|grands? formats?|j[ée]roboam", "SKIP"),
    (r"spiritueux|distillat|liqueurs?\b|digestifs?|eaux[- ]de[- ]vie|\bbi[eè]res?\b|cidres?|poir[ée]s|sak[ée]s?\b|cocktails?|"
     r"au verre|\bverres?\b|by the glass|coravin|\bcalvados\b|armagnac|cognac|\brhums?\b|whisk", "SKIP"),
    (r"champagnes?|bulles|effervescent|p[ée]tillant|sparkling|cr[ée]mants?", "Bollicine"),
    (r"\boranges?\b|mac[ée]ration|skin contact", "Orange"),
    (r"\bros[ée]s?\b", "Rosati"),
    (r"liquoreux|moelleux|mœlleux|\bdoux\b|sucr[ée]s|oxydatifs?|douceurs|mut[ée]s|fortifi|vins? doux|dessert|sweet", "Dolci"),
    (r"\bblancs?\b|\bwhites?\b", "Bianchi"),
    (r"\brouges?\b|\breds?\b", "Rossi"),
]


def _heading(line: str, max_len: int = 60) -> str | None:
    """Section named by a heading line (no price), 'SKIP' for sections to leave out, None if not a heading."""
    t = _norm(clean_space(line))
    if not t or len(t) > max_len:
        return None
    for rx, sec in HEAD_SECTIONS:
        if re.search(rx, t):
            return sec
    return None


def b05_compagnie(vid: str, raw: bytes) -> list[WineRow]:
    """La Compagnie St Germain: 'Appellation  Producteur - Cuvée  YEAR  price €'; in the Champagne pages the
    first column is the house. Magnums, non-alcoholic sparkling and spirits are left out."""
    rows: list[WineRow] = []
    section, skip, champ_mode = "Vini", False, False
    for line in _pdf_text(raw).split("\n"):
        if not line.strip():
            continue
        body, price = _end_price(line)
        if price is None:
            t = _norm(clean_space(line))
            if "nos magnums" in t or "spiritueux" in t:
                skip = True
                continue
            if re.match(r"les vins (blancs|rouges|roses)|les bulles|les champagnes", t) and "magnum" not in t:
                skip = False if "nos magnums" not in t else skip
            if t.startswith("quelques bulles"):
                champ_mode = False
                continue
            if t.startswith("la champagne") or t == "les bulles":
                champ_mode = True
            h = _heading(line)
            if h == "SKIP":
                if "sans alcool" in t:
                    section = "SKIP"
                continue
            if h:
                section = h if not (champ_mode and h in ("Bianchi",)) else "Bollicine"
                if champ_mode and h == "Rosati":
                    section = "Bollicine"
            elif t.startswith(("la ", "le ", "l'", "les ")) and not t.startswith("la champagne"):
                champ_mode = False
            continue
        if skip or section == "SKIP":
            continue
        cols = _cols(body)
        if len(cols) < 3 or not re.fullmatch(rf"{YEAR}|NM|NV|SA", cols[-1]):
            continue
        year, first, rest = cols[-1], cols[0], " ".join(cols[1:-1])
        if champ_mode:
            m = re.match(r"(.+?)\s+-\s+(1er Cru|Grand Cru)$", first)
            prod, wine = (m.group(1), f"Champagne {m.group(2)} {rest}") if m else (first, f"Champagne {rest}")
        else:
            pr = re.split(r"\s+-\s*|\s*-\s+", rest, maxsplit=1)
            prod, cuv = pr[0], (pr[1] if len(pr) > 1 else "")
            wine = f"{first} {cuv}".strip()
            if not cuv and re.match(r"(?i)(ch[âa]teau|clos)\b", prod):
                wine = f"{first} {prod}"
        rows.append(_mk(vid, section, wine, prod, line, price, year=year if re.fullmatch(YEAR, year) else "-"))
    return rows


def _ochateau_decode(page: str) -> str:
    """Ô Chateau's PDF font maps every glyph 29 code points down (accented letters 62 down): shift it back.
    Pages in a normal font (few control characters) are left as they are."""
    if page.count("\x03") < 5:
        return page
    out = []
    for c in page:
        o = ord(c)
        if c in " \n\f":
            out.append(c)
        elif o < 0x80 - 29:
            out.append(chr(o + 29))
        elif 0x80 <= o <= 0xC1:
            out.append(chr(o + 62))
        elif o == 0x151:
            out.append("’")
        elif o == 0x110:
            out.append("œ")
        else:
            out.append(c)
    return "".join(out)


def _caps_title(s: str) -> str:
    """'POUILLY-FUISSÉ' -> 'Pouilly-Fuissé', 'CHASSAGNE-MONTRACHET PREMIER CRU' -> 'Chassagne-Montrachet Premier Cru'."""
    return _title(s) if s.isupper() else s


def b05_ochateau(vid: str, raw: bytes) -> list[WineRow]:
    """Ô Chateau: page header = category (Bulles, Blancs, Oranges, Rosés, Rouges, Fortifiés, Liquoreux, Grands
    Contenants, Bières, Cidres); upper-case headings = appellation; rows 'YEAR  Domaine - Cuvée  price'.
    The text is shifted (see _ochateau_decode); '&' and apostrophes are lost in it and put back."""
    rows: list[WineRow] = []
    section, appellation = "Vini", ""
    for page in _pages(raw):
        page = _ochateau_decode(page)
        lines = [l for l in page.split("\n") if l.strip()]
        if not lines:
            continue
        head = _norm(lines[0].strip())
        for k, v in (("bulles", "Bollicine"), ("blancs", "Bianchi"), ("oranges", "Orange"), ("ros", "Rosati"),
                     ("rouges", "Rossi"), ("fortifi", "Dolci"), ("liquoreux", "Dolci"), ("grands contenants", "SKIP"),
                     ("bi", "SKIP"), ("cidres", "SKIP")):
            if head.startswith(k):
                section = v
                break
        if section == "SKIP":
            continue
        for line in lines[1:]:
            m = re.match(rf"^\s*({YEAR}|NM|NV|SA)\s+(\S.*?)\s{{2,}}(\d[\d .]*)\s*$", line)
            if not m:
                t = line.strip()
                if t.isupper() and len(t) < 60 and not re.search(r"\d", t) and t not in ("BLANC", "ROUGE", "ROSÉ", "ORANGE"):
                    appellation = t
                continue
            year, text, price = m.group(1), m.group(2), _num(m.group(3))
            text = re.sub(r"(?<=\w) {3}(?=\w)", " & ", text.strip())
            text = re.sub(r"\b([LDdl]) (?=[A-ZÀ-ÝÉa-zé])", r"\1’", text)
            parts = [x.strip() for x in text.split(" - ")]
            if not PROD_WORD.match(parts[0]):
                k = next((i for i, x in enumerate(parts[1:], 1) if PROD_WORD.match(x)), None)
                if k:
                    parts.insert(0, parts.pop(k))           # 'Les Plantes - Domaine de Cassiopée'
            prod, cuv = parts[0], " - ".join(parts[1:])
            app = re.sub(r"\b([LDdl]) (?=[A-ZÀ-ÝÉa-zé])", r"\1’", _caps_title(appellation))
            wine = f"{app} {cuv}".strip() if app.lower() not in cuv.lower() else cuv
            if not cuv and re.match(r"(?i)(ch[âa]teau|clos)\b", prod):
                wine = f"{app} {prod}"
            rows.append(_mk(vid, section, wine or app, prod, line, price, year=year if re.fullmatch(YEAR, year) else "-"))
    return rows


# ==========================================================================
# 3. HTML wine lists
# ==========================================================================
PANEL_SECTIONS = [("bulles", "Bollicine"), ("blanc", "Bianchi"), ("orange", "Orange"), ("rose-et-rouge-clair", "Rossi"),
                  ("rouge", "Rossi"), ("oxydatif", "Dolci"), ("doux", "Dolci"), ("rose", "Rosati")]


def b05_resistants(vid: str, raw: bytes) -> list[WineRow]:
    """Les Résistants / La Table des Résistants (same WordPress plugin, class prefix cvlr- or cvap-):
    tab panels per colour, then domaine blocks (name, vigneron · village) with wines (name, year, appellation,
    price). Panels for glasses, magnums, beer/cider, soft drinks, coffee and spirits are skipped, and so is
    every wine with the 1,5 L badge."""
    soup = _soup(raw)
    rows: list[WineRow] = []
    for panel in soup.select("div[id*='-panel-']"):
        pid = panel.get("id", "").split("-panel-", 1)[-1]
        sec = next((v for k, v in PANEL_SECTIONS if k in pid), None)
        if not sec or re.search(r"verre|magnum|biere|cidre|spiritueux|boisson|cafe", pid):
            continue
        for dom in panel.select("div[class$='-domaine']"):
            pn = dom.select_one("p[class$='-domaine-nom']")
            producer = clean_space(pn.get_text(" ")) if pn else None
            for li in dom.select("li[class$='-vin']"):
                nom = li.select_one("span[class$='-vin-nom']")
                if not nom or nom.select_one("span[class$='-badge-mag']"):
                    continue
                name = clean_space(nom.get_text(" "))
                yr = li.select_one("span[class$='-vin-annee']")
                app = li.select_one("span[class$='-vin-app']")
                pr = li.select_one("meta[itemprop='price']")
                year = clean_space(yr.get_text()) if yr else "-"
                app = clean_space(app.get_text(" ")) if app else ""
                if NOT_WINE_RX.search(app + " " + name) or HALF_RX.search(year + " " + name):
                    continue
                appc = re.sub(r"^(?:AOP|AOC|IGP|DOC|DOCG|DO)\s+", "", app)
                wine = name if (not appc or _norm(appc) in _norm(name)) else f"{appc} {name}"
                price = _num(pr.get("content")) if pr else None
                if price is not None and price < 10:
                    price = None                              # '4' for a Chénas: typo on the site
                rows.append(_mk(vid, sec, wine, producer, f"{producer} | {name} | {year} | {app} | {price}", price,
                                year=year if re.fullmatch(YEAR, year) else "-"))
    return rows


def _despace(t: str) -> str:
    """'R O U G E / RE D' -> 'ROUGE / RED', 'L E S B O U T E I L L E S' -> 'LESBOUTEILLES'."""
    return re.sub(r"(?<=\b\w) (?=\w\b)", "", t)


LOC_TAIL = re.compile(r"\s+[A-Z]{1,2}\d{1,2}(?:\s*/\s*[A-Z]{1,2}\d{1,2})*\s*$")


def _prod_cuvee(text: str) -> tuple[str, str]:
    """'Domaine Huet, « Clos du Bourg »' -> ('Domaine Huet', '« Clos du Bourg »')."""
    m = re.match(r"(.+?),\s*(«.*|“.*|\".*)$", text)
    if m:
        return m.group(1), m.group(2)
    if "," in text:
        a, b = text.split(",", 1)
        return a, b
    return text, ""


def b05_parisiens(vid: str, raw: bytes) -> list[WineRow]:
    """Les Parisiens: bottles start at 'LES BOUTEILLES'; 'APPELLATION  Domaine, « Cuvée »  YEAR  price €';
    in the Champagne pages the first column is the house. Main sections are bilingual headings
    (BLANC/WHITE, ROUGE / RED, BULLES/SPARKLING, EN DOUCEUR / SWEETS); magnums are left out."""
    rows: list[WineRow] = []
    started, main, champ = False, "Vini", False
    for line in _pdf_text(raw).split("\n"):
        if not line.strip():
            continue
        line = LOC_TAIL.sub("", line)
        body, price = _end_price(line)
        t = _despace(_norm(clean_space(line))).upper()
        if not started:
            started = "LESBOUTEILLES" in t.replace(" ", "")
            continue
        if price is None:
            if "/" in t and len(t) < 40:
                h = _heading(t.replace("/", " "))
                main = {"SKIP": "SKIP"}.get(h, h) or main
                if "DOUCEUR" in t or "SWEET" in t:
                    main = "Dolci"
                champ = False
            elif "CHAMPAGNE" in t and main == "Bollicine":
                champ = True
            elif t.startswith(("LA ", "LE ", "LES ")) and len(t) < 40:
                champ = False
            continue
        cols = _cols(body)
        if len(cols) < 3 or BIG_RX.search(body):
            continue
        year = cols[-1]
        if not re.fullmatch(rf"{YEAR}(?:\s*/\s*{YEAR})?|NM|NV|SA", year):
            continue
        first, rest = cols[0], " ".join(cols[1:-1])
        sec = main
        if champ or (main == "Bollicine" and first.isupper() and not re.search(r"CR[ÉE]MANT|VIN|AOC|IGP", first)):
            prod, wine = _title(first), f"Champagne {rest}" if "champagne" not in rest.lower() else rest
            sec = "Bollicine"
        else:
            prod, cuv = _prod_cuvee(rest)
            wine = f"{_caps_title(first)} {cuv}".strip()
            if re.search(r"(?i)cr[ée]mant|p[ée]tillant", first + " " + cuv):
                sec = "Bollicine"
        if sec == "SKIP":
            continue
        rows.append(_mk(vid, sec, wine, prod, line, price, year=year[:4] if re.match(YEAR, year) else "-"))
    return rows


FARMING = re.compile(r"^(?:vin\s+)?(?:biodynamie|biodynamique|biologique|bio|naturel|nature|raisonn[ée]e|[ée]cologique|"
                     r"conventionnel(?:le)?|hve|en conversion)\s*", re.I)


def b05_christine(vid: str, raw: bytes) -> list[WineRow]:
    """Le Christine (Becs Parisiens): page title = region (skip VINS AU VERRE, MAGNUM, DIGESTIFS, BOISSONS);
    'VIN BLANC WHITE WINE' headings; indented headings = appellation; rows
    'YEAR Domaine - Cuvée | Farming Grapes  price', wrapped onto the next line."""
    rows: list[WineRow] = []
    section = "Vini"
    for page in _pages(raw):
        lines = [l for l in page.split("\n") if l.strip()]
        title = next((l.strip() for l in lines if re.match(r"\s{20,}[A-ZÉÈ][A-ZÉÈÔÛ' &-]+$", l)), "")
        if not title or re.search(r"VERRE|MAGNUM|DIGESTIF|BOISSON|SOMMAIRE", title):
            continue
        if title == "CHAMPAGNE":
            section = "Bollicine"
        elif section == "Bollicine":
            section = "Vini"
        sub, last = "", None
        for line in lines:
            if line.lstrip().startswith(("PRIX TTC", "TOUTES NOS")):
                continue
            m = re.match(rf"^\s*({YEAR}|NM|NA|NV|SA)\s+(.+?)\s*\|\s*(.+?)\s+(\d+(?:[.,]\d+)?)\s*$", line)
            if m:
                year, text, grapes, price = m.groups()
                last = {"sec": section, "year": year, "text": text.strip(), "grapes": FARMING.sub("", grapes.strip()),
                        "price": _num(price), "sub": sub, "raw": line}
                rows.append(last)
                continue
            t = line.strip()
            if re.match(r"^(VIN|VINS)\s+(BLANC|ROUGE|ROS[ÉE]|ORANGE|DOUX|MOELLEUX|LIQUOREUX)", t) or t in ("BLANC WHITE", "ROSÉ ROSÉ", "ROSE ROSE"):
                h = _heading(t.split(" WINE")[0])
                if title != "CHAMPAGNE" and h:
                    section = h
                sub, last = "", None
                continue
            indent = len(line) - len(line.lstrip())
            if last and 4 <= indent <= 7 and not t.isupper() and not re.search(r"\d{2,}\s*$", t):
                parts = _cols(line)
                if "|" not in line and len(parts) >= 1:
                    last["text"] += " " + parts[0]
                    if len(parts) > 1:
                        last["grapes"] += " " + parts[1]
                    continue
            if 3 <= indent < 20 and len(t) < 50 and not re.search(r"\d|\|", t):
                sub, last = t, None
            elif indent < 3 and len(t) < 50:
                sub, last = "", None
    out = []
    for r in rows:
        parts = [x.strip() for x in re.split(r"\s+-\s+|\s+-$", r["text"]) if x.strip()]
        prod, rest = parts[0], [x for x in parts[1:] if x.lower() not in ("domaine",) and not re.fullmatch(YEAR, x)]
        sub = _caps_title(r["sub"])
        if sub and _norm(sub) in ("les vins de france", "vin de france", "les vins de pays"):
            sub = "Vin de France"
        wine = " ".join(([sub] if sub and _norm(sub) not in _norm(" ".join(rest)) else []) + [" - ".join(rest)]).strip()
        if not wine:
            wine = r["grapes"] or prod
        out.append(_mk(vid, r["sec"], wine, prod, r["raw"], r["price"],
                       year=r["year"] if re.fullmatch(YEAR, r["year"]) else "-", grapes=r["grapes"] or None))
    return out


def _year_ok(y: str) -> str:
    return y if re.fullmatch(YEAR, y or "") else "-"


def b05_chocho(vid: str, raw: bytes) -> list[WineRow]:
    """Chocho (Becs Parisiens): pages titled 'LES VINS EFFERVESCENTS / BLANCS / ORANGES / ROSÉS / ROUGES'
    (glass, Coravin, large-format, digestif, beer and drinks pages are skipped); column-0 headings =
    appellation; rows 'YEAR  PRODUCER  Cuvée  price €' (producer left blank = same as above)."""
    rows: list[WineRow] = []
    for page in _pages(raw):
        lines = [l for l in page.split("\n") if l.strip()]
        title = next((clean_space(l) for l in lines if re.match(r"\s{10,}LES VINS ", l)), "")
        if not title or "GRANDS FORMATS" in title:
            continue
        sec = _heading(title.replace("ÉTRANGERS", "")) or "Vini"
        champ = sec == "Bollicine"
        sub, producer = "", None
        for line in lines:
            body, price = _end_price(line)
            m = YEAR_START.match(body) if price else None
            if not m:
                if price is None and re.match(r"^\S", line) and len(line.strip()) < 50 and not re.search(r"\d", line):
                    sub = line.strip()
                continue
            cols = _cols(body[m.end():])
            if not cols:
                continue
            if len(cols) == 1:
                if cols[0].isupper():
                    producer, cuv = _title(cols[0]), ""
                else:
                    cuv = cols[0]
            else:
                producer, cuv = _title(cols[0]), " ".join(cols[1:])
            if champ:
                wine = cuv if re.search(r"(?i)champagne|cr[ée]mant|p[ée]t", cuv + " " + sub) else f"Champagne {cuv}"
                if re.search(r"(?i)cr[ée]mant|vin de france|p[ée]t", sub) and _norm(sub) not in _norm(cuv):
                    wine = f"{sub} {cuv}"
            else:
                wine = f"{sub} {cuv}".strip() if _norm(sub) not in _norm(cuv) else cuv
            if HALF_RX.search(cuv):
                continue
            rows.append(_mk(vid, sec, wine, producer, line, price, year=_year_ok(m.group(1))))
    return rows


def b05_grains(vid: str, raw: bytes) -> list[WineRow]:
    """grain[s] (Becs Parisiens): parts titled 'NOS GRAINS DE RAISINS EFFERVESCENTS / BLANCS / ORANGE / ROUGES';
    glasses, beer, cider, sake, spirits, soft drinks, half bottles and magnums are skipped. Rows
    'YEAR  Domaine - Cuvée  price €' (sparkling: 'YEAR  Cuvée - ... - Maison'), wrapped onto the next line
    at the same indent; indented headings = appellation."""
    rows: list[dict] = []
    section, skip, app, last = "Vini", True, "", None
    for line in _pdf_text(raw).split("\n"):
        if not line.strip():
            last = None if not line.strip() else last
            continue
        t = clean_space(line)
        u = _norm(t).upper()
        if u.startswith("NOS GRAINS") or u.startswith("NOS POMMES"):
            skip = not u.startswith("NOS GRAINS DE RAISINS")
            if not skip:
                section = _heading(u.replace("NOS GRAINS DE RAISINS", "")) or "Vini"
            last = None
            continue
        if re.match(r"(DEMI-BOUTEILLE|MAGNUM|JEROBOAM)", u):
            skip, last = True, None
            continue
        if skip or u.startswith("PRIX TTC") or re.fullmatch(r"\d{1,3}", t):
            continue
        if u in ("LIQUOREUX", "ROSE") or u.startswith("LIQUOREUX"):
            section = "Dolci" if u.startswith("LIQUOREUX") else ("Bollicine" if section == "Bollicine" else "Rosati")
            continue
        body, price = _end_price(line)
        m = re.match(rf"^(\s*)({YEAR}|NM|NV|SA)(\s+)(\S.*)$", body) if price else None
        if m:
            last = {"sec": section, "year": m.group(2), "text": m.group(4).strip(), "price": price,
                    "app": app, "col": m.start(4), "raw": line}
            rows.append(last)
            continue
        indent = len(line) - len(line.lstrip())
        if last and price is None and abs(indent - last["col"]) <= 1:
            last["text"] += " " + t
            continue
        last = None
        if price is None and len(t) < 50 and not re.search(r"\d", t):
            if 3 <= indent < 11:
                app = t
            elif indent < 3 and section == "Bollicine" and t.isupper():
                app = t if re.search(r"CR[ÉE]MANT|VIN|P[ÉE]T|CHAMPAGNE", u) else ("CHAMPAGNE" if "CHAMPAGNE" in app.upper() or not app else app)
    out = []
    for r in rows:
        txt = re.sub(r"\s*-\s*$", "", r["text"])
        parts = [x.strip() for x in re.split(r"\s+-\s*|\s*-\s+", txt) if x.strip()]
        if HALF_RX.search(txt) or BIG_RX.search(txt) or not parts:
            continue
        if r["sec"] == "Bollicine" and len(parts) > 1:
            prod, cuv = parts[-1], " - ".join(parts[:-1])
        else:
            prod, cuv = parts[0], " - ".join(parts[1:])
        app = _caps_title(r["app"])
        if r["sec"] == "Bollicine" and not re.search(r"(?i)champagne|cr[ée]mant|p[ée]t|vin|vdf", app + cuv):
            app = "Champagne"
        wine = f"{app} {cuv}".strip() if app and _norm(app) not in _norm(cuv) else (cuv or app)
        out.append(_mk(vid, r["sec"], wine, prod, r["raw"] + " " + txt, r["price"], year=_year_ok(r["year"])))
    return out


def b05_bonvivant(vid: str, raw: bytes) -> list[WineRow]:
    """Bonvivant: bottles after 'Nos Vins' (the glass list comes first); colour headings; entries
    'YEAR - Appellation - Cuvée | Grapes   price €  [take-away €]', grapes may wrap, the last line of the
    block is the domaine. Magnums / Jéroboams at the end get their format; the take-away price goes in
    the flag takeaway:<price>."""
    lines = _pdf_text(raw).split("\n")
    rows: list[WineRow] = []
    started, section, fmt = False, "Vini", 750
    blocks: list[dict] = []
    cur = None
    for line in lines:
        t = clean_space(line)
        if not started:
            started = t == "Nos Vins"
            continue
        m = re.match(rf"^({YEAR}|NM|NV|SA)\s*-\s*(.+?)\s{{2,}}(\d+(?:[.,]\d+)?)\s*€(?:\s+(\d+(?:[.,]\d+)?)\s*€)?\s*$", line.strip())
        if m:
            cur = {"m": m, "sec": section, "fmt": fmt, "extra": [], "raw": t}
            blocks.append(cur)
            continue
        if not t or t.startswith(("L'abus", "TVA", "Prix")):
            cur = None
            continue
        if t in ("Nos Magnums", "Nos Jéroboams", "Nos Jeroboams"):
            fmt = 1500 if "Magnum" in t else 3000
            cur = None
            continue
        h = _heading(t) if t.isupper() else None
        if h and line.startswith(" " * 20):
            section, cur = h, None
            continue
        if t.isupper() and line.startswith("    "):
            cur = None                                     # region heading
            continue
        if cur is not None:
            cur["extra"].append(t)
    for b in blocks:
        year, text, price, take = b["m"].groups()
        if not b["extra"]:
            continue
        producer = b["extra"][-1]
        left, _, grapes = text.partition("|")
        grapes = clean_space(" ".join([grapes.replace("|", " ")] + b["extra"][:-1]))
        parts = [re.sub(r"^(?:AOC|AOP|IGP|VDF)\s+", "", x.strip()) for x in left.split(" - ")
                 if x.strip() and not re.match(r"(?i)d[ée]gorg", x.strip())]
        wine = " ".join(parts)
        r = _mk(vid, b["sec"], wine, producer, b["raw"], _num(price), year=_year_ok(year), fmt=b["fmt"],
                grapes=grapes or None)
        if take:
            r.flags.append(f"takeaway:{_num(take):g}")
        rows.append(r)
    return rows


def _app_cuvee_prod(text: str) -> tuple[str, str | None]:
    """'Saumur, « Clos Romans » Domaine des Roches Neuves' -> ('Saumur « Clos Romans »', 'Domaine des Roches Neuves');
    'Saumur, Domaine du Collier' -> ('Saumur', 'Domaine du Collier')."""
    text = _tidy(text)
    if "»" in text:
        i = text.rindex("»") + 1
        wine, prod = text[:i], _tidy(text[i:])
        return clean_space(wine.replace(",", " ").replace(" ,", "")), prod or None
    if "," in text:
        wine, prod = text.rsplit(",", 1)
        return _tidy(wine), _tidy(prod) or None
    return text, None


def b05_frenchie(vid: str, raw: bytes) -> list[WineRow]:
    """Frenchie Bar à Vins: 'Appellation, « Cuvée » Domaine   YEAR   price'; section from the page headings
    (Champagnes, Bulles d'Ailleurs, Vins Blancs/Rouges/Rosés/Oranges, Vins mutés); the size headings
    (75cl, 62cl, 150cl, 300cl) give the format: large formats, 'Les Magnums'/'Les Jéroboams' and
    'Sans Alcool' pages are left out."""
    rows: list[WineRow] = []
    section, fmt, skip = "Vini", 750, False
    for line in _pdf_text(raw).split("\n"):
        t = clean_space(line)
        if not t:
            continue
        mf = re.fullmatch(r"(\d{2,3})cl", t)
        if mf:
            fmt = int(mf.group(1)) * 10
            continue
        if re.match(r"(?i)(les magnums|les j[ée]roboams|sans alcool|spiritueux|digestif)", t):
            skip = True
            continue
        if re.match(r"(?i)(champagnes\b|bulles d|vins (blancs|rouges|ros[ée]s|oranges|mut[ée]s))", t) and len(t) < 30:
            section = "Bollicine" if re.match(r"(?i)champagne|bulles", t) else (
                "Dolci" if "mut" in t.lower() else _heading(t) or section)
            if not re.match(r"(?i)vins rouges", t) or not skip:
                skip = False if not skip else skip
            continue
        m = re.match(rf"^(.+?)\s{{2,}}({YEAR}|NM|NV|SA)?\s*(\d+)\s*$", t if False else line.strip())
        if not m or skip or fmt >= 1500 or len(m.group(1)) < 6:
            continue
        text, f = m.group(1), fmt
        mh = re.search(r"\(\s*(37[.,]5|50)\s?cl\s*\)", text)
        if mh:
            f, text = (375 if mh.group(1).startswith("37") else 500), text.replace(mh.group(0), " ")
        wine, prod = _app_cuvee_prod(text)
        if NOT_WINE_RX.search(wine):
            continue
        rows.append(_mk(vid, section, wine, prod, line, _num(m.group(3)), year=_year_ok(m.group(2) or "-"), fmt=f))
    return rows


def _known(text: str, where: str = "prefix") -> str | None:
    """Longest producer from producers.json that starts (or ends) the text, as printed in the text."""
    from .producers import _n, _table
    tab = _table()
    toks = text.split()
    best = None
    for k in range(1, min(6, len(toks)) + 1):
        part = toks[:k] if where == "prefix" else toks[-k:]
        key = _n(" ".join(part))
        if key in tab and (len(key) >= 5 or " " in key):
            best = " ".join(part)
    return best


def _split_known(text: str, where: str = "prefix") -> tuple[str, str | None]:
    p = _known(text, where)
    if not p:
        return text, None
    rest = text[len(p):] if where == "prefix" else text[:-len(p)]
    return _tidy(rest) or text, p


def _app_year_rest(text: str) -> tuple[str, str, list[str]] | None:
    """'Margaux 2018 AOC, Château Labégorce, Famille Perrodo' -> ('Margaux', '2018', ['Château Labégorce', ...])."""
    m = re.match(rf"^(.+?)\s+({YEAR}(?:/\d{{2,4}})?)\s*(?:AOC|AOP|IGP|DOC|DOCG)?\s*,?\s*(.*)$", text)
    if not m:
        return None
    app, year, rest = m.groups()
    app = re.sub(r"\s+(?:AOC|AOP|IGP)$", "", app)
    parts = [x.strip() for x in re.split(r",(?![^«]*»)", rest) if x.strip()]
    return app, year[:4], parts


def _cuvee_and_producer(parts: list[str]) -> tuple[str, str | None]:
    cuv = [x for x in parts if "«" in x or "»" in x]
    others = [x for x in parts if x not in cuv]
    prod = next((x for x in others if PROD_WORD.match(x)), others[0] if others else None)
    if prod and "«" in prod:
        prod = None
    for x in cuv:                                    # 'Château Miraval «Muse»'
        m = re.match(r"(.+?)\s*(«.*»)$", x)
        if m and not prod:
            prod = m.group(1)
            cuv = [m.group(2) if y == x else y for y in cuv]
    extra = [x for x in others if x != prod and not re.match(r"(?i)famille|[A-Z]\.\s?\w+$|\d", x)]
    return " ".join(cuv + extra), prod


def b05_buddhabar(vid: str, raw: bytes) -> list[WineRow]:
    """Buddha-Bar: pages titled Champagnes / Vins Blancs / Vins Rouges / Vins Rosés / Vins Méthode Nature /
    Vins d'exception (cocktail, spirit, sake, glass, magnum, digestif and drink pages skipped; champagne by
    the glass skipped). Champagne rows 'House Cuvée AOC  bottle  [magnum]' (house from producers.json or
    the first word); wine rows 'Appellation YEAR AOC, «Cuvée», Producteur  price'."""
    rows: list[WineRow] = []
    for page in _pages(raw):
        lines = [l for l in page.split("\n") if l.strip()]
        if not lines:
            continue
        title = _norm(lines[0].strip())
        if not re.match(r"champagnes|vins (blancs|rouges|ros|methode|d.exception)", title):
            continue
        champ = title.startswith("champagnes")
        sec = "Bollicine" if champ else (_heading(title) or "Vini")
        skip = False
        for line in lines[1:]:
            t = clean_space(line)
            if re.search(r"(?i)à la coupe|au verre", t):
                skip = True
                continue
            if t.isupper() and len(t) < 50:
                skip = False
                if not champ:
                    h = _heading(t)
                    if h and h != "SKIP" and title.startswith(("vins methode", "vins d")):
                        sec = h
                continue
            if skip or t.startswith(("Net prices", "Prix nets", "=")):
                continue
            m = re.match(r"^(.+?)\s{2,}(\d[\d ]*?)(?:\s{2,}(\d+))?\s*$", line.strip())
            if not m or re.fullmatch(r"\(?\d{4}\)?", m.group(1).strip()):
                continue
            text, price = m.group(1).strip(), _num(m.group(2))
            if champ:
                wine, prod = _split_known(re.sub(r"\s+AOC$", "", text))
                if not prod:
                    w = text.split()
                    prod, wine = (w[0], " ".join(w[1:])) if len(w[0]) > 2 else (None, text)
                wine = re.sub(r"\s+AOC\b", "", f"Champagne {wine}")
                yr = YEAR_RX.search(wine)
                rows.append(_mk(vid, "Bollicine", wine, prod, line, price, year=yr.group(0) if yr else "-"))
                continue
            ayr = _app_year_rest(text)
            if not ayr:
                continue
            app, year, parts = ayr
            cuv, prod = _cuvee_and_producer(parts)
            rows.append(_mk(vid, sec, f"{app} {cuv}".strip(), prod, line, price, year=year))
    return rows


SIZE_HEAD = re.compile(r"(\d{1,3}(?:[.,]\d)?)\s?CL\b", re.I)


def _size_cols(line: str) -> list[tuple[int, int]] | None:
    """Header like 'BRUT   12,5 CL   75CL   150CL' -> [(centre, ml), ...] or None."""
    ms = list(SIZE_HEAD.finditer(line))
    if not ms or len(re.sub(SIZE_HEAD, "", line).strip()) > 40:
        return None
    return [((m.start() + m.end()) // 2, int(round(float(m.group(1).replace(",", ".")) * 10))) for m in ms]


def _bottle_from_cols(line: str, cols: list[tuple[int, int]] | None, want: int = 750) -> tuple[str, float | None] | None:
    """Text and the price in the 75 cl column (by order when the counts match, else nearest position);
    None when the row has no 75 cl price ('•')."""
    line = line.replace("\t", "    ")
    m = re.search(r"((?:\s{2,}(?:\d{1,3}(?: \d{3})?|\d{4,5}|•))+)\s*$", line)
    if not m:
        return None
    text = line[:m.start()].rstrip()
    toks = [(x.start() + m.start(), x.group(0)) for x in re.finditer(r"\d+(?: \d{3})?|•", m.group(1))]
    if not toks:
        return None
    if not cols:
        return text, _num(toks[0][1]) if toks[0][1] != "•" else None
    sizes = [c[1] for c in cols]
    if want not in sizes:
        return None
    if len(toks) == len(cols):
        tok = toks[sizes.index(want)][1]
    else:
        centre = cols[sizes.index(want)][0]
        near = min(toks, key=lambda x: abs(x[0] + len(x[1]) / 2 - centre))
        others = [c for c in cols if c[1] != want]
        if others and min(abs(near[0] - c[0]) for c in others) < abs(near[0] - centre):
            return None
        tok = near[1]
    return (text, None) if tok == "•" else (text, _num(tok))


def b05_bonnie(vid: str, raw: bytes) -> list[WineRow]:
    """Bonnie (SO/ Paris): the 'Au verre' page is skipped; size headers (12,5 CL / 37,5CL / 75CL / 150CL / 300CL)
    decide which number is the bottle price, rows without a 75 cl price are left out. Rows
    'Appellation, [Cuvée,] Producteur, YEAR' (Champagne: 'Maison, Cuvée, YEAR')."""
    rows: list[WineRow] = []
    section, cols = "Vini", None
    for page in _pages(raw):
        lines = [l for l in page.split("\n") if l.strip()]
        if not lines or lines[0].strip().lower().startswith("au verre"):
            continue
        for line in lines:
            t = clean_space(line)
            low = _norm(t)
            if re.fullmatch(r"champagnes|vins? (blancs?|rouges?|ros[eé]s?|doux|liquoreux)", low):
                section = "Bollicine" if low.startswith("champagne") else _heading(low) or section
                cols = None
                continue
            c = _size_cols(line)
            if c:
                cols = c
                continue
            if t.isupper() and len(t) < 40:
                continue
            got = _bottle_from_cols(line, cols)
            if not got or got[1] is None:
                continue
            text, price = got
            parts = [x.strip() for x in text.split(",") if x.strip()]
            year = parts.pop() if parts and re.fullmatch(YEAR, parts[-1]) else "-"
            if not parts or price is None or price < 20:
                continue
            if section == "Bollicine":
                prod, wine = parts[0], " ".join(["Champagne"] + parts[1:])
                if len(parts) == 1:
                    wine, prod = _split_known(parts[0])
                    wine = "Champagne " + (wine if prod else parts[0])
            else:
                parts[0] = re.sub(r"^IGP \*\s*", "IGP ", parts[0])
                prod = parts[-1] if len(parts) > 1 else None
                wine = " ".join(parts[:-1] if len(parts) > 1 else parts)
            yr = year if year != "-" else (YEAR_RX.search(text).group(0) if YEAR_RX.search(text) else "-")
            rows.append(_mk(vid, section, wine, prod, line, price, year=yr))
    return rows


def _caps_prefix(name: str) -> str:
    """'CHAMPAGNE Premier Cru "Le Cran"' -> 'Champagne Premier Cru "Le Cran"' (only the leading upper-case words)."""
    m = re.match(r"^((?:[A-ZÀ-Ý0-9'’\-]{2,}\s*)+)(.*)$", name)
    if not m or not re.search(r"[A-ZÀ-Ý]{3}", m.group(1)):
        return name
    return clean_space(_title(m.group(1).strip()) + " " + m.group(2))


def b05_grandebrasserie(vid: str, raw: bytes) -> list[WineRow]:
    """Grande Brasserie: <div class="vins__region" data-titre-region="Bourgogne (rouges)"> with <li class="vin">:
    vin__nom ('APPELLATION "Cuvée"' + vin__millesime), vin__prix ('€140'), vin__description
    ('Domaine — grapes (style)'). The digestif block and the glass list are left out."""
    rows: list[WineRow] = []
    for reg in _soup(raw).select("div.vins__region"):
        title = reg.get("data-titre-region") or ""
        if re.search(r"(?i)digestif|ap[ée]ritif|bi[eè]re|cocktail|verre", title):
            continue
        sec = "Bollicine" if "champagne" in title.lower() else ("Dolci" if "stick" in title.lower() else
                                                                  (_heading(re.sub(r".*\(", "", title)) or "Vini"))
        for li in reg.select("li.vin"):
            nom = li.select_one(".vin__nom")
            if not nom:
                continue
            mil = nom.select_one(".vin__millesime")
            year = clean_space(mil.get_text()).strip("— ") if mil else "-"
            if mil:
                mil.extract()
            name = _caps_prefix(clean_space(nom.get_text(" ")))
            pr = li.select_one(".vin__prix")
            desc = li.select_one(".vin__description")
            d = clean_space(desc.get_text(" ")) if desc else ""
            prod, _, grapes = d.partition(" — ")
            if re.search(r"\d\s?%", prod):
                prod, grapes = "", d
            if HALF_RX.search(name) or BIG_RX.search(name):
                continue
            s2 = sec
            if s2 in ("Bianchi", "Vini") and re.search(r"(?i)\bros[ée]\b", name):
                s2 = "Rosati"
            rows.append(_mk(vid, s2, name, prod or None, f"{name} | {year} | {d}", _num(pr.get_text()) if pr else None,
                            year=_year_ok(year), grapes=grapes or None))
    return rows


DOM_WORD = re.compile(r"\b(?:Domaine|Dom\.|Château|Ch\.|Clos|Maison|Mas|Famille|Cave|Caves|Bodegas?|Weingut|Tenuta|"
                      r"Azienda(?: Agricola)?|Cantina|Quinta|Celler)\s+\S")


def _tail_prod(name: str, extra: tuple[str, ...] = ()) -> tuple[str, str | None]:
    """Producer at the end of a name: 'Muscadet ... Le Verger Domaine Luneau-Papin' -> ('Muscadet ... Le Verger',
    'Domaine Luneau-Papin'); the last 'Domaine/Château/...' outside quotes wins. Else a house name from
    `extra`, else producers.json (suffix, then prefix)."""
    name = re.sub(r"(?:\s+(?:Bio|/|Nature|Biodynamie))+\s*$", "", name)
    ms = [m for m in DOM_WORD.finditer(name) if m.start() > 0 and (name[:m.start()].count('"') % 2 == 0)
          and not re.search(r"[«“]", name[m.start():])]
    if ms:
        m = ms[-1]
        if m.group(0).startswith("Clos") and len(ms) == 1 and re.search(r"(?i)\b(?:1er cru|grand cru|cru)\s*$", name[:m.start()]):
            pass
        else:
            return _tidy(name[:m.start()]), _tidy(name[m.start():])
    for e in extra:
        if re.search(rf"\b{re.escape(e)}\b", name):
            return _tidy(re.sub(rf"\s*\b{re.escape(e)}\b", "", name)), e
    w, p = _split_known(name, "suffix")
    if p:
        return w, p
    w, p = _split_known(name, "prefix")
    return (w, p) if p else (name, None)


def b05_compagnon(vid: str, raw: bytes) -> list[WineRow]:
    """Café Compagnon / 52 Faubourg Saint-Denis: schema.org Menu in JSON-LD. Sections 'AU VERRE' and items
    described '(12cl)' or 'Magnum' are left out; the producer is the 'Domaine …' tail of the name (or the
    group's own estate Charmetemps); the vintage ends the name."""
    rows: list[WineRow] = []
    for sc in _soup(raw).select('script[type="application/ld+json"]'):
        try:
            d = json.loads(sc.string or "")
        except ValueError:
            continue
        for node in (d.get("@graph") or [d]) if isinstance(d, dict) else d:
            if not isinstance(node, dict) or node.get("@type") != "Menu":
                continue
            for msec in node.get("hasMenuSection") or []:
                sname = msec.get("name") or ""
                if re.search(r"(?i)verre", sname):
                    continue
                for it in msec.get("hasMenuItem") or []:
                    name = clean_space(it.get("name") or "")
                    desc = it.get("description") or ""
                    if re.search(r"(?i)magnum|150\s?cl|12\s?cl|verre", desc + " " + name) or NOT_WINE_RX.search(name):
                        continue
                    sec = _heading(re.sub(r"\(.*", "", sname)) or "Vini"
                    if sec == "SKIP":
                        continue
                    y = YEAR_RX.search(name)
                    base = _tidy(YEAR_RX.sub(" ", name))
                    wine, prod = _tail_prod(base, ("Charmetemps",))
                    if not prod and DOM_WORD.match(base):
                        prod = base
                    elif not prod and sec == "Bollicine" and len(base.split()) > 2:
                        prod, wine = base.split()[0], " ".join(base.split()[1:])
                    off = it.get("offers") or {}
                    if isinstance(off, list):
                        off = off[0] if off else {}
                    price = off.get("price")
                    rows.append(_mk(vid, sec, wine, prod, f"{name} | {desc} | {price}",
                                    float(price) if price not in (None, "") else None, year=y.group(0) if y else "-"))
    return rows


def b05_presta9_fetch(list_url: str) -> bytes:
    """PrestaShop category pages (article.product-miniature), all pages of each category in list_url
    (' | ' separated), asking for 100 products a page (shops may serve fewer), stopping on a short page or
    one that brings nothing new; at most 30 pages a category."""
    from .shops import _get_page, _split_urls, _with_param
    s = requests.Session()
    out, seen, first = [], set(), True
    for cat in _split_urls(list_url):
        per_page = None
        for page in range(1, 31):
            if not first:
                time.sleep(PAUSE)
            first = False
            soup = _soup(_get_page(_with_param(cat, resultsPerPage=100, page=page), s))
            arts = [a for a in soup.select("article.product-miniature") if a.get("data-id-product") not in seen]
            if not arts:
                break
            seen.update(a.get("data-id-product") for a in arts)
            out.append(f'<section data-cat="{cat}">' + "".join(str(a) for a in arts) + "</section>")
            per_page = per_page or len(arts)
            if len(arts) < per_page:
                break
    return ("<html><body>" + "".join(out) + "</body></html>").encode()


def _presta9_items(raw: bytes):
    for a in _soup(raw).select("article.product-miniature"):
        t = a.select_one(".product-miniature__title")
        pr = a.select_one(".product-miniature__price")
        if not t:
            continue
        typ = a.select_one(".product-miniature__type span:nth-of-type(2)")
        feats = [clean_space(x.get_text(" ")) for x in a.select(".product-miniature__feature, .product-miniature__featured")]
        yield (clean_space(t.get_text(" ")), [f for f in feats if f], _num(pr.get_text()) if pr else None,
               clean_space(typ.get_text()) if typ else "", a)


def b05_epicerie_tda(vid: str, raw: bytes) -> list[WineRow]:
    """Épicerie de la Tour d'Argent (PrestaShop 9): title = appellation, features = producer, [cuvée], [year].
    Half bottles ('1/2 …'), magnums, gift boxes and spirits are left out."""
    rows: list[WineRow] = []
    for title, feats, price, _typ, _a in _presta9_items(raw):
        blob = " ".join([title] + feats)
        if "1/2" in title or BIG_RX.search(blob) or HALF_RX.search(blob) or NOT_WINE_RX.search(blob) \
                or re.search(r"(?i)\bcoffret|\bbox\b|\bcase\b|\bgift|\brum\b|\btea\b|\bjuice|whisky|cognac|armagnac", blob):
            continue
        year = next((f for f in feats if re.fullmatch(YEAR, f)), "-")
        rest = [f for f in feats if f != year]
        prod = rest[0] if rest else None
        wine = clean_space(" ".join([title] + rest[1:]))
        rows.append(_mk(vid, _section_from_words(blob) or "Vini", wine, prod, f"{title} | {feats} | {price}", price,
                        year=year))
    return rows


def b05_228litres(vid: str, raw: bytes) -> list[WineRow]:
    """228 Litres: <h2 id="c-…"> categories, <h3> regions, <li> with c228-v (vintage/NM), c228-n (wine,
    <small>(dég. …)</small> dropped), c228-w (producer), c228-p ('78 €'). Magnum/large-format, saké, beer
    and cider categories are left out."""
    secs = {"c-eff": "Bollicine", "c-blanc": "Bianchi", "c-orange": "Orange", "c-rose": "Rosati",
            "c-rouge": "Rossi", "c-doux": "Dolci"}
    rows: list[WineRow] = []
    sec, region = None, None
    for el in _soup(raw).find_all(["h2", "h3", "li"]):
        if el.name == "h2":
            sec = secs.get(el.get("id") or "")
            continue
        if el.name == "h3":
            region = clean_space(el.get_text())
            continue
        if not sec or "c228-n" not in str(el)[:400]:
            continue
        n, w, v, pr = (el.select_one(f".c228-{k}") for k in "nwvp")
        if not n:
            continue
        for sm in n.select("small"):
            sm.extract()
        wine = clean_space(n.get_text(" "))
        if BIG_RX.search(wine) or HALF_RX.search(wine) or NOT_WINE_RX.search(wine):
            continue
        prod = clean_space(w.get_text(" ")) if w else None
        vint = clean_space(v.get_text()) if v else "-"
        price = _num(pr.get_text()) if pr else None
        rows.append(_mk(vid, sec, wine, prod, f"{vint} | {wine} | {prod} | {price}", price,
                        year=_year_ok(vint), region=None if region and re.match(r"Champagnes|Autres", region) else region))
    return rows


def b05_habile(vid: str, raw: bytes) -> list[WineRow]:
    """Habile: <section class="univers"> per colour (sec-t 'Les Blancs' …), <div class="region">, and
    <a class="vin"> with vig ('Producer - Cuvée'), cuv (appellation), mil (year or '—'), px ('29,00 €').
    Ciders are left out."""
    secs = {"effervescent": "Bollicine", "blanc": "Bianchi", "orange": "Orange", "rose": "Rosati",
            "rouge": "Rossi", "liquoreux": "Dolci"}
    rows: list[WineRow] = []
    for uni in _soup(raw).select("section.univers"):
        st = uni.select_one(".sec-t")
        key = re.search(r"--v-(\w+)", st.get("style", "")) if st else None
        sec = secs.get(key.group(1) if key else "", None)
        if not sec:
            continue
        for blk in uni.find_all("div", recursive=True):
            reg = blk.find("div", class_="region", recursive=False)
            if not reg:
                continue
            region = clean_space(reg.get_text())
            for a in blk.select("a.vin"):
                vig, cuv, mil, px = (a.select_one(f".{k}") for k in ("vig", "cuv", "mil", "px"))
                text = clean_space(vig.get_text(" ")) if vig else ""
                app = clean_space(cuv.get_text(" ")) if cuv else ""
                if NOT_WINE_RX.search(f"{text} {app}") or BIG_RX.search(text) or HALF_RX.search(text):
                    continue
                parts = re.split(r"\s+-\s*|\s*-\s+", text, maxsplit=1)
                prod, name = (parts[0], parts[1]) if len(parts) == 2 else (text, "")
                app = re.sub(r"^(?:AOC|AOP|IGP|DOC|DOCG|Vin de France)\s+", "", app) if app else ""
                wine = clean_space(f"{app} {name}") if app and app.lower() not in name.lower() else (name or app or text)
                y = clean_space(mil.get_text()) if mil else "-"
                rows.append(_mk(vid, sec, wine, _tidy(prod) or None, f"{text} | {app} | {y}", _num(px.get_text()) if px else None,
                                year=_year_ok(y), region=region))
    return rows


def b05_prague(vid: str, raw: bytes) -> list[WineRow]:
    """Les Caves de Prague (Wix Stores, blob of the 'wix_store' fetcher): tiles 'Producer - Appellation
    "Cuvée" YEAR' + price; ciders and sold-out tiles are left out; section from the words of the title."""
    rows: list[WineRow] = []
    seen = set()
    for pg in json.loads(raw).get("pages", []):
        soup = _soup(pg["html"])
        for n in soup.select('[data-hook="product-item-name"]'):
            box = n.find_parent(attrs={"data-hook": "product-list-grid-item"}) or n.find_parent("li") or n.parent
            title = clean_space(n.get_text(" ")).replace("_", " ")
            pe = box.select_one('[data-hook="product-item-price-to-pay"], [data-hook="product-item-price"]')
            price = _num(pe.get_text(" ")) if pe else None
            if (title, price) in seen or NOT_WINE_RX.search(title) or box.select_one('[data-hook="product-item-out-of-stock"]'):
                continue
            seen.add((title, price))
            y = YEAR_RX.search(title)
            base = _tidy(YEAR_RX.sub(" ", title))
            parts = [x.strip() for x in base.split(" - ")]
            if len(parts) >= 2 and re.match(r"(?i)(IGP|AOC|AOP|DOC)\b", parts[0]):
                parts = [parts[1], parts[0]] + parts[2:]
            prod, wine = (parts[0], " ".join(parts[1:])) if len(parts) >= 2 else (None, base)
            rows.append(_mk(vid, _section_from_words(title) or "Vini", wine.replace(" - ", " "), prod,
                            f"{title} | {price}", price, year=y.group(0) if y else "-"))
    return rows


def _is_known_whole(text: str) -> bool:
    from .producers import _n, _table
    return _n(text) in _table()


def b05_taillevent(vid: str, raw: bytes) -> list[WineRow]:
    """Les Caves de Taillevent (PrestaShop, blob of b05_presta9): titles 'Region, Appellation, Producer,
    [Cuvée], YEAR, [Rouge|Blanc|Rosé], [Magnum|37.5cl|Demi-bouteille]'. Large formats, half bottles and
    spirits are left out; colour from the title words when given."""
    rows: list[WineRow] = []
    for a in _soup(raw).select("article.product-miniature"):
        t = a.select_one(".product-title")
        if not t:
            continue
        title = clean_space(t.get_text(" ")).rstrip(".… ")
        cat = clean_space((a.select_one(".product-category-name") or t).get_text())
        pe = a.select_one(".product-price")
        price = _num(pe.get("content") or pe.get_text()) if pe else None
        if BIG_RX.search(title) or HALF_RX.search(title) or re.search(r"(?i)demi-bouteille|\bcoffret|\bétui", title) \
                or NOT_WINE_RX.search(title) or re.search(r"(?i)spiritueux", cat):
            continue
        y = YEAR_RX.search(title)
        parts = [x.strip() for x in title.split(",") if x.strip()]
        colour = None
        keep = []
        for x in parts:
            x2 = _tidy(YEAR_RX.sub(" ", x))
            if re.fullmatch(r"(?i)rouge|blanc|ros[ée]|jaune|orange", x2):
                colour = x2.lower()
                continue
            if x2:
                keep.append(x2)
        if len(keep) < 2:
            continue
        region = keep[0]
        if len(keep) == 2:
            app, prod, cuv = region, keep[1], []
        elif _is_known_whole(keep[1]) and not _is_known_whole(keep[2]):
            app, prod, cuv = region, keep[1], keep[2:]
        else:
            app, prod, cuv = keep[1], keep[2], keep[3:]
        app = re.sub(r"^(?:AOC|AOP|IGP)\s+", "", app)
        cuv = [c for c in cuv if not re.fullmatch(r"(?i)collection taillevent", c) and _norm(c) not in _norm(app)]
        wine = clean_space(" ".join([app] + cuv))
        sec = {"rouge": "Rossi", "blanc": "Bianchi", "rosé": "Rosati", "rose": "Rosati", "jaune": "Bianchi",
               "orange": "Orange"}.get(colour or "", None) or _section_from_words(title) or "Vini"
        rows.append(_mk(vid, sec, wine, prod, f"{title} | {cat} | {price}", price, year=y.group(0) if y else "-",
                        region=region))
    return rows


def b05_cagouille(vid: str, raw: bytes) -> list[WineRow]:
    """La Cagouille: colour headings (CHAMPAGNE, BLANCS, ROSÉS, ROUGES, MOELLEUX ET LIQUOREUX; the half-bottle
    pages 'D E M I B O U T E I L L E S' are skipped), upper-case appellation lines (indent ~13), producer lines
    (indent ~19), then rows 'YEAR|nm   Cuvée|...   price'; deeper lines without a price continue the cuvée.
    50/62 cl, 37.5 cl and 150 cl bottles marked in the name are left out."""
    rows: list[WineRow] = []
    sec, app, prod, skip, last = "Bollicine", None, None, False, None
    for line in _pdf_text(raw).split("\n"):
        if not line.strip() or line.strip().startswith("Prix Nets"):
            continue
        t = line.strip().lstrip("\f")
        ind = len(line) - len(line.lstrip(" \f"))
        key = _norm(t).replace(" ", "")
        if re.fullmatch(r"demibouteilles.*", key):
            skip = True
            continue
        hd = {"blancs": "Bianchi", "roses": "Rosati", "rouges": "Rossi", "moelleuxetliquoreux": "Dolci"}.get(key)
        if hd:
            sec, skip, app, last = hd, False, None, None
            continue
        if skip:
            continue
        m = re.match(rf"^({YEAR}|nm|NM|NV)\s{{2,}}(.+?)\s{{2,}}(\d[\d ]*)$", t)
        if m and prod:
            cuv = m.group(2).strip()
            cuv = "" if re.fullmatch(r"\.{2,}|…", cuv) else cuv
            last = [sec, app, cuv, prod, line, _num(m.group(3)), _year_ok(m.group(1))]
            rows.append(last)
            continue
        if re.fullmatch(r"(?:er|nd|ème|e)", t):
            if prod and not last:
                prod = re.sub(r"\b1 Cru", "1er Cru", re.sub(r"\b2 nd", "2nd", prod))
            continue
        if ind <= 8:                                     # region line ('Vallée de la Marne')
            continue
        if t.upper() == t and re.search(r"[A-Z]", t) and ind <= 16 and not re.search(r"\d{4}", t):
            t2 = t.replace("–", "-")
            t2 = re.sub(r"(?<=\b\w) (?=\w\b)", "", t2) if re.fullmatch(r"(?:\S ){3,}\S.*", t2) else t2
            app = None if _norm(t2).replace(" ", "") in ("champagne", "auxetranger", "aletranger") else \
                re.sub(r"-(\w)", lambda m: "-" + m.group(1).upper(), _title(t2))
            last = None
            continue
        if 16 < ind <= 22 and not re.search(r"\s{2,}\d+$", t):
            prod, last = re.sub(r"\b1 Cru", "1er Cru", re.sub(r"\b2 nd", "2nd", t)), None
            continue
        if last and ind > 22 and not re.search(r"\d+$", t) and t.upper() != t:
            last[2] = clean_space(f"{last[2]} {t}")
    out = []
    for sec, app, cuv, prod, line, price, year in rows:
        if HALF_RX.search(cuv) or BIG_RX.search(cuv):
            continue
        a = app or ("Champagne" if sec == "Bollicine" else "")
        wine = cuv if (a and _norm(a) in _norm(cuv)) else clean_space(f"{a} {cuv}")
        out.append(_mk(vid, sec, wine or a or prod, prod, line, price, year=year))
    return out


REGION_WORDS = {"loire", "alsace", "bourgogne", "savoie", "jura", "rhone", "corse", "allemagne", "autriche", "espagne",
                "portugal", "argentine", "italie", "auvergne", "languedoc", "roussillon", "provence", "bordeaux",
                "beaujolais", "sud-ouest", "sud ouest", "champagne", "slovenie", "grece", "georgie", "suisse",
                "republique tcheque", "hongrie", "croatie", "liban", "usa", "etats-unis", "australie", "afrique du sud",
                "chili", "nouvelle-zelande", "vin de france", "sicile", "frioul", "piemont", "toscane", "abruzzes"}


def b05_saintsebastien(vid: str, raw: bytes) -> list[WineRow]:
    """Le Saint Sébastien: headings 'LES CHAMPAGNES / BULLES / ROSÉS / MACÉRATIONS / BLANCS / ROUGES /
    MOELLEUX' (indented); rows 'PRODUCER   YEAR|NM   [AOC] Appellation - Cuvée   price' with the producer
    left blank when it repeats; a producer name that wraps continues on the next line at column 0
    (region lines such as 'LOIRE' are told apart by name). 'deg.' and grape lines are ignored; magnums out."""
    rows: list[WineRow] = []
    sec, prod, prev_row_had_prod = "Bollicine", None, False
    for line in _pdf_text(raw).split("\n"):
        if not line.strip():
            continue
        t = clean_space(line)
        ind = len(line) - len(line.lstrip())
        if ind >= 25 and re.match(r"LES\s", t):
            h = _norm(t)
            sec = ("Bollicine" if re.search(r"champagne|bulles", h) else "Rosati" if "rose" in h else
                   "Orange" if "macer" in h else "Bianchi" if "blanc" in h else "Rossi" if "rouge" in h else
                   "Dolci" if re.search(r"moelleux|liquoreux|doux", h) else sec)
            prev_row_had_prod = False
            continue
        m = re.match(rf"^(.*?)\s*\b({YEAR}|NM|Solera|SA)\s+(.+?)\s{{2,}}(\d+)$", line.rstrip())
        if m and len(m.group(3)) > 3:
            head = m.group(1).strip()
            if head and ind < 5:
                prod = head
            wine = re.sub(r"^(?:AOC|AOP|IGP|DOC|DOCG|IGT|DO|VdF)\s+", "", m.group(3).strip())
            wine = clean_space(wine.replace(" - ", " "))
            rows.append([sec, wine, prod, line, _num(m.group(4)), _year_ok(m.group(2))])
            prev_row_had_prod = bool(head and ind < 5)
            continue
        if ind < 5 and t.isupper() and not re.search(r"\d", t):
            if prev_row_had_prod and _norm(t) not in REGION_WORDS and "/" not in t and \
                    not any(w in _norm(t) for w in ("languedoc", "roussillon", "provence", "bourgogne", "rhone")) and rows:
                prod = clean_space(f"{prod} {t}")
                rows[-1][2] = prod
            prev_row_had_prod = False
            continue
        prev_row_had_prod = False
    out = []
    for sec, wine, prod, line, price, year in rows:
        if BIG_RX.search(line) or HALF_RX.search(line) or NOT_WINE_RX.search(wine):
            continue
        out.append(_mk(vid, sec, wine, _title(prod) if prod else None, line, price, year=year))
    return out


CLASS_RX = re.compile(r"\s+(?:\d(?:er|ème|e)\s+(?:Grand\s+)?Cru(?:\s+Classé)?(?:\s+[A-B])?|Grand\s+Cru(?:\s+Classé)?|"
                      r"Cru\s+Bourgeois(?:\s+Exceptionnel)?|G\.?c\.?)\s*$", re.I)


def _cap_after(s: str) -> str:
    """'Haut-brion' -> 'Haut-Brion', "D'agassac" -> "d'Agassac", 'Ch.galant' -> 'Ch. Galant'."""
    s = re.sub(r"\bCh\.(?=\w)", "Ch. ", s)
    s = re.sub(r"-(\w)", lambda m: "-" + m.group(1).upper(), s)
    s = re.sub(r"\b([DL])'(\w)", lambda m: m.group(1).lower() + "'" + m.group(2).upper(), s)
    return s


def b05_devinis(vid: str, raw: bytes) -> list[WineRow]:
    """De Vinis Illustribus: rows 'YEAR   Name   Appellation   1400€'. Spirits (armagnac, cognac …),
    magnums and half bottles are left out; as Paolo asked, rows where no producer can be told are left out:
    the producer is the 'Château/Clos/Domaine …' name itself, the text after a quoted cuvée, or a name from
    producers.json at the end."""
    rows: list[WineRow] = []
    for line in _pdf_text(raw).split("\n"):
        m = re.match(rf"^\s*({YEAR}|NV|NM)\s+(.+?)\s{{2,}}(.+?)\s{{2,}}(\d[\d .]*)\s?€\s*$", line)
        if not m:
            continue
        name, app, price = clean_space(m.group(2)), clean_space(m.group(3)), _num(m.group(4))
        if NOT_WINE_RX.search(f"{name} {app}") or BIG_RX.search(name) or HALF_RX.search(name) \
                or re.search(r"(?i)\b(?:fine|marc|porto|rhum)\b", name):
            continue
        name, app = _cap_after(name), _cap_after(app)
        prod, wine, colour = None, None, None
        gc = re.match(r"(?i)(clos de la roche|clos de vougeot|clos saint[- ]denis|clos des lambrays|clos de b[eè]ze)\s+(.+)$", name)
        if gc:
            prod, wine = gc.group(2), gc.group(1)
        elif PROD_WORD.match(name) or name.startswith("Ch. "):
            prod = CLASS_RX.sub("", name)
            wine = app
        elif '"' in name:
            i = name.rindex('"') + 1
            tail = _tidy(name[i:])
            mc = re.match(r"(?i)(rouge|blanc|ros[ée])\s+(.+)$", tail)
            if mc:
                colour, tail = mc.group(1).lower(), mc.group(2)
            prod = tail or None
            wine = name[:i]
        else:
            w, p = _split_known(name, "suffix")
            if p:
                prod, wine = p, w
        if not prod or not app or len(app) < 3:
            continue
        if wine and _norm(app) not in _norm(wine) and wine != app:
            wine = f"{app} {wine}"
        sec = {"rouge": "Rossi", "blanc": "Bianchi"}.get(colour or "") or _section_from_words(f"{name} {app}") or ("Dolci" if re.search(
            r"(?i)sauternes|barsac|rivesaltes|banyuls|maury|loupiac|cerons|tokaj|vendanges tardives|jurancon", f"{name} {app}") else "Vini")
        rows.append(_mk(vid, sec, wine or app, prod, line, price, year=_year_ok(m.group(1))))
    return rows


def _comma_wine(text: str, champagne: bool = False) -> tuple[str, str | None, str]:
    """'Appellation, [Cuvée,] [domaine] Producer, YEAR' -> (wine, producer, year); for Champagne
    'House, [Cuvée,] YEAR|NM'. The producer is the part starting with domaine/château/… when there is one,
    else the last part."""
    y = YEAR_RX.search(text)
    year = y.group(0) if y else "-"
    t = re.sub(rf"\s*,?\s*(?:{YEAR}|\bNM\b|\bNV\b|\bSA\b)\s*,?", ",", text)
    parts = [p.strip() for p in t.split(",") if p.strip()]
    if not parts:
        return text, None, year
    if champagne:
        return clean_space("Champagne " + " ".join(parts[1:])), parts[0], year
    for k, p in enumerate(parts):
        mm = re.search(r"\s((?:domaine|château)\s.+)$", p, re.I)
        if mm and k == 0:
            parts = [p[:mm.start()], mm.group(1)[0].upper() + mm.group(1)[1:]] + parts[1:]
            return clean_space(" ".join([parts[0]] + parts[2:])), parts[1], year
    if len(parts) == 1:
        return parts[0], None, year
    i = next((k for k in range(1, len(parts)) if re.match(r"(?i)(?:domaine|ch[âa]teau|maison)\b", parts[k])),
             next((k for k in range(1, len(parts)) if PROD_WORD.match(parts[k])), len(parts) - 1))
    prod = parts[i]
    prod = prod[0].upper() + prod[1:]
    return clean_space(" ".join(parts[:i] + parts[i + 1:])), prod, year


def b05_auxpres(vid: str, raw: bytes) -> list[WineRow]:
    """Aux Prés: 'LES VINS AU VERRE' block skipped, then LES EFFERVESCENTS / LES VINS BLANCS / ROSÉS / ROUGES
    (… up to LES APÉRITIFS, where spirits and soft drinks start). Rows 'Appellation, [Cuvée,] Producer, YEAR
    price'; MAG / MAGNUM / JEROBOAM rows are left out."""
    rows: list[WineRow] = []
    sec, on = None, False
    for line in _pdf_text(raw).split("\n"):
        t = clean_space(line)
        if not t:
            continue
        h = _norm(t)
        if re.match(r"les ", h) and len(line) - len(line.lstrip()) >= 10:
            on = not re.search(r"verre|aperitif|gin|vodka|whisk|tequila|rhum|digestif|jus|eaux|cafe", h)
            sec = ("Bollicine" if "effervescent" in h else "Bianchi" if "blanc" in h else "Rosati" if "rose" in h
                   else "Rossi" if "rouge" in h else "Dolci" if re.search(r"dessert|doux|liquoreux", h) else sec)
            continue
        if not on:
            continue
        m = re.match(r"^(.+?)\s{2,}(\d[\d ]*)$", t if False else line.strip())
        if not m:
            continue
        text = m.group(1).strip()
        if re.search(r"(?i)\bMAG\b|magnum|j[ée]roboam|\b\d+\s?cl\b|0\s?% alcool", text) or NOT_WINE_RX.search(text):
            continue
        champ = sec == "Bollicine" and not re.search(r"(?i)cr[ée]mant|montlouis|vouvray|loire|p[ée]t", text)
        wine, prod, year = _comma_wine(text, champ)
        rows.append(_mk(vid, sec or "Vini", wine, prod, line, _num(m.group(2)), year=year))
    return rows


def b05_grandvefour(vid: str, raw: bytes) -> list[WineRow]:
    """Le Grand Véfour: block headings 'REGION, BLANC|ROUGE|ROSÉ   75cl' (letters sometimes spaced) give the
    colour and the bottle size; glass (15cl, 12,5cl), half (37,5cl), 50cl and magnum (150cl) blocks are
    left out. Rows 'AOC Appellation, [Cuvée,] Domaine X, YEAR   price'. Vintages printed damaged in the
    PDF ('201(', '200)') are decoded: the font shifts those digits by 0x0D."""
    rows: list[WineRow] = []
    sec, size = "Vini", 0
    for line in _pdf_text(raw).split("\n"):
        t = clean_space(line)
        if not t:
            continue
        ms = re.search(r"(\d{2,3}(?:,\d)?)\s?cl$", t)
        m = re.match(r"^(.+?)\s{2,}(\d[\d ]*)$", line.strip())
        if ms and not m:
            size = int(round(float(ms.group(1).replace(",", ".")) * 10))
            head = _norm(t[:ms.start()]).replace(" ", "")
            if head:
                sec = ("Bollicine" if "champagne" in head else "Rossi" if "rouge" in head else
                       "Bianchi" if "blanc" in head else "Rosati" if "rose" in head else sec)
                if "magnum" in head:
                    size = 1500
            continue
        if not m or size != 750:
            continue
        text = m.group(1).strip()
        if BIG_RX.search(text) or HALF_RX.search(text) or NOT_WINE_RX.search(text):
            continue
        # damaged digits are shifted by 0x0D in the PDF font ('(' = 5, ')' = 6, '&' = 3 …): '201(' -> 2015
        text = re.sub(r"\b((?:19|20)[\d#$%&'()*+,]{2})(?=\s|,|$)",
                      lambda mm: "".join(chr(ord(c) + 13) if c in "#$%&'()*+," else c for c in mm.group(1)), text)
        damaged = False
        text = re.sub(r"^(?:AOC|AOP|IGP|DOC|DOCG|IGT)\s+", "", text).replace(", ,", ",")
        text = re.sub(r"\s*,?\s*\b(?:brut\s+)?N\.?M\.?$", "", text, flags=re.I)
        if sec == "Bollicine" and text.lower().startswith("champagne"):
            parts = [p.strip() for p in text.split(",") if p.strip()][1:]
            y = YEAR_RX.search(text)
            parts = [p for p in parts if not re.fullmatch(YEAR, p)]
            prod = next((p for p in parts if _is_known_whole(p)), None)
            if not prod:
                for p in parts:
                    w, k = _split_known(p)
                    if k:
                        prod, parts = k, [w if x == p else x for x in parts]
                        break
            prod = prod or (parts[0] if parts else None)
            wine = clean_space("Champagne " + " ".join(p for p in parts if p != prod))
            year = y.group(0) if y else "-"
        else:
            wine, prod, year = _comma_wine(text)
        if damaged:
            year = "-"
        rows.append(_mk(vid, sec, wine, prod, line, _num(m.group(2)), year=year))
    return rows


def _pdf_parts(raw: bytes) -> list[bytes]:
    """One PDF, or the {"pdfs": [{"url", "b64"}]} blob of the generic 'pdf_list' fetcher."""
    import base64
    if raw[:4] == b"%PDF":
        return [raw]
    try:
        return [base64.b64decode(p["b64"]) for p in json.loads(raw)["pdfs"]]
    except (ValueError, KeyError, TypeError):
        return []


def b05_drouant(vid: str, raw: bytes) -> list[WineRow]:
    """Drouant: two PDFs (all regions + the Rhône book, 'pdf_list' fetcher). Rows
    '[YEAR|NM] • Appellation "Cuvée" [- Rouge|Blanc|Rosé] [- Magnum|- 37,5cl|- Jéroboam]   Producer   price €'.
    The glass list (before 'NOS VINS DE FRANCE'), port, spirits, alcohol-free drinks and every format other
    than 75 cl are left out; colour from the page headings or the '- Rouge' tag."""
    rows: list[WineRow] = []
    for k, pdf in enumerate(_pdf_parts(raw)):
        on = k > 0
        sec = "Vini"
        for line in _pdf_text(pdf).split("\n"):
            t = clean_space(line)
            if not t:
                continue
            h = _norm(t)
            if "•" not in t:
                if re.search(r"nos vins de france", h):
                    on = True
                elif re.search(r"spiritueux|sans alcool|autres boissons|liqueurs|cocktail", h) and len(t) < 50:
                    on = False
                if re.search(r"vins? blancs? /|champagnes blancs", h):
                    sec = "Bianchi" if "vins" in h else "Bollicine"
                elif re.search(r"vins? rouges? /", h):
                    sec = "Rossi"
                elif re.search(r"vins? ros[eé]s|champagnes ros", h):
                    sec = "Bollicine" if "champagne" in h else "Rosati"
                elif re.fullmatch(r"nos vins de france", h):
                    sec = "Vini"
                elif re.fullmatch(r"(rouge|blanc|rose) / (red|white|rose)", h):
                    sec = {"rouge": "Rossi", "blanc": "Bianchi", "rose": "Rosati"}[h.split()[0]]
                continue
            if not on:
                continue
            m = re.match(r"^\s*(\d{4}|NM|NV)?\s*•\s*(.+?)\s{2,}(\S.*?)\s{2,}(\d[\d .]*)\s?€\s*$", line)
            if not m:
                continue
            wine, prod = clean_space(m.group(2)), _tidy(m.group(3).replace("*", ""))
            if BIG_RX.search(wine) or HALF_RX.search(wine) or re.search(r"(?i)\bporto\b|\b\d+[,.]?\d*\s?cl\b", wine) \
                    or NOT_WINE_RX.search(wine):
                continue
            s2 = sec
            mc = re.search(r"\s-\s(Rouge|Blanc|Rosé|Pétillant)\b", wine)
            if mc:
                s2 = {"Rouge": "Rossi", "Blanc": "Bianchi", "Rosé": "Rosati", "Pétillant": "Bollicine"}[mc.group(1)]
                wine = clean_space(wine.replace(mc.group(0), " "))
            if s2 == "Vini":
                s2 = _section_from_words(wine) or "Vini"
            wine = re.sub(r'"\s*([^"]*?)[,\s]*"', r'"\1"', wine).replace(' - ', ' ')
            rows.append(_mk(vid, s2, wine, prod, line, _num(m.group(4)), year=_year_ok(m.group(1) or "-")))
    return rows


REGION_IMPORTERS = {
    "b05_drouant": b05_drouant,
    "b05_grandvefour": b05_grandvefour,
    "b05_auxpres": b05_auxpres,
    "b05_devinis": b05_devinis,
    "b05_saintsebastien": b05_saintsebastien,
    "b05_cagouille": b05_cagouille,
    "b05_taillevent": b05_taillevent,
    "b05_prague": b05_prague,
    "b05_habile": b05_habile,
    "b05_228litres": b05_228litres,
    "b05_epicerie_tda": b05_epicerie_tda,
    "b05_compagnon": b05_compagnon,
    "b05_grandebrasserie": b05_grandebrasserie,
    "b05_bonnie": b05_bonnie,
    "b05_buddhabar": b05_buddhabar,
    "b05_frenchie": b05_frenchie,
    "b05_bonvivant": b05_bonvivant,
    "b05_grains": b05_grains,
    "b05_chocho": b05_chocho,
    "b05_christine": b05_christine,
    "b05_parisiens": b05_parisiens,
    "b05_resistants": b05_resistants,
    "b05_ochateau": b05_ochateau,
    "b05_compagnie": b05_compagnie,
    "b05_bongeorges": b05_bongeorges,
    "b05_papilles": b05_papilles,
    "b05_hotte": b05_hotte,
    "b05_divvino": b05_divvino,
    "b05_purvin": b05_purvin,
    "b05_bbn": b05_bbn,
    "b05_station": b05_station,
    "b05_canal": b05_canal,
    "b05_culinaries": b05_culinaries,
}
REGION_FETCHERS: dict = {"b05_presta9": b05_presta9_fetch}
